"""
Chat workspace wired into rag_service: lesson writes, undo, round caps, the router's new
fields, the quality-gate empty-regeneration fix and the chat-lock renewal fix.

Uses an in-memory SQLite database (only rag_threads and rag_chat_workspaces).
"""
import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

rag_service = pytest.importorskip("app.utils.rag_service")

from app.models.database_models import Base, RAGChatWorkspace, RAGThread  # noqa: E402
from app.utils import chat_lock, chat_workspace  # noqa: E402
from app.utils.chat_turn import begin_turn_request, current_turn_request, end_turn_request  # noqa: E402

THREAD = "user_1_conv_1_ws_test"
OLD_LESSON = "# Quadratic Equations\n\nObjectives: solve ax^2+bx+c=0."
NEW_LESSON = "# Nature of the Roots\n\nThe discriminant decides the roots."


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine, tables=[RAGThread.__table__, RAGChatWorkspace.__table__])
    session = sessionmaker(bind=engine)()
    monkeypatch.setattr("app.utils.db.get_db", lambda: session)
    monkeypatch.setattr(rag_service, "get_db", lambda: session)
    monkeypatch.setattr(rag_service, "_thread_access_denied", lambda thread_id: None)
    monkeypatch.setattr(rag_service, "_sync_saved_lesson_row", lambda thread_id, content: None)
    session.add(RAGThread(
        user_id=1, thread_id=THREAD, name="t", last_lesson_text=OLD_LESSON,
        lesson_title="Quadratic Equations", lesson_finalized=True,
    ))
    session.commit()
    yield session
    session.close()


@pytest.fixture
def turn():
    token = begin_turn_request("id:turn-1", THREAD)
    yield current_turn_request(THREAD)
    end_turn_request(token)


def _thread(db):
    return db.query(RAGThread).filter_by(thread_id=THREAD).first()


def _update(text):
    return json.loads(rag_service.update_lesson_tool.invoke({"full_lesson_text": text, "thread_id": THREAD}))


def test_new_lesson_turn_opens_a_new_lesson_and_keeps_the_old_one(db, turn, monkeypatch):
    def _never(*a, **k):
        raise AssertionError("coverage check must not run for a new lesson")

    monkeypatch.setattr(rag_service, "_lesson_update_still_covers_previous", _never)
    turn.lesson_mode = "new"
    turn.lesson_source = {"type": "prior_answer", "answers": [2]}

    result = _update(NEW_LESSON)
    assert result["success"] is True
    row = _thread(db)
    assert row.last_lesson_text == NEW_LESSON
    assert row.lesson_finalized is False          # a new lesson is a draft
    assert row.lesson_title == "Nature of the Roots"

    ws = chat_workspace.load_for_thread(THREAD)
    assert [l["id"] for l in ws["lessons"]] == ["L1", "L2"]
    assert ws["active"] == "L2"
    assert chat_workspace.lesson_text(ws["lessons"][0]) == OLD_LESSON
    assert ws["lessons"][0]["status"] == "saved"
    assert ws["lessons"][1]["source"] == {"type": "prior_answer", "answers": [2]}

    # A second write in the same turn edits the new lesson instead of opening a third.
    assert _update(NEW_LESSON + "\n\nExample 1.")["success"] is True
    ws = chat_workspace.load_for_thread(THREAD)
    assert len(ws["lessons"]) == 2 and len(ws["lessons"][1]["versions"]) == 2


def test_edit_turn_adds_a_version_to_the_active_lesson(db, turn):
    assert _update(OLD_LESSON + "\n\nExample: x^2-4=0.")["success"] is True
    ws = chat_workspace.load_for_thread(THREAD)
    assert len(ws["lessons"]) == 1
    assert len(ws["lessons"][0]["versions"]) == 2


def test_without_a_chat_request_the_old_behaviour_is_kept(db):
    assert _update(OLD_LESSON + "\n\nMore.")["success"] is True
    assert db.query(RAGChatWorkspace).count() == 0


def test_undo_and_activate_mirror_into_the_thread(db, turn):
    _update(OLD_LESSON + "\n\nv2")
    lesson, outcome = chat_workspace.step_version_for_thread(THREAD, None, -1)
    assert outcome == "ok"
    assert _thread(db).last_lesson_text == OLD_LESSON

    turn.lesson_mode = "new"
    turn.lesson_new_written = False
    _update(NEW_LESSON)
    assert _thread(db).last_lesson_text == NEW_LESSON
    lesson = chat_workspace.activate_lesson_for_thread(THREAD, "the quadratic lesson")
    assert lesson["id"] == "L1"
    row = _thread(db)
    assert row.last_lesson_text == OLD_LESSON and row.lesson_finalized is True


