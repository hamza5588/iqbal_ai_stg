"""Admin Analytics read straight from the database (no Excel download + upload)."""
from datetime import date, datetime

import pytest
from flask import Flask

from app.models.database_models import SystemSettings, TutorDailyUsage
from app.models.lms_models import Assessment, AssessmentAttempt
from app.routes import student_reporting_routes
from app.services.live_analytics_service import _QuestionNumbers, class_label, live_analytics
from app.services.student_reporting_service import build_report, classify_assessment
from tests.test_student_reporting import db, seed_attempt, user  # noqa: F401  (db is a fixture)


def add_test(db, student_id, when, kind="quiz", **kwargs):
    assessment, attempt, _ = seed_attempt(db, student_id, submitted=when, **kwargs)
    assessment.assessment_type = kind
    attempt.started_at = when
    db.flush()
    return assessment


def types(payload):
    return {item["title"]: item["test_type"] for item in payload["files"]}


@pytest.fixture()
def school(db):
    db.add_all([user(1, "admin@x.test", "admin"), user(2, "a@x.test"), user(3, "b@x.test")])
    db.flush()
    return db


def test_unmarked_tests_need_no_setup(school):
    add_test(school, 2, datetime(2026, 11, 1, 7), title="First quiz")
    add_test(school, 2, datetime(2026, 11, 5, 7), title="Quiz")
    add_test(school, 2, datetime(2026, 11, 9, 7), "diagnostic", title="Old diagnostic")  # no special place any more
    payload = live_analytics(school)
    assert types(payload) == {"First quiz": "Baseline", "Quiz": "FollowUp", "Old diagnostic": "FollowUp"}
    assert payload["automatic_attempts"] == 3 and payload["first_test_day"] == "2026-11-01"
    # The type does not change with the chosen dates.
    assert types(live_analytics(school, "2026-11-09", "2026-11-09")) == {"Old diagnostic": "FollowUp"}
    # The Excel report needs no setup either and agrees with the page.
    report = build_report(school, {"start": "2026-11-01", "end": "2026-11-09"})
    assert types(report) == {"First quiz": "Baseline", "Quiz": "FollowUp", "Old diagnostic": "FollowUp"}


def test_first_quiz_is_the_baseline_without_diagnostics(school):
    add_test(school, 2, datetime(2026, 11, 1, 7), title="First quiz")
    add_test(school, 2, datetime(2026, 11, 5, 7), title="Second quiz")
    assert types(live_analytics(school)) == {"First quiz": "Baseline", "Second quiz": "FollowUp"}
    assert types(live_analytics(school, "2026-11-05", "2026-11-05")) == {"Second quiz": "FollowUp"}


def test_admin_marking_wins_over_the_automatic_type(school):
    add_test(school, 2, datetime(2026, 11, 1, 7), "diagnostic", title="Diagnostic")
    quiz = add_test(school, 2, datetime(2026, 11, 5, 7), title="Marked quiz")
    classify_assessment(school, quiz.id, "default", "Baseline", None, 1)
    school.flush()
    assert types(live_analytics(school)) == {"Diagnostic": "FollowUp", "Marked quiz": "Baseline"}


def test_dates_are_the_day_the_test_was_taken_in_pakistan(school):
    # 20:00 UTC on the 4th is 01:00 on the 5th in Pakistan; the quiz was made a month earlier.
    add_test(school, 2, datetime(2026, 11, 4, 20), title="Late quiz", assessment_created=datetime(2026, 10, 1))
    assert live_analytics(school, "2026-11-04", "2026-11-04")["files"] == []
    payload = live_analytics(school, "2026-11-05", "2026-11-05")
    head, questions = payload["files"][0]["attempts"][0]
    row = dict(zip(payload["columns"], head))
    assert row["Test Date"] == "2026-11-05" and row["School"] == "Class 9" and row["Percentage"] == 1.0
    assert [payload["texts"][i] if i is not None else None for i in questions[0]][0] == "Q1"


def test_open_or_odd_windows_are_safe(school):
    assert live_analytics(school)["files"] == []
    add_test(school, 2, datetime(2026, 11, 1, 7), title="Quiz")
    assert len(live_analytics(school, "0001-01-01", "9999-12-31")["files"]) == 1
    assert live_analytics(school, "2020-01-01", "2020-01-02")["files"] == []
    assert live_analytics(school, "9999-01-01", "9999-12-31")["files"] == []
    for window in (("2026-11-05", "2026-11-01"), ("yesterday", None)):
        with pytest.raises(ValueError):
            live_analytics(school, *window)


def test_learning_time_per_day_includes_idle_students(school):
    add_test(school, 2, datetime(2026, 11, 1, 7), title="Quiz")
    add_test(school, 3, datetime(2026, 11, 1, 7), title="Quiz")
    school.add(SystemSettings(key="tutor_usage_started_at", value="2026-10-01T00:00:00"))
    school.add(TutorDailyUsage(user_id=2, usage_date=date(2026, 11, 2), active_ms=90_000, credited_until=datetime(2026, 11, 2)))
    school.flush()
    usage = live_analytics(school, "2026-11-01", "2026-11-04")["usage"]
    assert [2, "2026-11-02", 1.5, 0.0, 0.0] in usage
    assert [row[1:3] for row in usage if row[0] == 3] == [["2026-11-01", 0.0], ["2026-11-04", 0.0]]


def test_different_questions_never_share_a_number():
    numbers = _QuestionNumbers()
    numbers.start_student()
    assert [numbers.label("Q1", "a"), numbers.label("Q2", "b"), numbers.label("Q3", "b")] == ["Q1", "Q2", "Q3"]
    numbers.start_student()  # shuffled paper with one other question
    assert [numbers.label("Q1", "b"), numbers.label("Q2", "a"), numbers.label("Q3", "c")] == ["Q2", "Q1", "Q4"]


def test_class_label():
    assert [class_label(v) for v in ("9", "9th", "Grade 11", "", None)] == [
        "Class 9", "Class 9", "Class 11", "Modernage", "Modernage"]


@pytest.mark.parametrize("role,status", [("admin", 200), ("sub_admin", 200), ("teacher", 403), ("student", 403), (None, 401)])
def test_only_admin_panel_roles_can_read_it(school, monkeypatch, role, status):
    monkeypatch.setattr("app.utils.auth.sync_session_user", lambda: None)
    monkeypatch.setattr(student_reporting_routes, "get_db", lambda: school)
    monkeypatch.setattr("app.models.UserModel.__init__", lambda self, user_id: None)
    monkeypatch.setattr("app.models.UserModel.get_role", lambda self: role)
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(student_reporting_routes.bp)
    client = app.test_client()
    if role:
        with client.session_transaction() as session:
            session["user_id"] = 1
    response = client.get("/admin/analytics/data", headers={"Accept": "application/json"})
    assert response.status_code == status
    if status == 200:
        assert response.headers["Cache-Control"] == "no-store"
        bad = client.get("/admin/analytics/data?start=2026-02-31", headers={"Accept": "application/json"})
        assert bad.status_code == 400
