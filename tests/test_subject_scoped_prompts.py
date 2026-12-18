"""Subject-scoped admin system prompts for the teacher PDF chat (Mathematics = default prompt;
other subjects get their own teaching prompt plus code-owned tool instructions).

In-memory SQLite with get_db patched everywhere it is read, so nothing reaches a file database.
"""
import os
import tempfile

if "iqbalai_local.db" in os.environ.get("DATABASE_URL", "iqbalai_local.db"):
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "subject_prompts.db").replace("\\", "/")

import inspect as pyinspect
from types import SimpleNamespace

import pytest
from flask import Flask, session
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.database_models import Base, ContentSubject, RAGThread, SystemSettings, User
from app.utils import subject_prompts as sp

rag_service = pytest.importorskip("app.utils.rag_service")
admin_routes = pytest.importorskip("app.routes.admin_routes")

LEGACY_WITH = "LEGACY with-PDF body for {filename} {thread_id}"
LEGACY_NO = "LEGACY no-PDF body"


@pytest.fixture(autouse=True)
def _never_the_dev_db():
    from app.config import Config

    if "iqbalai_local.db" in str(getattr(Config, "SQLALCHEMY_DATABASE_URI", "")):
        pytest.skip("app configured against the dev DB; refusing to run")


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(
        engine,
        tables=[User.__table__, SystemSettings.__table__, ContentSubject.__table__, RAGThread.__table__],
    )
    s = sessionmaker(bind=engine)()
    import app.utils.db as db_mod

    monkeypatch.setattr(db_mod, "get_db", lambda: s)
    monkeypatch.setattr(rag_service, "get_db", lambda: s)
    monkeypatch.setattr(admin_routes, "get_db", lambda: s)
    yield s
    s.close()


def _setting(db, key, value):
    db.add(SystemSettings(key=key, value=value))
    db.commit()


def _value(db, key):
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    return row.value if row else None


def _legacy(db):
    _setting(db, sp.RAG_WITH_PDF_KEY, LEGACY_WITH)
    _setting(db, sp.RAG_NO_PDF_KEY, LEGACY_NO)


# --- Vocabulary -------------------------------------------------------------------------

def test_subjects_match_lesson_subject_select():
    assert [v for v, _ in sp.SUBJECTS] == [
        "General", "Math", "Science", "English", "History", "Biology", "Chemistry", "Physics",
    ]
    assert sp.normalize_subject("Mathematics") == "Math"
    assert sp.normalize_subject(" maths ") == "Math"
    assert sp.normalize_subject("physics") == "Physics"
    assert sp.normalize_subject("Astrology") is None
    assert sp.normalize_subject("") is None


# --- Migration and fallback ---------------------------------------------------------------

def test_global_prompts_migrate_to_mathematics_and_stay_as_rollback_mirror(db):
    _legacy(db)
    assert sp.migrate_global_prompts_to_math(db) == 2
    assert _value(db, "rag_chat_system_body_with_pdf__Math") == LEGACY_WITH
    assert _value(db, "rag_chat_system_body_no_pdf__Math") == LEGACY_NO
    assert _value(db, sp.RAG_WITH_PDF_KEY) == LEGACY_WITH  # legacy kept for rollback
    assert sp.migrate_global_prompts_to_math(db) == 0  # idempotent


def test_migration_never_overwrites_an_existing_mathematics_prompt(db):
    _legacy(db)
    _setting(db, "rag_chat_system_body_with_pdf__Math", "NEWER MATH")
    sp.migrate_global_prompts_to_math(db)
    assert _value(db, "rag_chat_system_body_with_pdf__Math") == "NEWER MATH"


