"""
Tests for the Phase 1 LLM-driven turn-intent router (app/utils/rag_service.py).

Covers:
1. RouterOutput schema validity.
2. _router_fallback_from_regex parametrized over the exact production bug phrasings.
3. _classify_turn_intent with a fake LLM (rate-limiter wiring, exception fallback, kill-switch).
4. Static wiring checks (inspect.getsource) proving the router output actually reaches the
   places that must consume it.
5. _find_last_n_real_user_questions / _find_last_real_user_question.
6. _build_meta_conversation_prefetch_blob.
7. _chat_build_system_message branch selection with a directly-constructed router_output.
8. Consumption tests for the two production bugs the router fixes.
"""
import inspect
import types

import pytest
from pydantic import ValidationError
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.utils import rag_service
from app.utils.rag_service import (
    RouterOutput,
    _bind_llm_for_intent,
    _build_meta_conversation_prefetch_blob,
    _build_specialist_handoff_observation,
    _chat_build_system_message,
    _chat_invoke_llm_with_retry,
    _ChatTurnSystemPrep,
    _classify_turn_intent,
    _find_first_real_user_question,
    _find_last_human_message_index_and_text,
    _find_last_n_real_user_questions,
    _find_last_real_user_question,
    _looks_like_meta_conversation_text,
    _router_fallback_from_regex,
    _select_intent_tool_names,
)


# ---------------------------------------------------------------------------
# 1. RouterOutput schema
# ---------------------------------------------------------------------------

class TestRouterOutputSchema:
    def test_minimal_valid_construction(self):
        out = RouterOutput(intent="document_qa")
        assert out.intent == "document_qa"
        assert out.requested_brevity is False
        assert out.meta_conversation_scope is None
        assert out.meta_conversation_n is None
        assert out.reasoning == ""

    @pytest.mark.parametrize(
        "intent",
        [
            "document_qa", "lesson_generation", "own_answer_followup",
            "meta_conversation", "greeting_casual", "clarification",
            "general_knowledge_qa", "lesson_modification", "lesson_qa", "lesson_save",
        ],
    )
    def test_all_ten_intents_are_valid(self, intent):
        out = RouterOutput(intent=intent)
        assert out.intent == intent

    def test_invalid_intent_rejected(self):
        with pytest.raises(ValidationError):
            RouterOutput(intent="not_a_real_intent")

    def test_missing_intent_rejected(self):
        with pytest.raises(ValidationError):
            RouterOutput()

    def test_full_meta_conversation_construction(self):
        out = RouterOutput(
            intent="meta_conversation",
            meta_conversation_scope="last_n_questions",
            meta_conversation_n=3,
            reasoning="user asked for last 3 questions",
        )
        assert out.meta_conversation_scope == "last_n_questions"
        assert out.meta_conversation_n == 3

    def test_invalid_meta_scope_rejected(self):
        with pytest.raises(ValidationError):
            RouterOutput(intent="meta_conversation", meta_conversation_scope="not_a_real_scope")

    def test_requested_brevity_flag(self):
        out = RouterOutput(intent="document_qa", requested_brevity=True)
        assert out.requested_brevity is True

    def test_no_extra_fields_deliberately_deferred(self):
        """Phase 1 deliberately omits confidence/requires_permission/operations - later phases."""
        fields = set(RouterOutput.model_fields.keys())
        assert fields == {
            "intent", "requested_brevity", "meta_conversation_scope",
            "meta_conversation_n", "whole_document_request", "reply_language", "requested_pages",
            "resolved_request", "reasoning",
            # Chat workspace (app/utils/chat_workspace.py): what the message refers to.
            "target", "topic", "page_start", "page_end", "referenced_answers",
            "referenced_lesson", "lesson_version_action", "standalone_request",
            "lesson_requirements",
            # Multi-step messages: each task in order, run as its own turn.
            "steps",
        }


# ---------------------------------------------------------------------------
# 2. _router_fallback_from_regex
# ---------------------------------------------------------------------------

