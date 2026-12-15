"""Study PDFs per grade replaced the diagnostic test: the admin uploads them, Learning Chat and
AI Guided Practice teach from them, and no diagnostic can be opened or created any more."""
import io
import time
from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.database_models import Base as UserBase, User
from app.models.lms_models import Assessment, AssessmentAttempt, Base, ClassEnrollment, DiagnosticTargetPdf, SchoolClass
from app.services.lms.exceptions import LMSValidationError

PDF = b"%PDF-1.4 study"


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UserBase.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()

    import app.utils.db as db_mod
    from app.services.lms import ai_guided_practice_service as aigp, study_pdf_service

    class Factory:
        def __call__(self):
            return s

        def remove(self):
            pass

    factory = Factory()
    monkeypatch.setattr(db_mod, "get_session_factory", lambda: factory)
    ingested = []

    def ingest(user_id, file_bytes, filename, progress=None):
        ingested.append(filename)
        return f"thread-{len(ingested)}"

    monkeypatch.setattr(study_pdf_service, "_ingest", ingest)
    monkeypatch.setattr(study_pdf_service, "_check_file", lambda *a: None)
    monkeypatch.setattr(study_pdf_service, "_import_bank", lambda *a: None)
    monkeypatch.setattr(aigp, "on_target_pdf_attached", lambda *a, **k: None)
    version = SimpleNamespace(id=1, status="ready", error_message=None)
    monkeypatch.setattr(aigp, "register_version", lambda *a, **k: version)
    monkeypatch.setattr(aigp, "process_version", lambda _id: version)

    app = Flask(__name__)
    app.secret_key = "test"
    from app.routes.lms_routes import bp

    app.register_blueprint(bp, url_prefix="/api/lms")
    with app.app_context():
        yield s, study_pdf_service, app
    s.close()


def _user(s, name, grade="", role="student"):
    user = User(username=name, useremail=name + "@x.test", password="x", role=role,
                class_standard=grade, medium="English", groq_api_key="")
    s.add(user)
    s.commit()
    return user.id


def _client(app, user_id, role):
    client = app.test_client()
    with client.session_transaction() as session:
        session.update(user_id=user_id, role=role, username=role)
    return client


def test_each_grade_has_its_own_study_pdfs(env):
    s, svc, _app = env
    svc.add_study_pdf("6", 1, PDF, "six.pdf")
    svc.add_study_pdf("7", 1, PDF, "seven.pdf")
    svc.add_study_pdf("7th", 1, PDF, "seven-b.pdf")
    assert [(g["grade_level"], len(g["pdfs"])) for g in svc.list_study_sets()] == [("6", 1), ("7", 2)]

    by_profile, by_class, unknown = _user(s, "a", "7"), _user(s, "b"), _user(s, "c")
    room = SchoolClass(teacher_id=99, name="Six", join_code="SIX", grade_level="6", is_active=True)
    s.add(room)
    s.flush()
    s.add(ClassEnrollment(class_id=room.id, student_id=by_class, status="active"))
    s.commit()
    assert svc.study_set_for_student(by_profile).grade_level == "7"
    assert svc.study_set_for_student(by_class).grade_level == "6"
    # two grades and no way to tell which is theirs: neither is pushed on them
    assert svc.study_set_for_student(unknown) is None


def test_learning_chat_reads_the_pdfs_of_the_students_grade(env):
    s, svc, _app = env
    from app.services.lms import deficiency_chat_service

    svc.add_study_pdf("6", 1, PDF, "six.pdf")
    svc.add_study_pdf("7", 1, PDF, "seven.pdf")
    assert deficiency_chat_service._resolve_all_target_threads(_user(s, "lc", "6"))[0] == ["thread-1"]


def test_same_file_twice_is_refused(env):
    _s, svc, _app = env
    svc.add_study_pdf("6", 1, PDF, "six.pdf")
    with pytest.raises(LMSValidationError, match="already added"):
        svc.add_study_pdf("6", 1, PDF, "SIX.pdf")