def test_fallback_order_subject_then_math_then_legacy_then_none(db):
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, "Physics") == (None, None)
    _legacy(db)
    # Not migrated yet: legacy global still serves every subject (today's behaviour).
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, "Physics") == (LEGACY_WITH, "legacy_global")
    sp.migrate_global_prompts_to_math(db)
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, "Physics") == (LEGACY_WITH, "math_fallback")
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, None) == (LEGACY_WITH, "subject")
    _setting(db, "rag_chat_system_body_with_pdf__Physics", "PHYSICS BODY")
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, "physics") == ("PHYSICS BODY", "subject")
    assert sp.resolve_subject_setting(db, sp.RAG_WITH_PDF_KEY, "Chemistry")[1] == "math_fallback"


def test_runtime_template_lookup_uses_subject_then_code_default(db):
    assert rag_service._get_stored_rag_system_template(rag_service.RAG_SYSTEM_SETTING_KEY_WITH_PDF) is None
    _legacy(db)
    sp.migrate_global_prompts_to_math(db)
    _setting(db, "rag_chat_system_body_with_pdf__Physics", "PHYSICS BODY")
    get = rag_service._get_stored_rag_system_template
    assert get(rag_service.RAG_SYSTEM_SETTING_KEY_WITH_PDF) == LEGACY_WITH
    assert get(rag_service.RAG_SYSTEM_SETTING_KEY_WITH_PDF, "Math") == LEGACY_WITH
    assert get(rag_service.RAG_SYSTEM_SETTING_KEY_WITH_PDF, "Physics") == "PHYSICS BODY"
    assert get(rag_service.RAG_SYSTEM_SETTING_KEY_NO_PDF, "Physics") == LEGACY_NO


# --- Subject of a chat thread ------------------------------------------------------------

def test_content_subject_store_and_switch(db):
    assert sp.thread_subject("t1") is None
    assert sp.set_content_subject(sp.KIND_RAG_THREAD, "t1", "Mathematics") == "Math"
    assert sp.thread_subject("t1") == "Math"
    assert sp.set_content_subject(sp.KIND_RAG_THREAD, "t1", "Physics") == "Physics"  # teacher switches
    assert sp.thread_subject("t1") == "Physics"
    assert sp.set_content_subject(sp.KIND_RAG_THREAD, "t1", "Nonsense") is None
    assert sp.thread_subject("t1") == "Physics"
    assert sp.set_content_subject(sp.KIND_RAG_THREAD, "t2", "Chemistry") == "Chemistry"
    assert sp.get_content_subject(sp.KIND_RAG_THREAD, "t2") == "Chemistry"
    assert db.query(ContentSubject).count() == 2


def test_missing_subject_table_falls_back_without_breaking_the_session(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, SystemSettings.__table__])  # no content_subjects
    s = sessionmaker(bind=engine)()
    import app.utils.db as db_mod

    monkeypatch.setattr(db_mod, "get_db", lambda: s)
    assert sp.thread_subject("t1") is None
    assert sp.set_content_subject(sp.KIND_RAG_THREAD, "t1", "Physics") is None
    s.add(SystemSettings(key="still_works", value="1"))
    s.commit()  # the session is still usable after the failed lookups
    assert s.query(SystemSettings).count() == 1


# --- Chat system message (assembly order and grounding unchanged) ---------------------------

def _router():
    return SimpleNamespace(intent="document_qa", requested_brevity=False)


def _system_text(thread_id, has_document, custom_prompt=None):
    from langchain_core.messages import HumanMessage

    prep = rag_service._chat_build_system_message(
        {"messages": [HumanMessage(content="What is velocity?")]},
        has_document=has_document,
        thread_id_str=thread_id,
        custom_prompt=custom_prompt,
        token_pressure_active=False,
        short_mode_active=False,
        router_output=_router(),
        skip_mandatory_prefetch=True,
    )
    return prep.system_message.content


@pytest.fixture
def chat_env(db, monkeypatch):
    monkeypatch.setattr(rag_service, "_LOAD_TEST_MODE", False)
    monkeypatch.setattr(rag_service, "_get_thread_metadata_from_db",
                        lambda tid: {"filename": "book.pdf", "num_pages": 3})
    _legacy(db)
    sp.migrate_global_prompts_to_math(db)
    _setting(db, "rag_chat_system_body_with_pdf__Physics", "PHYSICS with {filename} in {thread_id}")
    return db