def test_finalize_marks_the_workspace_lesson_saved(db, turn, monkeypatch):
    turn.lesson_mode = "new"
    _update(NEW_LESSON)
    monkeypatch.setattr(rag_service, "_check_if_content_is_lesson", lambda *a, **k: True)

    def _persist(thread_id, content):
        row = _thread(db)
        row.lesson_finalized = True
        db.commit()
        return True

    monkeypatch.setattr(rag_service, "_persist_finalized_lesson_static", _persist)
    result = json.loads(rag_service.finalize_lesson_tool.invoke({"thread_id": THREAD}))
    assert result["success"] is True
    ws = chat_workspace.load_for_thread(THREAD)
    assert chat_workspace.active_lesson(ws)["status"] == "saved"


def test_lesson_tool_round_cap(monkeypatch):
    monkeypatch.setenv("RAG_LESSON_MAX_TOOL_ROUNDS_PER_TURN", "15")
    assert rag_service._lesson_tool_round_cap(None, closed=False) == 15
    assert rag_service._lesson_tool_round_cap({"target": "topic"}, closed=False) == 5
    assert rag_service._lesson_tool_round_cap({"target": "pages"}, closed=True) == 2
    assert rag_service._lesson_tool_round_cap({"closed": True}, closed=False) == 2


def test_tool_router_respects_the_plan_cap():
    calls = [{"name": "rag_tool", "args": {"query": "q"}, "id": f"c{n}"} for n in range(3)]
    messages = [HumanMessage(content="lesson from it", id="h1")]
    for call in calls[:2]:
        messages += [AIMessage(content="", tool_calls=[call]), ToolMessage(content="x", tool_call_id=call["id"])]
    messages.append(AIMessage(content="", tool_calls=[calls[2]]))
    state = {"messages": messages, "router_intent": "lesson_generation", "turn_ctx": {"ws_plan": {"max_tool_rounds": 2}}}
    assert rag_service._tool_router(state) == "end"
    state["turn_ctx"] = {"ws_plan": {"max_tool_rounds": 5}}
    assert rag_service._tool_router(state) == "tools"


def test_lesson_plan_defaults_from_older_router_fields():
    router = rag_service.RouterOutput(intent="lesson_generation", requested_pages=[7, 5])
    plan = rag_service._workspace_lesson_plan(router, "lesson on pages 5 to 7")
    assert plan["target"] == "pages" and (plan["page_start"], plan["page_end"]) == (5, 7)
    router = rag_service.RouterOutput(intent="lesson_generation", whole_document_request=True)
    assert rag_service._workspace_lesson_plan(router, "x")["target"] == "whole_document"
    router = rag_service.RouterOutput(
        intent="lesson_generation", target="prior_answer", referenced_answers=[6],
        standalone_request="create a lesson from answer A6",
    )
    plan = rag_service._workspace_lesson_plan(router, "create the lessom from it")
    assert plan["answers"] == [6] and plan["request"] == "create a lesson from answer A6"


def test_router_verdict_sanitising():
    verdict = rag_service.RouterOutput(
        intent="lesson_generation", target="pages", page_start=30, page_end=20,
        referenced_answers=[0, 3, 5000],
    )
    clean = rag_service._sanitize_workspace_fields(verdict, has_document=True)
    assert (clean.page_start, clean.page_end) == (30, 30)
    assert clean.referenced_answers == [3]
    no_pages = rag_service.RouterOutput(intent="lesson_generation", target="pages")
    assert rag_service._sanitize_workspace_fields(no_pages, has_document=True).target == "document"
    no_doc = rag_service.RouterOutput(intent="lesson_generation", target="whole_document")
    assert rag_service._sanitize_workspace_fields(no_doc, has_document=False).target is None


