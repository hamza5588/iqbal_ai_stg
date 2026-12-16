"""Multi-step messages through POST /api/rag/chat: each step runs as its own graph turn.

Bare Flask app; database, lock and chat graph are fakes (no LLM, no real DB)."""
import os
import tempfile

if "iqbalai_local.db" in os.environ.get("DATABASE_URL", "iqbalai_local.db"):
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "multi_step.db").replace("\\", "/")

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402
from flask import Flask  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402

from app.routes import rag_routes  # noqa: E402
from app.utils import rag_service  # noqa: E402
from app.utils.chat_turn import current_turn_request  # noqa: E402

THREAD = "user_7_conv_42"
FULL = "summarize page 5 and make a lesson from it"
STEPS = ["summarize page 5", "make a lesson from the previous answer (the summary of page 5)"]


@pytest.fixture(autouse=True)
def _never_the_dev_db():
    from app.config import Config

    if "iqbalai_local.db" in str(getattr(Config, "SQLALCHEMY_DATABASE_URI", "")):
        pytest.skip("app configured against the dev DB; refusing to run")


class _FakeGraph:
    """Plays chat_node: the first message is split into STEPS; each turn answers its own text."""

    def __init__(self, fail_on=None):
        self.inputs = []
        self.fail_on = fail_on

    def invoke(self, graph_input, config=None):
        message = graph_input["messages"][0]
        self.inputs.append(message)
        if self.fail_on and message.content == self.fail_on:
            raise RuntimeError("step failed")
        request = current_turn_request(THREAD)
        assert request is not None and request.turn_id == "id:" + message.id
        if message.content == FULL and not rag_service.is_chat_step_message(message):
            request.step_text = STEPS[0]
            request.pending_steps = list(STEPS[1:])
            return {"messages": [message, AIMessage(content="Summary: page 5 is about roots.")]}
        return {"messages": [message, AIMessage(content=f"Answer to: {message.content}")]}


class _FakeConversations:
    saved = []

    def __init__(self, user_id):
        pass

    def get_conversation_by_id(self, conversation_id):
        return {"id": conversation_id}

    def create_conversation(self, title):
        return 42

    def save_message(self, conversation_id, message, role):
        _FakeConversations.saved.append((role, message))


@pytest.fixture
def client(monkeypatch):
    import app.models.models as models
    from app.utils import auth

    _FakeConversations.saved = []
    graph = _FakeGraph()
    thread_row = SimpleNamespace(has_document=True, filename="Math IX.pdf")
    fake_db = SimpleNamespace(
        query=lambda model: SimpleNamespace(
            filter_by=lambda **kwargs: SimpleNamespace(first=lambda: thread_row, count=lambda: 1)
        ),
        commit=lambda: None, rollback=lambda: None, close=lambda: None,
    )
    monkeypatch.setattr(auth, "sync_session_user", lambda: True)
    monkeypatch.setattr(models, "ConversationModel", _FakeConversations)
    monkeypatch.setattr(rag_routes, "get_db", lambda: fake_db)
    monkeypatch.setattr(rag_routes, "thread_has_document", lambda thread_id: True)
    monkeypatch.setattr(rag_routes, "_check_and_record_user_chat_rate", lambda user_id: (True, 0))
    monkeypatch.setattr(rag_routes, "acquire_chat_lock", lambda thread_id, wait: object())
    monkeypatch.setattr(rag_routes, "release_chat_lock", lambda handle: None)
    monkeypatch.setattr(rag_routes, "chatbot", graph)
    monkeypatch.setattr(rag_routes, "get_chat_final_kind", lambda state, turn_id, thread_id: None)
    monkeypatch.setattr(rag_routes, "chat_summary_break", lambda thread_id, conversation_id: False)

    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(rag_routes.bp, url_prefix="/api/rag")
    test_client = app.test_client()
    with test_client.session_transaction() as sess:
        sess["user_id"] = 7
        sess["role"] = "teacher"
    test_client.graph = graph
    return test_client