def _try_system_text(*a, **k):
    try:
        return _system_text(*a, **k)
    except Exception as e:  # noqa: BLE001 - prefetch/retrieval needs services absent in unit tests
        pytest.skip(f"_chat_build_system_message needs runtime services here: {e}")


def test_math_chat_keeps_migrated_prompt_and_grounding_order(chat_env):
    text = _try_system_text("user_1_conv_1", True, custom_prompt="Teacher pref")
    assert text.startswith("LEGACY with-PDF body for book.pdf user_1_conv_1")
    i_fmt = text.index(rag_service.RAG_REPLY_FORMATTING_INSTRUCTIONS)
    i_teacher = text.index("Teacher additional instructions:\nTeacher pref")
    i_ground = text.index(rag_service.RAG_DOCUMENT_GROUNDING_INSTRUCTIONS)
    assert 0 < i_fmt < i_teacher < i_ground


def test_math_chat_never_gets_the_extra_tool_block(chat_env):
    text = _try_system_text("user_1_conv_1", True)
    assert text.startswith("LEGACY with-PDF body for book.pdf user_1_conv_1")
    assert "<tool_usage>" not in text
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_1", "Math")
    assert "<tool_usage>" not in _try_system_text("user_1_conv_1", True)
    assert "<user_context>" not in _try_system_text("user_1_conv_1", True)


def test_math_with_nothing_saved_is_the_builtin_default_unchanged(db, monkeypatch):
    monkeypatch.setattr(rag_service, "_LOAD_TEST_MODE", False)
    monkeypatch.setattr(rag_service, "_get_thread_metadata_from_db",
                        lambda tid: {"filename": "book.pdf", "num_pages": 3})
    text = _try_system_text("user_1_conv_0", True)
    head = rag_service.DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF.split("{page_info}")[0].replace("{filename}", "book.pdf")
    assert text.startswith(head)
    assert "<tool_usage>" not in text


def test_physics_prompt_gets_tool_instructions_appended(chat_env):
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_2", "Physics")
    text = _try_system_text("user_1_conv_2", True, custom_prompt="Teacher pref")
    assert text.startswith("PHYSICS with book.pdf in user_1_conv_2")
    tools = text.index("<tool_usage>")
    assert "thread_id='user_1_conv_2'" in text[tools:]
    assert "update_lesson_tool" in text[tools:] and "finalize_lesson_tool" in text[tools:]
    assert "{thread_id}" not in text and "{filename}" not in text
    # Order: subject prompt -> tool block -> formatting -> teacher -> grounding.
    i_fmt = text.index(rag_service.RAG_REPLY_FORMATTING_INSTRUCTIONS)
    i_teacher = text.index("Teacher additional instructions:\nTeacher pref")
    i_ground = text.index(rag_service.RAG_DOCUMENT_GROUNDING_INSTRUCTIONS)
    assert 0 < tools < i_fmt < i_teacher < i_ground


def test_physics_prompt_tells_the_model_the_user_is_a_teacher(chat_env):
    # A client prompt that says "never give the final answer" must not stop the teacher
    # from getting full worked solutions; the code-owned block says who the user is.
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_2", "Physics")
    text = _try_system_text("user_1_conv_2", True)
    ctx = text.index("<user_context>")
    assert text.index("<tool_usage>") < ctx < text.index(rag_service.RAG_REPLY_FORMATTING_INSTRUCTIONS)
    assert "TEACHER" in text[ctx:] and "final answer" in text[ctx:]


def test_subject_without_own_prompt_uses_math_unchanged(chat_env):
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_3", "Chemistry")
    text = _try_system_text("user_1_conv_3", True)
    assert text.startswith("LEGACY with-PDF body") and "<tool_usage>" not in text
    assert "<user_context>" not in text