def test_router_prompt_formats_with_and_without_a_card():
    base = dict(conversation_context="c", current_message="m", has_document=True,
                pending_question="", user_reply="m")
    without = rag_service._ROUTER_PROMPT.format(workspace_section="", **base)
    assert "CHAT WORKSPACE" not in without
    card = 'Lessons: L1 "Quadratic {x}" (version 1 of 1, draft) <- active'
    with_card = rag_service._ROUTER_PROMPT.format(
        workspace_section=rag_service._router_workspace_section(card), **base
    )
    assert "CHAT WORKSPACE" in with_card and "L1" in with_card
    assert "create the lessom from it" in with_card   # the worked example from the live bug


def test_lesson_stored_this_turn(db):
    turn_messages = [
        HumanMessage(content="make lesson", id="h"),
        AIMessage(content="", tool_calls=[{"name": "update_lesson_tool", "args": {}, "id": "u1"}]),
        ToolMessage(content=json.dumps({"success": True}), tool_call_id="u1", name="update_lesson_tool"),
    ]
    assert rag_service._lesson_stored_this_turn(turn_messages, THREAD, "lesson_generation") == OLD_LESSON
    assert rag_service._lesson_stored_this_turn(turn_messages, THREAD, "document_qa") == ""
    assert rag_service._lesson_stored_this_turn(turn_messages[:1], THREAD, "lesson_generation") == ""


class _LessonLlm:
    """Stands in for the chat model: records what it was given and writes a lesson."""

    def __init__(self, reply):
        self.reply = reply
        self.bound_tools = None
        self.seen = []

    def bind_tools(self, tools):
        self.bound_tools = sorted(getattr(t, "name", str(t)) for t in tools)
        return self

    def bind(self, **kwargs):
        return self

    def with_structured_output(self, schema):
        return self

    def invoke(self, messages, config=None, **kwargs):
        self.seen.append(list(messages))
        return AIMessage(content=self.reply)


def _drive_chat_node(monkeypatch, router_output, messages, llm, *, has_document=False):
    monkeypatch.setattr(rag_service, "thread_has_document", lambda thread_id: has_document)
    monkeypatch.setattr(rag_service, "_get_user_id_for_thread", lambda thread_id: 1)
    monkeypatch.setattr(rag_service, "_chat_get_active_llm_provider", lambda: "openai")
    monkeypatch.setattr(rag_service, "_get_rag_prompt", lambda user_id, thread_id: None)
    monkeypatch.setattr(rag_service, "_answer_quality_gate_enabled", lambda: False)
    monkeypatch.setattr(rag_service, "_record_router_telemetry", lambda **kwargs: None)
    monkeypatch.setattr(
        rag_service, "_chat_init_llms_for_turn",
        lambda **kwargs: rag_service._ChatLlmBundle(llm, llm, llm, None),
    )
    monkeypatch.setattr(
        rag_service, "_classify_turn_intent_traced",
        lambda **kwargs: rag_service._RouterClassification(router_output, False, None),
    )
    token = begin_turn_request("id:" + messages[-1].id, THREAD)
    try:
        result = rag_service.chat_node(
            {"messages": messages}, config={"configurable": {"thread_id": THREAD}},
        )
        request = current_turn_request(THREAD)
        return result, request
    finally:
        end_turn_request(token)


FORMULAS_ANSWER = (
    "Key formulas in the document:\n1. Quadratic formula x = (-b ± √(b²-4ac))/2a (Source: p. 5)\n"
    "2. Discriminant D = b² - 4ac (Source: p. 6)\nThese are the most cited formulas."
)
LESSON_FROM_ANSWER = "# Lesson: Key Formulas\n\n## Objectives\nUse the quadratic formula.\n\n## Examples\n..."