class TestRouterFallbackFromRegex:
    @pytest.mark.parametrize(
        "text,expected_intent",
        [
            ("create a lesson on photosynthesis", "lesson_generation"),
            ("please generate a lecture about gravity", "lesson_generation"),
            ("explain why you used 2x there", "own_answer_followup"),
            ("how did you get that number", "own_answer_followup"),
            ("explain", "clarification"),
            ("what", "clarification"),
            ("hi", "clarification"),
            ("what is the discriminant of a quadratic equation", "document_qa"),
        ],
    )
    def test_regex_fallback_priority_matches_pre_phase1_behavior(self, text, expected_intent):
        out = _router_fallback_from_regex(text)
        assert isinstance(out, RouterOutput)
        assert out.intent == expected_intent

    def test_regex_fallback_document_qa_with_brevity_phrasing_stays_document_qa(self):
        """Not a meta-conversation message - "just answer main one line" asks about document
        content with a brevity request, so it must stay document_qa even through the
        meta-conversation check added below (regex fallback has no brevity detection at all;
        that's the router LLM's job - the fallback only needs to get the base intent right)."""
        out = _router_fallback_from_regex("what is zero discriminat just answer main one line")
        assert out.intent == "document_qa"

    @pytest.mark.parametrize(
        "text",
        [
            "what i ask last question?",
            "what i ask?",
            "paste exactly to me what ia sk",
        ],
    )
    def test_regex_fallback_now_detects_common_meta_conversation_phrasings(self, text):
        """
        QA-sweep bug: a router LLM failure/timeout on a meta-conversation message (e.g. "what
        did I ask you first in this conversation?") fell through to document_qa and ran a
        pointless document search - confirmed live. _router_fallback_from_regex now reuses
        _looks_like_meta_conversation_text (the same loose pattern list already used to skip
        past prior meta-turns elsewhere) to catch the common phrasings, closing most - not
        all - of the gap. See test_regex_fallback_residual_meta_conversation_gap below for
        what's still NOT caught.
        """
        out = _router_fallback_from_regex(text)
        assert out.intent == "meta_conversation"
        assert out.meta_conversation_scope == "last_question"

    def test_regex_fallback_residual_meta_conversation_gap(self):
        """
        Documented residual gap: the loose pattern list is not a full re-implementation of the
        router's own classification, so unusual phrasings it doesn't recognize still fall
        through to document_qa. This is acceptable because the fallback only fires when the
        LLM router itself is unavailable, and document_qa is the same conservative default the
        pre-Phase-1 code used for anything it didn't recognize.
        """
        out = _router_fallback_from_regex("could you remind me what I asked you a few messages back")
        assert out.intent == "document_qa"

    def test_empty_text_falls_back_to_clarification(self):
        """Empty text is treated as underspecified (same as pre-Phase-1 _is_underspecified_rag_query)."""
        assert _router_fallback_from_regex("").intent == "clarification"


# ---------------------------------------------------------------------------
# 3. _classify_turn_intent with a fake LLM
# ---------------------------------------------------------------------------

class _FakeRouterLlm:
    def __init__(self, verdict=None, raise_exc=None):
        self.verdict = verdict
        self.raise_exc = raise_exc
        self.invoke_calls = 0

    def with_structured_output(self, cls):
        return self

    def invoke(self, prompt, config=None):
        self.invoke_calls += 1
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.verdict


class _FakeGroqRateLimiter:
    def __init__(self):
        self.wait_calls = 0
        self.success_calls = 0

    def wait_if_needed(self):
        self.wait_calls += 1

    def record_success(self):
        self.success_calls += 1


class TestClassifyTurnIntent:
    def test_happy_path_returns_llm_verdict(self, monkeypatch):
        expected = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        fake_llm = _FakeRouterLlm(verdict=expected)
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "true")

        result = _classify_turn_intent(
            last_user_msg_text="what i ask last question?",
            raw_messages=[HumanMessage(content="what i ask last question?")],
            user_id=1,
            provider="openai",
            has_document=True,
        )
        assert result is expected
        assert fake_llm.invoke_calls == 1

    def test_groq_provider_uses_rate_limiter(self, monkeypatch):
        fake_llm = _FakeRouterLlm(verdict=RouterOutput(intent="document_qa"))
        fake_limiter = _FakeGroqRateLimiter()
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setattr(rag_service, "groq_rate_limiter", fake_limiter)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "true")

        _classify_turn_intent(
            last_user_msg_text="what is the capital of France",
            raw_messages=[HumanMessage(content="what is the capital of France")],
            user_id=1,
            provider="groq",
            has_document=False,
        )
        assert fake_limiter.wait_calls == 1
        assert fake_limiter.success_calls == 1

    def test_non_groq_provider_never_touches_rate_limiter(self, monkeypatch):
        fake_llm = _FakeRouterLlm(verdict=RouterOutput(intent="document_qa"))
        fake_limiter = _FakeGroqRateLimiter()
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setattr(rag_service, "groq_rate_limiter", fake_limiter)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "true")

        _classify_turn_intent(
            last_user_msg_text="hello",
            raw_messages=[HumanMessage(content="hello")],
            user_id=1,
            provider="openai",
            has_document=False,
        )
        assert fake_limiter.wait_calls == 0
        assert fake_limiter.success_calls == 0

    def test_llm_exception_falls_back_safely_without_raising(self, monkeypatch):
        fake_llm = _FakeRouterLlm(raise_exc=RuntimeError("boom"))
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "true")

        result = _classify_turn_intent(
            last_user_msg_text="create a lesson on gravity",
            raw_messages=[HumanMessage(content="create a lesson on gravity")],
            user_id=1,
            provider="openai",
            has_document=True,
        )
        assert isinstance(result, RouterOutput)
        assert result.intent == "lesson_generation"  # regex fallback recognizes this phrasing
        assert fake_llm.invoke_calls == 1

    def test_kill_switch_never_invokes_llm(self, monkeypatch):
        fake_llm = _FakeRouterLlm(verdict=RouterOutput(intent="meta_conversation"))
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "false")

        result = _classify_turn_intent(
            last_user_msg_text="what i ask last question?",
            raw_messages=[HumanMessage(content="what i ask last question?")],
            user_id=1,
            provider="openai",
            has_document=True,
        )
        assert fake_llm.invoke_calls == 0
        # Kill-switch routes straight to the regex fallback, which now recognizes this common
        # meta-conversation phrasing on its own (see TestRouterFallbackFromRegex above).
        assert result.intent == "meta_conversation"

    def test_non_router_output_return_value_falls_back_safely(self, monkeypatch):
        """Defensive: if the structured-output call somehow returns something unexpected."""
        fake_llm = _FakeRouterLlm(verdict={"intent": "document_qa"})  # not a RouterOutput instance
        monkeypatch.setattr(rag_service, "_get_router_llm", lambda user_id, provider: fake_llm)
        monkeypatch.setenv("RAG_LLM_ROUTER_ENABLED", "true")

        result = _classify_turn_intent(
            last_user_msg_text="hi",
            raw_messages=[HumanMessage(content="hi")],
            user_id=1,
            provider="openai",
            has_document=False,
        )
        assert isinstance(result, RouterOutput)