def test_no_pdf_chat_is_always_the_mathematics_prompt(chat_env):
    _setting(chat_env, "rag_chat_system_body_no_pdf__Physics", "STALE PHYSICS NO-PDF")
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_4", "Physics")
    assert _try_system_text("user_1_conv_4", False).startswith(LEGACY_NO)
    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_4", "Math")
    assert _try_system_text("user_1_conv_4", True).startswith("LEGACY with-PDF")


# --- Admin endpoints -----------------------------------------------------------------------

@pytest.fixture
def admin(db):
    app = Flask(__name__)
    app.secret_key = "test"
    db.add(User(id=1, username="adm", useremail="a@x.com", password="h", role="admin",
                class_standard="", medium="English", groq_api_key=""))
    db.commit()

    def call(fn, method="GET", query=None, json=None):
        view = pyinspect.unwrap(fn)
        with app.test_request_context("/admin/prompt/rag", method=method, query_string=query or {}, json=json):
            session["user_id"] = 1
            resp = view()
            if isinstance(resp, tuple):
                return resp[0].get_json(), resp[1]
            return resp.get_json(), resp.status_code

    return call


def test_admin_get_shows_existing_prompts_under_mathematics(db, admin):
    _legacy(db)
    data, status = admin(admin_routes.get_rag_system_prompt)
    assert status == 200 and data["subject"] == "Math" and data["is_default_subject"] is True
    assert data["prompt_with_pdf"] == LEGACY_WITH and data["sources"]["prompt_with_pdf"] == "subject"
    assert data["prompt_no_pdf"] == LEGACY_NO
    assert "prompt_aigp_tutor" not in data
    assert _value(db, "rag_chat_system_body_with_pdf__Math") == LEGACY_WITH  # migrated on read

    # Another subject shows only its own prompt: empty means "uses Mathematics".
    data, _ = admin(admin_routes.get_rag_system_prompt, query={"subject": "Physics"})
    assert data["subject"] == "Physics" and data["is_default_subject"] is False
    assert data["prompt_with_pdf"] == "" and data["sources"]["prompt_with_pdf"] == "math_fallback"
    assert "prompt_no_pdf" not in data
    assert data["subject_statuses"]["Math"] == "default" and data["subject_statuses"]["Physics"] == "math"


def test_admin_get_with_nothing_saved(db, admin):
    data, _ = admin(admin_routes.get_rag_system_prompt)
    assert data["prompt_with_pdf"] == rag_service.DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF
    assert data["using_defaults_with_pdf"] is True
    data, _ = admin(admin_routes.get_rag_system_prompt, query={"subject": "Chemistry"})
    assert data["prompt_with_pdf"] == ""
    # The tool block's tokens come out of a subject's budget.
    assert data["max_prompt_tokens"] < data["limits"]["max_system_body_tokens_estimated"]


def test_admin_unknown_subject_is_rejected(db, admin):
    data, status = admin(admin_routes.get_rag_system_prompt, query={"subject": "Astrology"})
    assert status == 400 and data["code"] == "UNKNOWN_SUBJECT"


def test_admin_save_and_load_per_subject(db, admin):
    _legacy(db)
    data, status = admin(admin_routes.set_rag_system_prompt, "POST", json={
        "subject": "Physics", "prompt_with_pdf": "PHY PDF", "prompt_no_pdf": "IGNORED",
    })
    assert status == 200 and data["subject"] == "Physics"
    assert _value(db, "rag_chat_system_body_with_pdf__Physics") == "PHY PDF"
    assert _value(db, "rag_chat_system_body_no_pdf__Physics") is None  # only Mathematics has this field
    assert _value(db, sp.RAG_WITH_PDF_KEY) == LEGACY_WITH  # other subjects never touch the mirror

    physics, _ = admin(admin_routes.get_rag_system_prompt, query={"subject": "Physics"})
    math, _ = admin(admin_routes.get_rag_system_prompt, query={"subject": "Math"})
    assert physics["prompt_with_pdf"] == "PHY PDF" and physics["sources"]["prompt_with_pdf"] == "subject"
    assert physics["subject_statuses"]["Physics"] == "own"
    assert math["prompt_with_pdf"] == LEGACY_WITH