def test_chat_node_builds_a_lesson_from_the_answer_it_refers_to(db, monkeypatch):
    messages = [
        HumanMessage(content="show me the equations in the pdf", id="h1"),
        AIMessage(content=FORMULAS_ANSWER, id="a1"),
        HumanMessage(content="create the lessom from it", id="h2"),
    ]
    router = rag_service.RouterOutput(
        intent="lesson_generation", target="prior_answer", referenced_answers=[1],
        standalone_request="create a lesson from answer A1 (key formulas in the document)",
    )
    llm = _LessonLlm(LESSON_FROM_ANSWER)
    result, request = _drive_chat_node(monkeypatch, router, messages, llm)

    system = llm.seen[0][0].content
    assert "Source for this lesson: earlier answer(s) in this chat" in system
    assert "Quadratic formula" in system
    assert "## Chat workspace" in system and 'A1 "show me the equations in the pdf"' in system
    # Closed evidence: only the tools a lesson from an answer still needs, and few rounds.
    assert llm.bound_tools == ["get_page_tool", "update_lesson_tool"]
    plan = result["turn_ctx"]["ws_plan"]
    assert plan["closed"] is True and plan["max_tool_rounds"] == 2 and plan["target"] == "prior_answer"
    assert request.lesson_mode == "new" and request.prefetch_blob

    # The lesson was stored as a NEW lesson (L2); the earlier lesson (L1) is kept.
    assert result["messages"][-1].content == LESSON_FROM_ANSWER
    ws = chat_workspace.load_for_thread(THREAD)
    assert [l["id"] for l in ws["lessons"]] == ["L1", "L2"] and ws["active"] == "L2"
    assert ws["lessons"][1]["source"] == {"type": "prior_answer", "answers": [1]}
    assert _thread(db).last_lesson_text == LESSON_FROM_ANSWER


def test_chat_node_asks_what_to_build_from_when_the_request_names_nothing(db, monkeypatch):
    messages = [HumanMessage(content="make a lesson", id="h1")]
    router = rag_service.RouterOutput(intent="lesson_generation", target="unclear", reply_language="english")
    llm = _LessonLlm("should not be called")
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm)
    assert llm.seen == []
    reply = result["messages"][-1].content
    assert "What should it be built from?" in reply and "overview lesson" in reply


def test_chat_node_undo_restores_the_previous_version(db, monkeypatch):
    token = begin_turn_request("id:setup", THREAD)
    try:
        _update(OLD_LESSON + "\n\nExtra section.")
    finally:
        end_turn_request(token)
    messages = [HumanMessage(content="undo that change", id="h9")]
    router = rag_service.RouterOutput(
        intent="lesson_modification", referenced_lesson="L1", lesson_version_action="undo",
    )
    llm = _LessonLlm("should not be called")
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm)
    assert llm.seen == []
    assert "back to version 1 of 2" in result["messages"][-1].content
    assert _thread(db).last_lesson_text == OLD_LESSON


def test_chat_node_question_about_a_lesson_switches_to_it_and_does_not_edit(db, monkeypatch):
    token = begin_turn_request("id:setup2", THREAD)
    try:
        current_turn_request(THREAD).lesson_mode = "new"
        _update(NEW_LESSON)
    finally:
        end_turn_request(token)
    messages = [HumanMessage(content="in the quadratic lesson what is the objective?", id="h7")]
    router = rag_service.RouterOutput(intent="lesson_qa", referenced_lesson="L1")
    llm = _LessonLlm("The objective is to solve ax^2+bx+c=0.")
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm)
    system = llm.seen[0][0].content
    assert "Specialist handoff: question about a lesson" in system
    assert "Objectives: solve ax^2+bx+c=0." in system      # L1's text, not the active L2
    assert "update_lesson_tool" not in (llm.bound_tools or [])
    assert _thread(db).last_lesson_text == OLD_LESSON         # L1 is now the active lesson
    ws = chat_workspace.load_for_thread(THREAD)
    assert all(len(l["versions"]) == 1 for l in ws["lessons"])


def test_follow_up_on_an_older_answer_uses_that_answer(db, monkeypatch):
    monkeypatch.setattr(rag_service, "_document_identity_block", lambda *a, **k: "")
    messages = [
        HumanMessage(content="what is a quadratic equation", id="h1"),
        AIMessage(content="FIRST ANSWER: ax^2+bx+c=0 (Source: p. 3)", id="a1"),
        HumanMessage(content="what is the discriminant", id="h2"),
        AIMessage(content="SECOND ANSWER: D = b^2-4ac (Source: p. 6)", id="a2"),
        HumanMessage(content="explain your first answer more", id="h3"),
    ]
    router = rag_service.RouterOutput(intent="own_answer_followup", referenced_answers=[1])
    llm = _LessonLlm("It is a polynomial of degree two.")
    _drive_chat_node(monkeypatch, router, messages, llm, has_document=True)
    system = llm.seen[0][0].content
    block = system.split("## Your own previous answer", 1)[1]
    assert "FIRST ANSWER" in block.split("Answer the user's follow-up", 1)[0]
    assert "SECOND ANSWER" not in block.split("Answer the user's follow-up", 1)[0]