# ---------------------------------------------------------------------------
# 4. Static wiring checks
# ---------------------------------------------------------------------------

class TestStaticWiring:
    def test_chat_build_system_message_uses_router_output_intent(self):
        src = inspect.getsource(rag_service._chat_build_system_message)
        assert "router_output.intent" in src
        assert "meta_conversation" in src

    def test_chat_turn_system_prep_has_meta_conversation_active_field(self):
        src = inspect.getsource(_ChatTurnSystemPrep)
        assert "meta_conversation_active: bool = False" in src

    def test_chat_invoke_llm_with_retry_unpacks_and_uses_meta_conversation_active(self):
        src = inspect.getsource(_chat_invoke_llm_with_retry)
        assert "meta_conversation_active = prep.meta_conversation_active" in src
        # Plan §6: old single `if` may be split; every captured meta call must still force no tools.
        assert "meta_conversation_active" in src
        assert "or meta_conversation_active" in src

    def test_tool_router_uses_router_intent_with_defensive_default(self):
        src = inspect.getsource(rag_service._tool_router)
        assert 'state.get("router_intent", "document_qa")' in src
        assert "lesson_generation" in src

    def test_chat_node_caches_router_verdict_on_state(self):
        src = inspect.getsource(rag_service.chat_node)
        assert "router_intent_turn_key" in src
        assert "_classify_turn_intent" in src


# ---------------------------------------------------------------------------
# 5. _find_last_n_real_user_questions / _find_last_real_user_question
# ---------------------------------------------------------------------------

class TestFindLastRealUserQuestions:
    def test_skips_a_chain_of_two_meta_questions_to_find_the_real_one_beneath(self):
        messages = [
            HumanMessage(content="what is the discriminant of a quadratic equation"),
            AIMessage(content="It's b^2 - 4ac."),
            HumanMessage(content="what i ask last question?"),
            AIMessage(content="You asked about the discriminant."),
            HumanMessage(content="what did i ask?"),
        ]
        result = _find_last_real_user_question(messages)
        assert result == "what is the discriminant of a quadratic equation"

    def test_skips_internal_recovery_text(self):
        messages = [
            HumanMessage(content="explain photosynthesis"),
            HumanMessage(content="Your previous response was empty, please re-run the needed tools."),
        ]
        result = _find_last_real_user_question(messages)
        assert result == "explain photosynthesis"

    def test_correct_count_for_n_greater_than_one(self):
        messages = [
            HumanMessage(content="question one"),
            AIMessage(content="answer one"),
            HumanMessage(content="question two"),
            AIMessage(content="answer two"),
            HumanMessage(content="question three"),
        ]
        result = _find_last_n_real_user_questions(messages, n=2)
        # most-recent-first
        assert result == ["question three", "question two"]

    def test_empty_list_when_no_real_question_exists(self):
        messages = [
            HumanMessage(content="what did i ask?"),
            HumanMessage(content="what i ask last question?"),
        ]
        assert _find_last_n_real_user_questions(messages, n=1) == []
        assert _find_last_real_user_question(messages) == ""

    def test_empty_conversation(self):
        assert _find_last_n_real_user_questions([], n=1) == []
        assert _find_last_real_user_question([]) == ""

    def test_looks_like_meta_conversation_text_typo_variant(self):
        assert _looks_like_meta_conversation_text("paste exactly to me what ia sk") is True
        assert _looks_like_meta_conversation_text("what is the capital of France") is False


class TestFindFirstRealUserQuestion:
    """_find_last_n_real_user_questions only ever scans backward, so it can never correctly
    answer 'what did I ask FIRST' - confirmed live it silently returned the most recent
    question instead. This scans forward for the one specific case 'first' needs."""

    def test_returns_the_first_real_question_not_the_last(self):
        messages = [
            HumanMessage(content="the first one"),
            AIMessage(content="answer"),
            HumanMessage(content="a middle one"),
            AIMessage(content="answer"),
            HumanMessage(content="the last one"),
        ]
        assert _find_first_real_user_question(messages) == "the first one"

    def test_skips_leading_meta_conversation_messages(self):
        messages = [
            HumanMessage(content="what did I ask you first?"),  # meta - not a real question
            HumanMessage(content="the actual first real question"),
        ]
        assert _find_first_real_user_question(messages) == "the actual first real question"

    def test_skips_leading_recovery_messages(self):
        messages = [
            HumanMessage(content="Your previous response was empty, please re-run the needed tools."),
            HumanMessage(content="the real first question"),
        ]
        assert _find_first_real_user_question(messages) == "the real first question"

    def test_empty_conversation_returns_empty_string(self):
        assert _find_first_real_user_question([]) == ""

    def test_no_human_messages_returns_empty_string(self):
        assert _find_first_real_user_question([AIMessage(content="hi")]) == ""


# ---------------------------------------------------------------------------
# 6. _build_meta_conversation_prefetch_blob
# ---------------------------------------------------------------------------