def test_admin_math_save_keeps_legacy_mirror(db, admin):
    _legacy(db)
    # An older client sends no subject: Mathematics.
    _, status = admin(admin_routes.set_rag_system_prompt, "POST",
                      json={"prompt_with_pdf": "MATH v2", "prompt_no_pdf": LEGACY_NO})
    assert status == 200
    assert _value(db, "rag_chat_system_body_with_pdf__Math") == "MATH v2"
    assert _value(db, sp.RAG_WITH_PDF_KEY) == "MATH v2"


def test_admin_reset_one_subject(db, admin):
    _legacy(db)
    admin(admin_routes.set_rag_system_prompt, "POST", json={"subject": "Physics", "prompt_with_pdf": "PHY"})
    _setting(db, "rag_chat_system_body_no_pdf__Physics", "STALE")
    _, status = admin(admin_routes.delete_rag_system_prompt, "DELETE", query={"subject": "Physics"})
    assert status == 200
    assert _value(db, "rag_chat_system_body_with_pdf__Physics") is None
    assert _value(db, "rag_chat_system_body_no_pdf__Physics") is None
    assert _value(db, "rag_chat_system_body_with_pdf__Math") == LEGACY_WITH  # Math untouched
    admin(admin_routes.delete_rag_system_prompt, "DELETE", query={"subject": "Math"})
    assert _value(db, "rag_chat_system_body_with_pdf__Math") is None
    assert _value(db, sp.RAG_WITH_PDF_KEY) is None  # reset Math = built-in defaults, like before
    data, _ = admin(admin_routes.get_rag_system_prompt)
    assert data["prompt_with_pdf"] == rag_service.DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF


def test_admin_oversized_prompt_is_rejected_not_truncated(db, admin, monkeypatch):
    monkeypatch.setenv("GROQ_MODEL_CONTEXT_WINDOW_TOKENS", "1000")  # max body floors at 4096 tokens
    data, _ = admin(admin_routes.get_rag_system_prompt, query={"subject": "Physics"})
    max_tok = data["max_prompt_tokens"]
    huge = "x" * ((max_tok + 10) * 4)
    data, status = admin(admin_routes.set_rag_system_prompt, "POST",
                         json={"subject": "Physics", "prompt_with_pdf": huge})
    assert status == 400
    assert data["code"] == "RAG_PROMPT_TOO_LONG" and data["field"] == "prompt_with_pdf"
    assert "reduce the prompt size" in data["error"]
    assert db.query(SystemSettings).count() == 0  # nothing saved, nothing truncated


# --- Lesson save ----------------------------------------------------------------------------

def test_lesson_save_gets_the_chat_subject(db):
    from app.routes import rag_routes

    sp.set_content_subject(sp.KIND_RAG_THREAD, "user_1_conv_s1", "Physics")
    assert rag_routes._thread_subject_for_save("user_1_conv_s1") == "Physics"
    assert rag_routes._thread_subject_for_save("user_1_conv_none") is None


# --- Quiz subject (label only) -------------------------------------------------------------

def test_quiz_subject_is_stored_and_listed_in_one_lookup(db):
    assert sp.set_content_subject(sp.KIND_ASSESSMENT, 7, "physics") == "Physics"
    sp.set_content_subject(sp.KIND_ASSESSMENT, 8, "Mathematics")
    sp.set_content_subject(sp.KIND_RAG_THREAD, "7", "Chemistry")  # other kind, same ref: separate
    assert sp.content_subjects(sp.KIND_ASSESSMENT, [7, 8, 9]) == {"7": "Physics", "8": "Math"}
    assert sp.content_subjects(sp.KIND_ASSESSMENT, []) == {}


def test_quiz_generation_takes_no_subject():
    """The quiz Subject select is a label: generation gets no subject, so questions are unchanged."""
    quiz_tasks = pytest.importorskip("app.tasks.quiz_pdf_tasks")
    assert "subject" not in pyinspect.signature(quiz_tasks.enqueue_or_run_pdf_quiz).parameters