class _Verdict:
    def __init__(self, passed):
        self.passed = passed
        self.is_underspecified_clarification = False
        self.reasoning = "ungrounded"
        self.feedback_for_regeneration = "fix it"


class _GateLlm:
    def __init__(self, verdicts, regens):
        self.verdicts, self.regens, self.regen_calls = list(verdicts), list(regens), 0

    def with_structured_output(self, _schema):
        outer = self

        class _Eval:
            def invoke(self, prompt, config=None):
                return outer.verdicts.pop(0)

        return _Eval()

    def invoke(self, messages, config=None):
        self.regen_calls += 1
        return AIMessage(content=self.regens.pop(0))


def test_quality_gate_never_replaces_a_draft_with_an_empty_regeneration(monkeypatch):
    monkeypatch.setattr(rag_service, "_answer_quality_gate_enabled", lambda: True)
    monkeypatch.setattr(rag_service, "_context_budget_v2", lambda: False)
    llm = _GateLlm(verdicts=[_Verdict(False)] * 4, regens=["", "late"])
    content, response = rag_service._answer_quality_gate_eval_and_maybe_regenerate(
        user_llm=llm, system_message=SystemMessage(content="sys"), conversation_messages=[],
        response=AIMessage(content="# Lesson draft\nreal content"), response_content="# Lesson draft\nreal content",
        last_user_msg_text="create a lesson", prefetch_evidence_for_eval="evidence",
        has_document=True, is_lesson_creation_turn=True, router_intent="lesson_generation",
        meta_conversation_active=False, user_id=None, provider="openai", config=None,
        max_input_tokens=100000, short_mode_active=False, token_pressure_active=False,
        _mark_step=lambda label: None,
    )
    assert content == "# Lesson draft\nreal content"
    assert response.content == content
    assert llm.regen_calls == 1          # stopped at the first empty regeneration


def test_chat_lock_token_is_not_thread_local(monkeypatch):
    seen = {}

    class _Lock:
        def acquire(self, blocking=True):
            return True

        def extend(self, *a, **k):
            return True

        def release(self):
            return None

    class _Client:
        def lock(self, name, **kwargs):
            seen.update(kwargs)
            return _Lock()

    monkeypatch.setattr(chat_lock, "_get_redis_client", lambda: _Client())
    handle = chat_lock.acquire_chat_lock("k", timeout_seconds=1)
    chat_lock.release_chat_lock(handle)
    assert seen.get("thread_local") is False


# --- Multi-step messages ----------------------------------------------------------------

def test_router_steps_are_cleaned():
    clean = rag_service._clean_router_steps
    assert clean(None) is None and clean("a, b") is None
    assert clean(["summarize page 5"]) is None                      # one task is not a split
    assert clean(["  summarize  page 5 ", "Summarize page 5", ""]) is None   # duplicates dropped
    assert clean(["a", "b", "c", "d", 5]) == ["a", "b", "c"]          # capped at 3 by default
    verdict = rag_service.RouterOutput(intent="document_qa", steps=["x"])
    assert rag_service._sanitize_workspace_fields(verdict, has_document=True).steps is None


def _patch_chat_node(monkeypatch, llm, classify):
    monkeypatch.setattr(rag_service, "thread_has_document", lambda thread_id: False)
    monkeypatch.setattr(rag_service, "_get_user_id_for_thread", lambda thread_id: 1)
    monkeypatch.setattr(rag_service, "_chat_get_active_llm_provider", lambda: "openai")
    monkeypatch.setattr(rag_service, "_get_rag_prompt", lambda user_id, thread_id: None)
    monkeypatch.setattr(rag_service, "_answer_quality_gate_enabled", lambda: False)
    monkeypatch.setattr(rag_service, "_record_router_telemetry", lambda **kwargs: None)
    monkeypatch.setattr(
        rag_service, "_chat_init_llms_for_turn",
        lambda **kwargs: rag_service._ChatLlmBundle(llm, llm, llm, None),
    )
    monkeypatch.setattr(rag_service, "_classify_turn_intent_traced", classify)


def _step_router(full_text, steps, step_outputs):
    calls = []

    def classify(**kwargs):
        calls.append(kwargs)
        text = kwargs["last_user_msg_text"]
        if text == full_text:
            return rag_service._RouterClassification(
                rag_service.RouterOutput(intent="document_qa", steps=steps), False, None
            )
        return rag_service._RouterClassification(step_outputs[text], False, None)

    return classify, calls