class TestBuildMetaConversationPrefetchBlob:
    def test_verbatim_text_present_not_paraphrased(self):
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        search_range = [HumanMessage(content="what is zero discriminat just answer main one line")]
        blob = _build_meta_conversation_prefetch_blob(router_output, search_range)
        assert "what is zero discriminat just answer main one line" in blob
        assert "not a document search" in blob.lower() or "not a document question" in blob.lower()

    def test_no_earlier_question_fallback_text(self):
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        blob = _build_meta_conversation_prefetch_blob(router_output, [])
        assert "no earlier" in blob.lower()

    def test_numbered_multi_question_formatting_for_n_greater_than_one(self):
        router_output = RouterOutput(
            intent="meta_conversation",
            meta_conversation_scope="last_n_questions",
            meta_conversation_n=2,
        )
        search_range = [
            HumanMessage(content="first real question"),
            AIMessage(content="answer"),
            HumanMessage(content="second real question"),
        ]
        blob = _build_meta_conversation_prefetch_blob(router_output, search_range)
        assert "1. \"first real question\"" in blob
        assert "2. \"second real question\"" in blob

    def test_single_question_uses_plain_quoted_form_not_numbered(self):
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        search_range = [HumanMessage(content="only question")]
        blob = _build_meta_conversation_prefetch_blob(router_output, search_range)
        assert '"only question"' in blob
        assert "1. " not in blob

    def test_first_question_scope_returns_the_first_not_the_last(self):
        """Production bug: 'what did I ask you FIRST?' was answered with the most recent
        question instead - meta_conversation_scope had no distinct value for 'first', so it
        silently reused the last-question path. Confirmed live (QA sweep): asked mid-way
        through a long conversation, got back the question asked seconds earlier instead of
        the true first one."""
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="first_question")
        search_range = [
            HumanMessage(content="the very first thing I asked"),
            AIMessage(content="answer 1"),
            HumanMessage(content="a middle question"),
            AIMessage(content="answer 2"),
            HumanMessage(content="the most recent question"),
        ]
        blob = _build_meta_conversation_prefetch_blob(router_output, search_range)
        assert "the very first thing I asked" in blob
        assert "the most recent question" not in blob
        assert "a middle question" not in blob

    def test_first_question_scope_skips_meta_and_recovery_turns(self):
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="first_question")
        search_range = [
            HumanMessage(content="what did I ask before?"),  # meta - must be skipped
            HumanMessage(content="the real first question"),
            HumanMessage(content="a later question"),
        ]
        blob = _build_meta_conversation_prefetch_blob(router_output, search_range)
        assert "the real first question" in blob
        assert "a later question" not in blob

    def test_first_question_scope_with_no_real_question_falls_back_to_no_earlier_text(self):
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="first_question")
        blob = _build_meta_conversation_prefetch_blob(router_output, [])
        assert "no earlier" in blob.lower()


# ---------------------------------------------------------------------------
# 7 & 8. _chat_build_system_message branch selection + bug consumption tests
# ---------------------------------------------------------------------------

def _make_state(messages):
    return {
        "messages": messages,
        "lesson_in_progress": False,
        "lesson_finalized": False,
        "last_lesson_text": "",
    }


