"""PDF chat: rejected tool calls, numbered questions, evidence labels, lost answers."""
from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.utils.question_lookup import find_question_chunks, requested_question_numbers

rs = pytest.importorskip("app.utils.rag_service")

TOOL_ERROR = (
    "Error code: 400 - {'error': {'message': 'Tool choice is none, but model called a tool', "
    "'type': 'invalid_request_error', 'code': 'tool_use_failed', 'failed_generation': '{}'}}"
)


@pytest.mark.parametrize("text,expected", [
    ("show me the question no 10", [10]),
    ("Q10", [10]),
    ("q.10 please", [10]),
    ("Question #10?", [10]),
    ("question number 10", [10]),
    ("sawal no 10 dikhao", [10]),
    ("سوال نمبر 10", [10]),
    ("show the 10th question", [10]),
    ("questions 3, 5 and 7", [3, 5, 7]),
    ("how many questions are present", []),
    ("make 10 questions", []),
    ("page 10", []),
    ("how did you get 2x in the question", []),
    ("question 10x", []),
    ("", []),
])
def test_requested_question_numbers(text, expected):
    assert requested_question_numbers(text) == expected


CHUNKS = [
    {"text": "Unit 2\nQ1. First?\nA. 1\nQ2. Second?\nA. 2", "page": 1, "source": "d", "chunk_index": 0},
    {"text": "Q9. Product?\nA. 10\n\nQ10. The decimal form of 2/15 is ___\nA. 0.13", "page": 2, "source": "d", "chunk_index": 1},
    {"text": "B. 0.1515\nQ11. Distributive, 81 x 450?\nA. 1", "page": 3, "source": "d", "chunk_index": 2},
    {"text": "Answer Key\n| 10 | C |", "page": 5, "source": "d", "chunk_index": 3},
]


def test_question_is_found_with_the_chunk_its_options_continue_in():
    assert [c["page"] for c in find_question_chunks(CHUNKS, 10)] == [2, 3]
    assert [c["page"] for c in find_question_chunks(CHUNKS, 1)] == [1]
    assert find_question_chunks(CHUNKS, 40) == []


def test_plain_numbered_lines_are_used_only_without_labelled_questions():
    plain = [{"text": "1. One?\n2. Two?\n3.5 metres", "page": 1}, {"text": "12. Twelve?", "page": 2}]
    assert [c["page"] for c in find_question_chunks(plain, 2)] == [1, 2]
    assert find_question_chunks(plain, 3) == []


@pytest.mark.parametrize("raw,clean", [
    ("There are 20 MCQs.【Evidence 2†page=1】", "There are 20 MCQs."),
    ("It is 5 【3†source】 here", "It is 5 here"),
    ("See [Evidence 1 | Page 2 | Chunk 3 | Source a.pdf] now", "See now"),
    ("Evidence of learning [1, 2] (page 3)", "Evidence of learning [1, 2] (page 3)"),
])
def test_evidence_labels_never_reach_the_reader(raw, clean):
    assert rs._sanitize_user_facing_response(raw) == clean


class FakeLLM:
    """Plays a script; records which tools each call offered."""

    def __init__(self, script, calls=None, tools=()):
        self.script, self.calls, self.tools = script, calls if calls is not None else [], tools

    def bind_tools(self, tools):
        return FakeLLM(self.script, self.calls, tuple(t.name for t in tools))

    def bind(self, **_kwargs):
        return self

    def invoke(self, messages, config=None):
        self.calls.append((self.tools, messages))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _run(monkeypatch, intent, script, *, has_document=True, tools=(), limit_reached=False):
    monkeypatch.setattr(rs, "_answer_quality_gate_eval_and_maybe_regenerate",
                        lambda **k: (k["response_content"], k["response"]))
    monkeypatch.setattr(rs, "_chat_handle_lesson_state_and_persistence", lambda **k: k["response"])
    llm = FakeLLM(script)
    prep = rs._ChatTurnSystemPrep(
        system_message=SystemMessage(content="sys"), prefetch_evidence_for_eval="",
        conversation_messages=[HumanMessage(content="can you display")],
        last_user_msg_text="can you display", is_lesson_creation_turn=False,
        tool_rounds_current_turn=0, tool_round_limit_reached=limit_reached,
        max_tool_rounds_per_turn=15, own_answer_followup_active=False, router_intent=intent,
        meta_conversation_active=intent == "meta_conversation", requested_brevity=False,
        prefetch_branch="none", intent_tool_names=tools,
    )
    out = rs._chat_invoke_llm_with_retry(
        state={}, config=None, thread_id_str="user_1_conv_1_x", user_id=1, provider="test",
        user_llm=llm, user_llm_with_tools=llm, user_llm_structured_output=None, prep=prep,
        has_document=has_document, short_mode_active=False, token_pressure_active=False,
        perf_steps=[], perf_started=0.0, _mark_step=lambda *_: None,
    )
    return out["messages"][-1], llm.calls