def test_a_message_with_two_tasks_answers_only_the_first(db, monkeypatch):
    full = "summarize page 5 and make a lesson from it"
    steps = ["summarize page 5", "make a lesson from the previous answer (the summary of page 5)"]
    classify, calls = _step_router(full, steps, {
        steps[0]: rag_service.RouterOutput(intent="document_qa", requested_pages=[5]),
    })
    messages = [HumanMessage(content=full, id="h1")]
    llm = _LessonLlm("Page 5 is about quadratic equations.")
    _patch_chat_node(monkeypatch, llm, classify)
    token = begin_turn_request("id:h1", THREAD)
    try:
        result = rag_service.chat_node({"messages": messages}, config={"configurable": {"thread_id": THREAD}})
        pending = rag_service.take_chat_pending_steps("id:h1", THREAD)
        assert rag_service.take_chat_pending_steps("id:h1", THREAD) == []   # taken once
    finally:
        end_turn_request(token)

    # The router saw the whole message, then step 1 alone.
    assert [c["last_user_msg_text"] for c in calls] == [full, steps[0]]
    assert calls[1]["raw_messages"][-1].content == steps[0]
    # The model was asked only step 1; the stored message keeps what the teacher typed.
    last_human = [m for m in llm.seen[0] if isinstance(m, HumanMessage)][-1]
    assert last_human.content == steps[0] and last_human.id == "h1"
    assert messages[0].content == full
    assert pending == steps[1:]
    assert result["turn_ctx"]["step_text"] == steps[0]
    assert result["turn_ctx"]["effective_request"]
    assert all(m.content != full for m in result["messages"] if isinstance(m, HumanMessage))


def test_a_later_step_is_never_split_again(db, monkeypatch):
    step = rag_service.make_chat_step_message("make a lesson from the previous answer", number=2, total=2)
    assert rag_service.is_chat_step_message(step) and step.id
    router = rag_service.RouterOutput(intent="document_qa", steps=["a", "b"])
    llm = _LessonLlm("ok")
    messages = [
        HumanMessage(content="summarize page 5 and make a lesson from it", id="h1"),
        AIMessage(content="Page 5 summary", id="a1"),
        step,
    ]
    result, request = _drive_chat_node(monkeypatch, router, messages, llm)
    assert request.pending_steps == [] and request.step_text is None
    assert "step_text" not in result["turn_ctx"]
    last_human = [m for m in llm.seen[0] if isinstance(m, HumanMessage)][-1]
    assert last_human.content == "make a lesson from the previous answer"


def test_a_split_needs_a_chat_request(db, monkeypatch):
    """Without a request to run the later steps, the message is answered whole as before."""
    full = "summarize page 5 and make a lesson from it"
    classify, calls = _step_router(full, ["summarize page 5", "make a lesson"], {})
    llm = _LessonLlm("both")
    _patch_chat_node(monkeypatch, llm, classify)
    rag_service.chat_node(
        {"messages": [HumanMessage(content=full, id="h1")]},
        config={"configurable": {"thread_id": THREAD}},
    )
    assert len(calls) == 1
    last_human = [m for m in llm.seen[0] if isinstance(m, HumanMessage)][-1]
    assert last_human.content == full


def test_splitter_runs_only_when_the_wording_hints_at_a_second_task(monkeypatch):
    calls = []

    class _SplitLlm:
        # Plain text, as gpt-oss on Groq answers (structured output failed there: tool_use_failed).
        def invoke(self, prompt):
            calls.append(prompt)
            return AIMessage(content='["summarize the pdf", "make 5 MCQs from the previous answer"]')

    monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: _SplitLlm())
    split = rag_service._split_message_into_steps
    assert split("make a lesson on fractions with a quiz at the end", user_id=1, provider="openai") is None
    assert split("what is on page 5?", user_id=1, provider="openai") is None
    assert calls == []
    assert split("summarize the pdf and then make 5 MCQs", user_id=1, provider="openai") == [
        "summarize the pdf", "make 5 MCQs from the previous answer",
    ]
    assert "summarize the pdf and then make 5 MCQs" in calls[0]
    monkeypatch.setenv("RAG_CHAT_MAX_STEPS", "1")
    assert split("summarize the pdf and then make 5 MCQs", user_id=1, provider="openai") is None