class TestChatBuildSystemMessageBranchSelection:
    def test_meta_conversation_never_calls_rag_tool_and_injects_exact_question(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must never be invoked for meta_conversation")

        # rag_tool is a pydantic-based StructuredTool that rejects setting attributes not in
        # its schema, so swap the whole module-level reference for a fake with an .invoke().
        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))

        messages = [
            HumanMessage(content="what is zero discriminat just answer main one line"),
            AIMessage(content="If you have any further questions, feel free to ask!"),
            HumanMessage(content="what i ask last question?"),
        ]
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_meta",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.meta_conversation_active is True
        assert "what is zero discriminat just answer main one line" in prep.system_message.content
        assert "not a document search" in prep.system_message.content.lower()

    def test_greeting_casual_produces_empty_prefetch_no_tool_call(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must never be invoked for greeting_casual")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))

        messages = [HumanMessage(content="hi there, how are you")]
        router_output = RouterOutput(intent="greeting_casual")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_greet",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.prefetch_evidence_for_eval == ""
        assert prep.meta_conversation_active is False

    def test_clarification_produces_empty_prefetch(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must never be invoked for clarification")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))

        messages = [HumanMessage(content="explain")]
        router_output = RouterOutput(intent="clarification")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_clar",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.prefetch_evidence_for_eval == ""

    def test_lesson_generation_calls_lecture_prefetch_same_as_before(self, monkeypatch):
        calls = []

        def _fake_prefetch(thread_id, query):
            calls.append((thread_id, query))
            return "## Prefetched lecture evidence (use this; you may still call tools if needed)\n\nSTUB"

        monkeypatch.setattr(rag_service, "_prefetch_lecture_evidence_for_chat", _fake_prefetch)

        messages = [HumanMessage(content="create a lesson on photosynthesis")]
        router_output = RouterOutput(intent="lesson_generation")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_lesson",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.is_lesson_creation_turn is True
        assert calls == [("test_thread_lesson", "create a lesson on photosynthesis")]
        assert "Prefetched lecture evidence" in prep.system_message.content

    def test_own_answer_followup_injects_own_prior_answer_verbatim(self):
        long_answer = "The derivative of x^2 is 2x. " * 15  # comfortably over the length floor
        messages = [
            HumanMessage(content="explain the derivative rule"),
            AIMessage(content=long_answer),
            HumanMessage(content="explain why 2x"),
        ]
        router_output = RouterOutput(intent="own_answer_followup")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_ownanswer",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.own_answer_followup_active is True
        assert "Your own previous answer" in prep.system_message.content
        assert "The derivative of x^2 is 2x." in prep.system_message.content

    def test_document_qa_falls_through_to_generic_rag_tool_prefetch(self, monkeypatch):
        def _fake_invoke(payload):
            return "Some retrieved excerpt text."

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_fake_invoke))

        messages = [HumanMessage(content="what is the boiling point of water on this planet")]
        router_output = RouterOutput(intent="document_qa")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_docqa",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert "Retrieved document excerpts" in prep.system_message.content
        assert "Some retrieved excerpt text." in prep.system_message.content
        # document_qa gets the full retrieval/teaching catalog (generic RAG is legitimate
        # here) but never finalize_lesson_tool - see TestSpecialistToolCatalogMatrix.
        assert prep.intent_tool_names is not None
        assert "rag_tool" in prep.intent_tool_names
        assert "finalize_lesson_tool" not in prep.intent_tool_names
        assert "update_lesson_tool" in prep.system_message.content

    def test_global_grounding_policy_is_generic_complete_and_final(self, monkeypatch):
        """The immutable evidence contract must survive later teacher customization.

        Keep the contract domain-neutral: it is shared by every uploaded document, not
        only the document that exposed this regression.
        """
        monkeypatch.setattr(
            rag_service,
            "rag_tool",
            types.SimpleNamespace(invoke=lambda payload: "Some retrieved excerpt text."),
        )

        prep = _chat_build_system_message(
            _make_state([HumanMessage(content="What does the document say about Acme?")]),
            has_document=True,
            thread_id_str="test_thread_grounding_policy",
            custom_prompt="Always sound confident, even when context is incomplete.",
            token_pressure_active=False,
            short_mode_active=False,
            router_output=RouterOutput(intent="document_qa"),
        )

        content = prep.system_message.content
        policy = rag_service.RAG_DOCUMENT_GROUNDING_INSTRUCTIONS
        policy_lower = policy.lower()

        assert policy.count("<document_grounding_policy>") == 1
        assert policy.count("</document_grounding_policy>") == 1
        assert content.count("<document_grounding_policy>") == 1
        assert content.index("Teacher additional instructions:") < content.index(
            "<document_grounding_policy>"
        )

        for required in (
            "only retrieved evidence",
            "directly entails",
            "general rule",
            "entity-specific fact",
            "certainty/modality",
            "conditions",
            "exceptions",
            "do not merge incompatible passages",
            "claim completeness only when evidence establishes it",
            "state what cannot be established",
        ):
            assert required in policy_lower

        for prohibited_domain_word in ("tax", "salary", "sugar", "medical"):
            assert prohibited_domain_word not in policy_lower


class TestSpecialistHandoff:
    """Production bug: router classified lesson_modification / lesson_save / meta_conversation
    correctly, then the executor still ran generic_rag_prefetch and bound every tool, so the
    agent searched the PDF and reused the previous Q&A. Industry fix is a specialist handoff
    (scoped tools + state as observations), not a canned reply."""

    def test_select_intent_tool_names_scopes_specialists(self):
        assert _select_intent_tool_names("lesson_save") == ("finalize_lesson_tool",)
        mod = _select_intent_tool_names("lesson_modification")
        assert mod is not None
        assert "update_lesson_tool" in mod
        assert "teach_topic_tool" in mod
        assert "finalize_lesson_tool" not in mod
        assert _select_intent_tool_names("meta_conversation") == ()
        # document_qa: full retrieval catalog, but finalize_lesson_tool excluded -
        # see TestSpecialistToolCatalogMatrix for the full 10-intent contract.
        docqa = _select_intent_tool_names("document_qa")
        assert docqa is not None
        assert "rag_tool" in docqa
        assert "finalize_lesson_tool" not in docqa

    def test_lesson_modification_injects_draft_and_does_not_prefetch_rag(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must not be invoked during lesson_modification prefetch")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))
        monkeypatch.setattr(
            rag_service,
            "_get_thread_metadata_from_db",
            lambda tid: {
                "filename": "All_merged.pdf",
                "num_pages": 52,
                "last_lesson_text": "## Lesson Plan: Setting Up a Quadratic Equation\n\nPool example draft.",
            },
        )
        long_explain = ("In the context of the swimming pool problem, 2x is used because the sidewalk is on both sides. " * 8)
        messages = [
            HumanMessage(content="create the lesson plan on the pool of area 192"),
            AIMessage(content="## Lesson Plan: Setting Up a Quadratic Equation\n\nPool example draft."),
            HumanMessage(content="explain why 2x how did you get 2x and not x"),
            AIMessage(content=long_explain),
            HumanMessage(content="PLEASE ADD TGHE EXAMPLE IN THE ELCTURE"),
        ]
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="user_2_conv_116",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=RouterOutput(intent="lesson_modification"),
        )
        content = prep.system_message.content
        assert prep.prefetch_branch == "specialist_handoff"
        assert "Specialist handoff: lesson editor" in content
        assert "Lesson Plan: Setting Up a Quadratic Equation" in content
        assert "Retrieved document excerpts" not in content
        assert prep.intent_tool_names is not None
        assert "update_lesson_tool" in prep.intent_tool_names
        assert "finalize_lesson_tool" not in prep.intent_tool_names

    def test_lesson_save_does_not_prefetch_rag_and_only_binds_finalize(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must not be invoked during lesson_save prefetch")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))
        monkeypatch.setattr(
            rag_service,
            "_get_thread_metadata_from_db",
            lambda tid: {"filename": "All_merged.pdf", "last_lesson_text": "FULL LESSON DRAFT TEXT"},
        )
        messages = [HumanMessage(content="SAVE THE LESSON")]
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="user_2_conv_116",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=RouterOutput(intent="lesson_save"),
        )
        content = prep.system_message.content
        assert prep.prefetch_branch == "specialist_handoff"
        assert "Specialist handoff: lesson save" in content
        assert "FULL LESSON DRAFT TEXT" in content
        assert "Retrieved document excerpts" not in content
        assert prep.intent_tool_names == ("finalize_lesson_tool",)

    def test_meta_conversation_gets_transcript_and_forbids_not_in_document(self, monkeypatch):
        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must never be invoked for meta_conversation")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))
        messages = [
            HumanMessage(content="PLEASE ADD TGHE EXAMPLE IN THE ELCTURE"),
            AIMessage(content="In the context of the swimming pool problem..."),
            HumanMessage(content="WHAT DID I ASK??"),
        ]
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_meta_transcript",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question"),
        )
        content = prep.system_message.content
        assert prep.meta_conversation_active is True
        assert "Specialist handoff: conversation memory" in content
        assert "PLEASE ADD TGHE EXAMPLE IN THE ELCTURE" in content
        assert "not present in the document" in content.lower()
        assert prep.intent_tool_names == ()