def test_replace_and_remove(env):
    s, svc, _app = env
    first = svc.add_study_pdf("6", 1, PDF, "old.pdf")
    svc.replace_study_pdf(first["pdf_id"], 1, PDF, "new.pdf")
    pdfs = svc.list_study_sets()[0]["pdfs"]
    assert [p["original_filename"] for p in pdfs] == ["new.pdf"]
    svc.remove_study_pdf(pdfs[0]["id"])
    assert svc.list_study_sets() == [] and s.query(DiagnosticTargetPdf).count() == 0


def test_failed_replacement_keeps_the_current_pdf(env, monkeypatch):
    _s, svc, _app = env
    from app.services.lms import ai_guided_practice_service as aigp

    first = svc.add_study_pdf("6", 1, PDF, "old.pdf")
    monkeypatch.setattr(aigp, "process_version", lambda _id: SimpleNamespace(status="failed", error_message="no text"))
    with pytest.raises(LMSValidationError, match="still active"):
        svc.replace_study_pdf(first["pdf_id"], 1, PDF, "new.pdf")
    assert [p["original_filename"] for p in svc.list_study_sets()[0]["pdfs"]] == ["old.pdf"]


def test_admin_uploads_through_the_page(env):
    s, _svc, app = env
    admin = _client(app, _user(s, "boss", role="admin"), "admin")
    missing = admin.post("/api/lms/admin/study-pdfs", data={"files": (io.BytesIO(PDF), "a.pdf")})
    assert missing.status_code == 400
    sent = admin.post("/api/lms/admin/study-pdfs", data={"grade_level": "9", "files": [
        (io.BytesIO(PDF), "a.pdf"), (io.BytesIO(PDF), "b.pdf"), (io.BytesIO(PDF), "a.pdf")]})
    assert sent.status_code == 202
    job = sent.get_json()["data"]["job_id"]
    for _ in range(100):
        state = admin.get(f"/api/lms/admin/study-pdfs/progress/{job}").get_json()["data"]
        if state["done"]:
            break
        time.sleep(0.05)
    assert state["done"] and state["result"]["added"] == ["a.pdf", "b.pdf"]
    assert len(state["result"]["errors"]) == 1  # the repeated file is reported, the others still go in
    listed = admin.get("/api/lms/admin/study-pdfs").get_json()["data"]
    assert [p["original_filename"] for p in listed[0]["pdfs"]] == ["a.pdf", "b.pdf"]


@pytest.mark.parametrize("role", ["teacher", "student"])
def test_only_admins_manage_study_pdfs(env, role):
    s, svc, app = env
    pdf_id = svc.add_study_pdf("6", 1, PDF, "six.pdf")["pdf_id"]
    client = _client(app, _user(s, "someone", role=role), role)
    assert client.get("/api/lms/admin/study-pdfs").status_code == 403
    assert client.post("/api/lms/admin/study-pdfs").status_code == 403
    assert client.delete(f"/api/lms/admin/study-pdfs/{pdf_id}").status_code == 403
    assert client.post(f"/api/lms/admin/study-pdfs/{pdf_id}/replace").status_code == 403
    assert len(svc.list_study_sets()) == 1


def test_a_diagnostic_can_not_be_started_opened_or_created(env):
    s, svc, app = env
    study_set = svc.add_study_pdf("6", 1, PDF, "six.pdf")["assessment_id"]
    student = _client(app, _user(s, "st", "6"), "student")
    assert student.post(f"/api/lms/quizzes/{study_set}/start", json={}).status_code == 400
    assert student.get(f"/api/lms/quizzes/{study_set}").status_code == 403
    assert s.query(AssessmentAttempt).count() == 0

    made = _client(app, _user(s, "teach", role="teacher"), "teacher").post(
        "/api/lms/quizzes", json={"title": "X", "assessment_type": "diagnostic", "time_limit_minutes": 10})
    assert made.status_code == 400
    assert s.query(Assessment).count() == 1


def test_old_diagnostic_routes_are_gone(env):
    _s, _svc, app = env
    rules = " ".join(r.rule for r in app.url_map.iter_rules())
    assert "diagnostic" not in rules and "retake" not in rules