def _post(client, **body):
    response = client.post("/api/rag/chat", json={"thread_id": THREAD, "conversation_id": 42, **body})
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def test_a_step_aware_client_gets_step_one_and_the_next_steps(client):
    data = _post(client, message=FULL, supports_steps=True)
    assert data["message"] == "Summary: page 5 is about roots."
    assert data["next_steps"] == STEPS[1:]
    assert data["step"] == {"n": 1, "total": 2}
    assert [s["message"] for s in data["steps"]] == ["Summary: page 5 is about roots."]
    assert len(client.graph.inputs) == 1
    assert _FakeConversations.saved == [("user", FULL), ("bot", "Summary: page 5 is about roots.")]

    # The page then sends step 2 as its own request.
    data = _post(client, message=STEPS[1], chat_step={"n": 2, "total": 2}, supports_steps=True)
    step_message = client.graph.inputs[-1]
    assert rag_service.is_chat_step_message(step_message) and step_message.content == STEPS[1]
    assert data["message"] == f"Answer to: {STEPS[1]}" and "next_steps" not in data
    assert data["step"] == {"n": 2, "total": 2}
    # Only the reply is saved: the step text is not something the teacher typed.
    assert _FakeConversations.saved[-1] == ("bot", f"Answer to: {STEPS[1]}")
    assert ("user", STEPS[1]) not in _FakeConversations.saved


def test_other_clients_get_every_step_in_one_response(client):
    data = _post(client, message=FULL)
    inputs = client.graph.inputs
    assert [m.content for m in inputs] == [FULL, STEPS[1]]
    assert inputs[0].id != inputs[1].id and rag_service.is_chat_step_message(inputs[1])
    assert [s["message"] for s in data["steps"]] == [
        "Summary: page 5 is about roots.", f"Answer to: {STEPS[1]}",
    ]
    assert "Summary: page 5" in data["message"] and f"Answer to: {STEPS[1]}" in data["message"]
    assert "next_steps" not in data
    assert _FakeConversations.saved == [
        ("user", FULL), ("bot", "Summary: page 5 is about roots."), ("bot", f"Answer to: {STEPS[1]}"),
    ]


def test_out_of_time_steps_are_offered_not_dropped(client, monkeypatch):
    monkeypatch.setenv("RAG_CHAT_INLINE_STEPS_BUDGET_SECONDS", "0")
    data = _post(client, message=FULL)
    assert len(client.graph.inputs) == 1
    assert "Next step(s) - send to continue:" in data["message"] and STEPS[1] in data["message"]


def test_a_failed_later_step_keeps_the_first_answer(client):
    client.graph.fail_on = STEPS[1]
    data = _post(client, message=FULL)
    assert data["steps"][0]["message"] == "Summary: page 5 is about roots."
    assert STEPS[1] in data["message"]          # offered again instead of lost


def test_a_single_task_message_is_unchanged(client):
    data = _post(client, message="what is on page 5?", supports_steps=True)
    assert data["message"] == "Answer to: what is on page 5?"
    assert "steps" not in data and "next_steps" not in data and "step" not in data


def test_a_bad_step_marker_is_ignored(client):
    _post(client, message="hello", chat_step={"n": "x"})
    assert not rag_service.is_chat_step_message(client.graph.inputs[-1])
    _post(client, message="hello", chat_step={"n": 1, "total": 2})
    assert not rag_service.is_chat_step_message(client.graph.inputs[-1])


def test_summary_shortcut_leaves_compound_messages_to_the_graph():
    more = rag_routes._asks_more_than_a_summary
    assert more("summarize our conversation and make a lesson from it")
    assert more("hamari baat cheet ka summary do aur us ka quiz banao")
    assert more("summarize the chat, then create 5 MCQs")
    assert not more("summarize our conversation")
    assert not more("what did we discuss")