def test_chat_node_uses_the_splitter_when_the_router_leaves_steps_empty(db, monkeypatch):
    full = "summarize the pdf and then make 5 MCQs from the summary"
    steps = ["summarize the pdf", "make 5 MCQs from the previous answer (the summary of the pdf)"]
    classify, calls = _step_router(full, None, {steps[0]: rag_service.RouterOutput(intent="document_qa")})
    llm = _LessonLlm("The pdf covers quadratic equations.")
    _patch_chat_node(monkeypatch, llm, classify)
    monkeypatch.setattr(
        rag_service, "_split_message_into_steps", lambda text, user_id, provider: list(steps)
    )
    token = begin_turn_request("id:h1", THREAD)
    try:
        rag_service.chat_node(
            {"messages": [HumanMessage(content=full, id="h1")]},
            config={"configurable": {"thread_id": THREAD}},
        )
        assert rag_service.take_chat_pending_steps("id:h1", THREAD) == steps[1:]
    finally:
        end_turn_request(token)
    assert [c["last_user_msg_text"] for c in calls] == [full, steps[0]]
    last_human = [m for m in llm.seen[0] if isinstance(m, HumanMessage)][-1]
    assert last_human.content == steps[0]


def test_step_list_parsing():
    parse = rag_service._parse_step_list
    assert parse('["a", "b"]') == ["a", "b"]
    assert parse('{\n  "steps": ["a", "b"]\n}') == ["a", "b"]
    assert parse('```json\n["a", "b"]\n```') == ["a", "b"]
    assert parse("[]") == []
    assert parse("no list here") is None and parse("") is None


def test_reply_is_not_the_lesson():
    lesson = "# Lesson\n" + "body " * 200
    assert rag_service._reply_is_not_the_lesson("The lesson has been created and saved.", lesson)
    assert rag_service._reply_is_not_the_lesson("", lesson)
    assert not rag_service._reply_is_not_the_lesson(lesson, lesson)
    assert not rag_service._reply_is_not_the_lesson("short", "")


def test_a_confirmation_after_a_saved_lesson_shows_the_lesson_and_skips_the_gate(db, monkeypatch):
    """Staging UI test: 'lesson on pages 2 to 3' was saved, but the chat showed only
    'The lesson ... has been created and saved', and the gate rewrote unsaved lessons."""
    saved = "# Lesson: Pages 2-3\n\n## Objectives\n" + "Use logarithm laws (Source: p. 2). " * 40
    _update(saved)
    call = {"name": "update_lesson_tool", "args": {"full_lesson_text": saved}, "id": "u1", "type": "tool_call"}
    messages = [
        HumanMessage(content="lesson on pages 2 to 3", id="h1"),
        AIMessage(content="", tool_calls=[call], id="a1"),
        ToolMessage(content=json.dumps({"success": True, "reason": "Lesson draft updated."}),
                    tool_call_id="u1", name="update_lesson_tool", id="t1"),
    ]
    router = rag_service.RouterOutput(intent="lesson_generation", target="pages", page_start=2, page_end=3)
    llm = _LessonLlm("The lesson covering pages 2-3 has been created and saved.")
    gate_calls = []
    monkeypatch.setattr(
        rag_service, "_answer_quality_gate_eval_and_maybe_regenerate",
        lambda **kwargs: gate_calls.append(1) or (kwargs["response_content"], kwargs["response"]),
    )
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm, has_document=True)
    assert result["messages"][-1].content == saved.strip()
    assert gate_calls == []


def test_save_request_names_the_active_lesson(db, monkeypatch):
    token = begin_turn_request("id:setup-save", THREAD)
    try:
        _update("# Second lesson\nbody")          # an edit of the bootstrapped lesson
    finally:
        end_turn_request(token)
    ws = chat_workspace.load_for_thread(THREAD)
    active = chat_workspace.active_lesson(ws)
    messages = [HumanMessage(content="save this lesson", id="h-save")]
    llm = _LessonLlm("Saved.")
    _drive_chat_node(monkeypatch, rag_service.RouterOutput(intent="lesson_save"), messages, llm)
    system = llm.seen[0][0].content
    assert f"Save request: the lesson to save is {active['id']}" in system
    assert "do not ask which lesson" in system