class TestBugConsumption:
    def test_bug_a_requested_brevity_adds_override_that_wins_over_formatting(self):
        """Bug A: 'just answer main one line' must not be silently overridden by admin's
        LOCKED header/section formatting rules."""
        messages = [HumanMessage(content="what is zero discriminat just answer main one line")]
        router_output = RouterOutput(intent="document_qa", requested_brevity=True)
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=False,
            thread_id_str=None,
            custom_prompt="LOCKED: at least one bold section header in every message.",
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.requested_brevity is True
        content = prep.system_message.content
        assert "USER BREVITY OVERRIDE" in content
        assert "do not deflect with a generic closing remark" in content
        # Appended after the admin's custom instructions so it wins via recency.
        assert content.index("USER BREVITY OVERRIDE") > content.index("LOCKED: at least one bold section header")

    def test_bug_a_no_brevity_request_does_not_add_override(self):
        messages = [HumanMessage(content="what is the discriminant")]
        router_output = RouterOutput(intent="document_qa", requested_brevity=False)
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=False,
            thread_id_str=None,
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.requested_brevity is False
        assert "USER BREVITY OVERRIDE" not in prep.system_message.content

    def test_bug_b_meta_conversation_wiring_present_end_to_end(self, monkeypatch):
        """Bug B: meta-questions must get exact-retrieval evidence AND tool-suppression wiring,
        never a PDF search against the meta-question text itself."""

        def _explode(*args, **kwargs):
            raise AssertionError("rag_tool must never be invoked for meta_conversation")

        monkeypatch.setattr(rag_service, "rag_tool", types.SimpleNamespace(invoke=_explode))

        messages = [
            HumanMessage(content="what is the discriminant formula"),
            AIMessage(content="It's b^2 - 4ac, used to determine the nature of roots."),
            HumanMessage(content="what i ask?"),
        ]
        router_output = RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question")
        prep = _chat_build_system_message(
            _make_state(messages),
            has_document=True,
            thread_id_str="test_thread_bugb",
            custom_prompt=None,
            token_pressure_active=False,
            short_mode_active=False,
            router_output=router_output,
        )
        assert prep.meta_conversation_active is True
        assert "what is the discriminant formula" in prep.system_message.content

        # Suppression wiring: _chat_invoke_llm_with_retry must hard-suppress tools when
        # meta_conversation_active is True (same mechanism as own_answer_followup_active).
        src = inspect.getsource(_chat_invoke_llm_with_retry)
        assert "meta_conversation_active = prep.meta_conversation_active" in src
        assert "or meta_conversation_active" in src


# ---------------------------------------------------------------------------
# Shared last-human-message helper
# ---------------------------------------------------------------------------

class TestFindLastHumanMessageIndexAndText:
    def test_finds_last_human_message(self):
        messages = [
            HumanMessage(content="first"),
            AIMessage(content="reply"),
            HumanMessage(content="second"),
        ]
        idx, text = _find_last_human_message_index_and_text(messages)
        assert idx == 2
        assert text == "second"

    def test_no_human_message_returns_negative_one_and_empty(self):
        messages = [AIMessage(content="only ai")]
        idx, text = _find_last_human_message_index_and_text(messages)
        assert idx == -1
        assert text == ""

    def test_empty_messages(self):
        idx, text = _find_last_human_message_index_and_text([])
        assert idx == -1
        assert text == ""