def test_vague_turn_gets_document_tools_after_a_rejected_tool_call(monkeypatch):
    call = AIMessage(content="", tool_calls=[{"name": "rag_tool", "args": {"query": "Question 10"}, "id": "1"}])
    reply, calls = _run(monkeypatch, "clarification", [Exception(TOOL_ERROR), call])
    assert reply.tool_calls[0]["name"] == "rag_tool"
    assert [c[0] for c in calls] == [(), ("rag_tool", "get_page_tool")]


@pytest.mark.parametrize("intent,has_document,limit", [
    ("meta_conversation", True, False), ("greeting_casual", True, False),
    ("clarification", False, False), ("clarification", True, True),
])
def test_other_turns_are_told_to_answer_without_tools(monkeypatch, intent, has_document, limit):
    reply, calls = _run(monkeypatch, intent, [Exception(TOOL_ERROR), AIMessage(content="Hello")],
                        has_document=has_document, limit_reached=limit)
    assert reply.content == "Hello"
    assert all(c[0] == () for c in calls)
    assert "No tools are available" in calls[1][1][-1].content


def test_provider_error_text_is_never_shown(monkeypatch):
    for error in (TOOL_ERROR, "Connection error: groq at 10.0.0.1", "boom secret"):
        reply, _ = _run(monkeypatch, "document_qa", [Exception(error)] * 4, tools=("rag_tool",))
        assert reply.content.startswith("⚠️")
        assert error not in reply.content and "Error details" not in reply.content


def test_last_turn_route_returns_only_the_owners_saved_answer(tmp_path, monkeypatch):
    from flask import Flask
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.models.database_models import Base, ChatHistory, Conversation, RAGThread, User
    from app.routes import rag_routes

    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}")
    Base.metadata.create_all(
        engine, tables=[m.__table__ for m in (User, Conversation, ChatHistory, RAGThread)]
    )
    db = sessionmaker(bind=engine)()
    thread = "user_7_conv_3_1_a"
    db.add(Conversation(id=3, user_id=7, title="t"))
    db.add(RAGThread(thread_id=thread, user_id=7, name="t"))
    asked = datetime.utcnow() - timedelta(seconds=90)
    db.add(ChatHistory(id=1, conversation_id=3, role="user", message="Q10", created_at=asked))
    db.add(ChatHistory(id=2, conversation_id=3, role="bot", message="Answer", created_at=asked))
    db.commit()
    monkeypatch.setattr(rag_routes, "get_db", lambda: db)
    monkeypatch.setattr(rag_routes, "is_chat_locked", lambda key: True)
    view = rag_routes.chat_last_turn
    while hasattr(view, "__wrapped__"):
        view = view.__wrapped__

    app = Flask(__name__)
    app.secret_key = "x"

    def get(user_id):
        with app.test_request_context():
            from flask import session
            session["user_id"] = user_id
            return app.make_response(view(thread))

    body = get(7).get_json()
    assert body["in_progress"] is True
    assert (body["turn"]["question"], body["turn"]["message"]) == ("Q10", "Answer")
    assert 85 < body["turn"]["age_seconds"] < 120
    assert body["turn"]["conversation_id"] == 3
    assert get(8).status_code == 404