def test_mcqs_from_a_lesson_edit_that_lesson():
    """Staging UI test: 'make 5 MCQs from this lesson' opened L4, a copy of L3 with the MCQs."""
    router = rag_service.RouterOutput(
        intent="lesson_generation", target="lesson", referenced_lesson="L3", lesson_requirements="5 MCQs",
    )
    edited = rag_service._lesson_add_on_as_edit(router, "make 5 MCQs from this lesson")
    assert edited.intent == "lesson_modification" and edited.referenced_lesson == "L3"
    assert rag_service._lesson_add_on_as_edit(router, "is lesson ka quiz banao").intent == "lesson_modification"
    # An explicitly new lesson, or one that is not questions/practice, still opens a new lesson.
    assert rag_service._lesson_add_on_as_edit(router, "make a new lesson with MCQs from L3").intent == "lesson_generation"
    plain = rag_service.RouterOutput(intent="lesson_generation", target="lesson", referenced_lesson="L3")
    assert rag_service._lesson_add_on_as_edit(plain, "make a shorter lesson from L3").intent == "lesson_generation"
    topic = rag_service.RouterOutput(intent="lesson_generation", target="topic", topic="x")
    assert rag_service._lesson_add_on_as_edit(topic, "lesson on x with MCQs") is topic


def test_edit_summary_shows_only_the_changed_sections():
    base = "## Lesson Title: Logs\n\n### Objectives\n" + "Know logs. " * 30 + "\n\n### Summary\n" + "Done. " * 30
    mcqs = "### Multiple-Choice Questions\n1. What is log 100?\n- A) 2\n- B) 10"
    ws = chat_workspace.empty_workspace()
    lesson = chat_workspace.add_lesson(ws, base, "Logs")
    assert chat_workspace.edit_summary(ws) is None            # no earlier version yet
    chat_workspace.add_version(lesson, base.replace("### Summary", mcqs + "\n\n### Summary"))
    summary = chat_workspace.edit_summary(ws)
    assert summary.startswith(f'Updated lesson {lesson["id"]} "Logs" (now version 2 of 2).')
    assert summary.endswith(mcqs) and "Know logs" not in summary
    chat_workspace.add_version(lesson, "## Totally different\n\nnew text " * 20)
    assert chat_workspace.edit_summary(ws) is None            # rewritten: show the whole lesson


def test_a_lesson_edit_reply_shows_only_the_changed_part(db, monkeypatch):
    chat_workspace.load_for_thread(THREAD)                     # v1 = OLD_LESSON
    added = "## Practice\n1. Solve x^2-4=0."
    edited = OLD_LESSON + "\n\n" + added
    token = begin_turn_request("id:setup-edit", THREAD)
    try:
        assert _update(edited)["success"] is True
    finally:
        end_turn_request(token)
    call = {"name": "update_lesson_tool", "args": {"full_lesson_text": edited}, "id": "e1", "type": "tool_call"}
    messages = [
        HumanMessage(content="add a practice question", id="h-edit"),
        AIMessage(content="", tool_calls=[call], id="a-edit"),
        ToolMessage(content=json.dumps({"success": True, "reason": "Lesson draft updated."}),
                    tool_call_id="e1", name="update_lesson_tool", id="t-edit"),
    ]
    llm = _LessonLlm(edited)                                   # the model repeats the whole lesson
    router = rag_service.RouterOutput(intent="lesson_modification")
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm)
    reply = result["messages"][-1].content
    assert reply.startswith("Updated lesson") and reply.endswith(added)
    assert "Objectives" not in reply


def test_show_full_lesson_returns_the_active_lesson(db, monkeypatch):
    chat_workspace.load_for_thread(THREAD)
    messages = [HumanMessage(content="show the full lesson", id="h-show")]
    llm = _LessonLlm("should not be called")
    router = rag_service.RouterOutput(intent="lesson_qa", lesson_version_action="show")
    result, _ = _drive_chat_node(monkeypatch, router, messages, llm)
    assert OLD_LESSON in result["messages"][-1].content
    assert llm.seen == []
    assert rag_service._SHOW_FULL_LESSON_RE.search("poora lesson dikhao")
    assert not rag_service._SHOW_FULL_LESSON_RE.search("explain the lesson")


def test_page_range_example_fits_the_document():
    from app.utils import lesson_sources
    small = lesson_sources.options_reply([], [], num_pages=8, language="en")
    assert "pages 1-3" in small and "10-15" not in small
    assert "pages 10-15" in lesson_sources.options_reply([], [], num_pages=200, language="en")