# ---------------------------------------------------------------------------
# 9. Specialist tool catalog — full matrix over every router intent.
#
# Ports the audit's EXPECTED_TOOLS matrix (previously only in a local, untracked
# audit script) into the permanent suite. Before this, document_qa /
# general_knowledge_qa / lesson_qa fell through _select_intent_tool_names to
# `None` ("full catalog"), which includes finalize_lesson_tool — a pure Q&A
# turn could technically trigger the same tool as an explicit "save the
# lesson" request. 7/10 intents passed this matrix; 3 leaked finalize_lesson_tool.
# ---------------------------------------------------------------------------

_ALL_ROUTER_INTENTS = (
    "document_qa", "lesson_generation", "own_answer_followup", "meta_conversation",
    "greeting_casual", "clarification", "general_knowledge_qa", "lesson_modification",
    "lesson_qa", "lesson_save",
)

_EXPECTED_TOOL_CONSTRAINTS = {
    "document_qa": {"must": {"rag_tool"}, "must_not": {"finalize_lesson_tool"}},
    "lesson_generation": {"must": {"teach_topic_tool", "update_lesson_tool"}, "must_not": {"finalize_lesson_tool"}},
    "lesson_modification": {"must": {"update_lesson_tool"}, "must_not": {"finalize_lesson_tool"}},
    "lesson_save": {"must": {"finalize_lesson_tool"}, "must_not": {"rag_tool", "teach_topic_tool"}},
    "meta_conversation": {"must": set(), "must_not": {"rag_tool", "teach_topic_tool", "finalize_lesson_tool"}},
    "own_answer_followup": {"must": set(), "must_not": {"rag_tool", "finalize_lesson_tool"}},
    "greeting_casual": {"must": set(), "must_not": {"rag_tool", "finalize_lesson_tool"}},
    "clarification": {"must": set(), "must_not": {"rag_tool", "finalize_lesson_tool"}},
    "general_knowledge_qa": {"must": set(), "must_not": {"finalize_lesson_tool"}},
    "lesson_qa": {"must": set(), "must_not": {"finalize_lesson_tool"}},
}

_FULL_PRODUCT_CATALOG = {
    "calculator", "rag_tool", "get_page_tool", "list_topics_whole_doc_tool",
    "teach_topic_tool", "count_pdf_words_tool", "count_words_in_text_tool",
    "update_lesson_tool", "finalize_lesson_tool",
}


class TestSpecialistToolCatalogMatrix:
    @pytest.mark.parametrize("intent", _ALL_ROUTER_INTENTS)
    def test_intent_tool_scope_matches_contract(self, intent):
        names = _select_intent_tool_names(intent)
        resolved = set(names) if names is not None else set(_FULL_PRODUCT_CATALOG)
        spec = _EXPECTED_TOOL_CONSTRAINTS[intent]
        missing = spec["must"] - resolved
        leaked = spec["must_not"] & resolved
        assert not missing, f"{intent} is missing required tools: {missing}"
        assert not leaked, f"{intent} leaks forbidden tools: {leaked}"

    def test_all_ten_router_intents_are_covered_by_the_registry(self):
        # Every intent the router can emit must resolve to *some* explicit decision here,
        # not silently fall through — this is what the 7/10 -> 10/10 fix actually closes.
        for intent in _ALL_ROUTER_INTENTS:
            assert intent in _EXPECTED_TOOL_CONSTRAINTS

    def test_mutation_intents_cannot_reach_each_others_tool(self):
        save_tools = set(_select_intent_tool_names("lesson_save") or _FULL_PRODUCT_CATALOG)
        mod_tools = set(_select_intent_tool_names("lesson_modification") or _FULL_PRODUCT_CATALOG)
        assert "update_lesson_tool" not in save_tools
        assert "finalize_lesson_tool" not in mod_tools

    @pytest.mark.parametrize("intent", ("meta_conversation", "own_answer_followup", "greeting_casual", "clarification"))
    def test_no_tool_intents_truly_have_no_tools(self, intent):
        assert _select_intent_tool_names(intent) == ()

    @pytest.mark.parametrize("intent", ("document_qa", "general_knowledge_qa", "lesson_qa"))
    def test_qa_intents_get_generic_rag_but_never_finalize(self, intent):
        names = set(_select_intent_tool_names(intent))
        assert "rag_tool" in names
        assert "finalize_lesson_tool" not in names


# ---------------------------------------------------------------------------
# 10. Regex fallback safety — the fallback must never be able to trigger a
# mutation (lesson_save / lesson_modification), regardless of phrasing. It is
# a safety net for when the LLM router itself fails, not a second router.
# ---------------------------------------------------------------------------

class TestRegexFallbackNeverMutates:
    @pytest.mark.parametrize(
        "text",
        [
            "save the lesson",
            "SAVE THE LESSON",
            "please save and finalize this",
            "modify the lesson to add an example",
            "update the lesson plan",
            "finalize it",
            "can you save this lesson for me now",
            "add the example to the lecture",
            "edit the third paragraph",
            "",
            "asdkjhaskjdh save modify finalize update lesson",
        ],
    )
    def test_fallback_output_is_never_a_mutation_intent(self, text):
        out = _router_fallback_from_regex(text)
        assert out.intent not in ("lesson_save", "lesson_modification"), (
            f"regex fallback must never emit a mutation intent, got {out.intent!r} for {text!r}"
        )

    def test_fallback_can_only_emit_the_five_designed_intents(self):
        # Locks the current, deliberately small fallback intent set as a regression guard:
        # if this ever grows, it must grow with the same never-includes-mutation property.
        allowed = {"meta_conversation", "lesson_generation", "own_answer_followup", "clarification", "document_qa"}
        samples = [
            "what did I ask", "create a lesson on photosynthesis", "why did you say that",
            "x", "what is a quadratic equation", "save the lesson", "modify the lesson",
            "hello", "explain", "",
        ]
        for text in samples:
            out = _router_fallback_from_regex(text)
            assert out.intent in allowed

    def test_fallback_tool_scope_for_its_own_outputs_never_includes_finalize(self):
        # Even if the fallback fires, whatever intent it produces must not resolve to a tool
        # scope containing finalize_lesson_tool (belt-and-suspenders on top of the intent check).
        for text in ["what did I ask", "create a lesson on photosynthesis", "why did you say that", "x"]:
            out = _router_fallback_from_regex(text)
            names = _select_intent_tool_names(out.intent)
            resolved = set(names) if names is not None else set(_FULL_PRODUCT_CATALOG)
            assert "finalize_lesson_tool" not in resolved


# ---------------------------------------------------------------------------
# 11. Meta-conversation determinism — production bug: router correctly chose
# meta_conversation and injected the transcript, but the model (temperature
# 0.5, same as every other turn) sometimes ignored the instruction and
# regenerated the in-progress lesson instead of answering. Fix is (a) a more
# explicit instruction naming the exact failure mode, and (b) forcing
# near-zero temperature only for this intent.
# ---------------------------------------------------------------------------

class _FakeBindableLlm:
    """Records .bind()/.bind_tools() calls without needing a real LangChain model."""

    def __init__(self, label="root", bind_calls=None, bind_tools_calls=None):
        self.label = label
        self.bind_calls = bind_calls if bind_calls is not None else []
        self.bind_tools_calls = bind_tools_calls if bind_tools_calls is not None else []

    def bind(self, **kwargs):
        self.bind_calls.append(kwargs)
        return _FakeBindableLlm(f"{self.label}+bind{kwargs}", self.bind_calls, self.bind_tools_calls)

    def bind_tools(self, tools):
        self.bind_tools_calls.append(tools)
        return _FakeBindableLlm(f"{self.label}+bind_tools", self.bind_calls, self.bind_tools_calls)


class TestMetaConversationDeterminism:
    def test_force_low_temperature_binds_zero_temperature(self):
        llm = _FakeBindableLlm()
        result = _bind_llm_for_intent(llm, (), llm, force_low_temperature=True)
        assert result.bind_calls == [{"temperature": 0}]

    def test_without_force_flag_temperature_is_untouched(self):
        llm = _FakeBindableLlm()
        result = _bind_llm_for_intent(llm, (), llm, force_low_temperature=False)
        assert result.bind_calls == []
        assert result is llm

    def test_force_low_temperature_applies_after_tool_binding_for_scoped_intents(self):
        llm = _FakeBindableLlm()
        fallback = _FakeBindableLlm()
        result = _bind_llm_for_intent(
            llm, ("finalize_lesson_tool",), fallback, force_low_temperature=True
        )
        # tool binding happened (bind_tools was called on the root llm)...
        assert len(llm.bind_tools_calls) == 1
        # ...and temperature=0 was applied on top of that, not instead of it.
        assert result.bind_calls == [{"temperature": 0}]

    def test_force_low_temperature_never_raises_if_bind_is_unsupported(self):
        class _NoBind:
            pass

        # Should not raise even though _NoBind has no .bind()/.bind_tools().
        # The fix plan forbids falling back to the caller's (full-catalog) LLM, so the
        # unbindable model itself is returned and the turn runs tool-free.
        llm = _NoBind()
        result = _bind_llm_for_intent(llm, None, "fallback_llm", force_low_temperature=True)
        assert result is llm

    def test_meta_conversation_observation_names_the_exact_failure_mode(self, monkeypatch):
        monkeypatch.setattr(
            rag_service,
            "_get_thread_metadata_from_db",
            lambda tid: {"last_lesson_text": "## Some Lesson\n\nContent."},
        )
        messages = [
            HumanMessage(content="create a lesson"),
            AIMessage(content="## Some Lesson\n\nContent."),
            HumanMessage(content="WHAT DID I ASK??"),
        ]
        blob = _build_specialist_handoff_observation(
            RouterOutput(intent="meta_conversation", meta_conversation_scope="last_question"),
            thread_id_str="test_thread",
            raw_messages=messages,
        )
        assert "do not repeat" in blob.lower() or "do not carry" in blob.lower()
        assert "regenerate" in blob.lower()
        assert "one or two sentences" in blob.lower()

    def test_chat_turn_system_prep_still_has_meta_conversation_active_field(self):
        # prep.meta_conversation_active is the exact flag the two _bind_llm_for_intent call
        # sites pass through as force_low_temperature - this pins that the field still exists,
        # so a future refactor of _ChatTurnSystemPrep can't silently drop the wiring.
        assert "meta_conversation_active" in _ChatTurnSystemPrep._fields

    def test_bind_llm_for_intent_call_sites_pass_meta_conversation_active(self):
        chat_node_src = inspect.getsource(rag_service.chat_node)
        retry_src = inspect.getsource(rag_service._chat_invoke_llm_with_retry)
        assert "force_low_temperature=prep.meta_conversation_active" in chat_node_src
        assert "force_low_temperature=prep.meta_conversation_active" in retry_src
