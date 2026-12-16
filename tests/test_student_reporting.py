import io
from datetime import date, datetime
from pathlib import Path

import pytest
from flask import Flask
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.database_models import Base, TutorDailyUsage, User
from app.models.lms_models import (
    Assessment,
    AssessmentAttempt,
    AssessmentQuestion,
    AttemptAnswer,
    Question,
    Topic,
)
from app.routes.student_reporting_routes import bp
from app.services.student_reporting_service import (
    ANSWER_HEADERS,
    QUIZ_HEADERS,
    RESULT_HEADERS,
    TOPIC_HEADERS,
    build_report,
    classify_assessment,
    export_report,
    reporting_options,
    workbook_for_file,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def user(user_id, email, role="student", name=None, school="School A"):
    return User(
        id=user_id, username=email.split("@")[0], full_name=name or f"Student {user_id}",
        school_name=school, useremail=email, password="not-used", role=role,
        class_standard="9", medium="English", groq_api_key="not-used",
    )


def seed_attempt(db, student_id=2, *, submitted=datetime(2026, 10, 29, 7, 30), correct=True, title="Algebra Test", assessment_created=None):
    topic = Topic(name="Algebra", slug=f"algebra-{student_id}-{int(submitted.timestamp())}", subject="Mathematics", grade_level="9")
    db.add(topic); db.flush()
    question = Question(
        topic_id=topic.id, question_text="2 + 2 = ?",
        options_json='[{"label":"A","text":"3"},{"label":"B","text":"4"},{"label":"C","text":"5"},{"label":"D","text":"6"}]',
        correct_option_index=1, difficulty="easy", source_type="manual",
    )
    assessment = Assessment(
        title=title, assessment_type="quiz", creation_mode="manual", status="published",
        created_at=assessment_created or submitted,
    )
    db.add_all([question, assessment]); db.flush()
    db.add(AssessmentQuestion(assessment_id=assessment.id, question_id=question.id, sort_order=1))
    attempt = AssessmentAttempt(
        student_id=student_id, assessment_id=assessment.id, status="submitted",
        started_at=datetime(2026, 10, 29, 7, 0), submitted_at=submitted,
        score=1 if correct else 0, max_score=1,
    )
    db.add(attempt); db.flush()
    db.add(AttemptAnswer(
        attempt_id=attempt.id, question_id=question.id,
        selected_option_index=1 if correct else 0, is_correct=correct,
    ))
    db.flush()
    return assessment, attempt, question


def test_classification_is_cohort_scoped_and_prevents_duplicate_baselines(db):
    db.add(user(1, "admin@example.com", "admin"))
    first = Assessment(title="Baseline A", assessment_type="quiz", creation_mode="manual", status="published")
    second = Assessment(title="Baseline B", assessment_type="quiz", creation_mode="manual", status="published")
    db.add_all([first, second]); db.flush()

    classify_assessment(db, first.id, "pilot", "Baseline", None, 1)
    db.flush()
    with pytest.raises(ValueError, match="already a Baseline"):
        classify_assessment(db, second.id, "pilot", "Baseline", None, 1)
    # Another cohort is isolated, and explicit unclassification frees the original cohort.
    classify_assessment(db, second.id, "another-pilot", "Baseline", None, 1)
    classify_assessment(db, first.id, "pilot", "", None, 1)
    db.flush()
    assert classify_assessment(db, second.id, "pilot", "Baseline", None, 1)["test_type"] == "Baseline"


def test_report_uses_latest_attempt_actual_answers_topics_and_usage(db):
    db.add_all([user(1, "admin@example.com", "admin"), user(2, "student@example.com", name="Ayesha")]); db.flush()
    assessment, older, question = seed_attempt(db, correct=False)
    newer = AssessmentAttempt(
        student_id=2, assessment_id=assessment.id, status="submitted",
        started_at=datetime(2026, 10, 29, 8, 0), submitted_at=datetime(2026, 10, 29, 8, 15),
        score=1, max_score=1,
    )
    db.add(newer); db.flush()
    db.add(AttemptAnswer(attempt_id=newer.id, question_id=question.id, selected_option_index=1, is_correct=True))
    classify_assessment(db, assessment.id, "pilot", "Baseline", None, 1)
    db.add(TutorDailyUsage(user_id=2, usage_date=date(2026, 10, 29), active_ms=600000, credited_until=datetime(2026, 10, 29, 8, 10)))
    db.commit()

    report = build_report(db, {"cohort": "pilot", "start": "2026-10-29", "end": "2026-10-29", "test_type": "baseline", "assessment_id": assessment.id})

    assert report["attempts"] == 1
    result = report["files"][0]["results"][0]
    assert result[6:11] == [1, 1, 0, 1.0, 15.0]
    assert RESULT_HEADERS[-1] == "Quiz Time Taken (Minutes)"
    assert QUIZ_HEADERS[19:27] == [
        "Question No", "Domain", "Topic", "Question", "Student Selected", "Correct Answer", "Is Correct",
        "Question Time (Seconds)",
    ]
    assert report["files"][0]["topics"][0][2:] == ["", "Algebra", 1, 1, 1.0]
    assert report["files"][0]["answers"][0][2:5] == ["Q1", "", "Algebra"]
    assert report["files"][0]["answers"][0][6:9] == ["B", "B", "Yes"]
    long_row = report["files"][0]["rows"][0]
    assert long_row[0] == "Ayesha"
    assert long_row[19:26] == ["Q1", "", "Algebra", long_row[22], "B", "B", "Yes"]
    assert "time_tracking" in report
    assert report["time_tracking"]["quiz_attempts"][0]["wall_clock_minutes"] == 15.0
    assert report["learning_usage"]
    assert report["learning_usage"][0][:4] == [date(2026, 10, 29), 2, "Ayesha", "Modernage"]
    assert report["attempt_rule"].startswith("Selected assessment:")


def test_report_includes_every_student_under_one_school(db):
    db.add_all([
        user(1, "admin@example.com", "admin"),
        user(2, "one@example.com", school="Old School Name"),
        user(3, "two@example.com", school=None),
    ]); db.flush()
    assessment, _, question = seed_attempt(db, student_id=2)
    attempt = AssessmentAttempt(student_id=3, assessment_id=assessment.id, status="submitted", started_at=datetime(2026,10,29,7), submitted_at=datetime(2026,10,29,7,10))
    db.add(attempt); db.flush(); db.add(AttemptAnswer(attempt_id=attempt.id, question_id=question.id, selected_option_index=1, is_correct=True))
    classify_assessment(db, assessment.id, "pilot", "FollowUp", 1, 1); db.commit()

    report = build_report(db, {"cohort":"pilot", "start":"2026-10-29", "end":"2026-10-29", "test_type":"all"})

    assert report["matching_students"] == 2 and report["warnings"] == []
    results = report["files"][0]["results"]
    assert {row[1] for row in results} == {"one@example.com", "two@example.com"}
    assert {row[2] for row in results} == {"Modernage"}
    assert {len(row) for row in results} == {11}
    assert {item["email"] for item in reporting_options(db, "pilot")["students"]} == {"one@example.com", "two@example.com"}


def test_all_tests_date_excludes_old_assessment_retake_but_explicit_selection_allows_it(db):
    db.add_all([
        user(1, "admin@example.com", "admin"),
        user(2, "retake@example.com"),
        user(3, "current@example.com"),
    ]); db.flush()
    old_quiz, _, _ = seed_attempt(
        db, 2, submitted=datetime(2026, 11, 2, 9, 13),
        assessment_created=datetime(2026, 10, 26, 8, 43),
        title="Practice Quiz 1 - Mathematics IX",
    )
    current_quiz, _, _ = seed_attempt(
        db, 3, submitted=datetime(2026, 11, 2, 8, 5),
        assessment_created=datetime(2026, 11, 2, 6, 48),
        title="Practice Quiz 2 - Mathematics IX",
    )
    classify_assessment(db, old_quiz.id, "default", "FollowUp", 1, 1)
    classify_assessment(db, current_quiz.id, "default", "FollowUp", 2, 1)
    db.commit()

    filters = {
        "cohort": "default", "start": "2026-11-02", "end": "2026-11-02",
        "test_type": "all", "assessment_id": "all",
    }
    all_tests = build_report(db, filters)
    assert all_tests["attempts"] == 1
    assert [row[5] for item in all_tests["files"] for row in item["results"]] == ["Practice Quiz 2 - Mathematics IX"]
    assert all_tests["attempt_rule"].startswith("All tests: assessment creation")

    explicit_retake = build_report(db, {**filters, "assessment_id": old_quiz.id})
    assert explicit_retake["attempts"] == 1
    assert explicit_retake["files"][0]["results"][0][5] == "Practice Quiz 1 - Mathematics IX"

    date_range = build_report(db, {**filters, "start": "2026-10-26"})
    assert date_range["attempts"] == 2


def test_same_named_school_assessments_can_be_selected_as_one_quiz(db):
    db.add_all([user(1, "admin@example.com", "admin"), user(2, "one@example.com"), user(3, "two@example.com")]); db.flush()
    first, _, _ = seed_attempt(db, student_id=2, title="Practice Quiz 2 - Mathematics IX")
    second, _, _ = seed_attempt(db, student_id=3, title="Practice Quiz 2 - Mathematics IX")
    classify_assessment(db, first.id, "pilot", "FollowUp", 2, 1)
    classify_assessment(db, second.id, "pilot", "FollowUp", 2, 1)
    db.commit()

    report = build_report(db, {
        "cohort":"pilot", "start":"2026-10-29", "end":"2026-10-29",
        "test_type":"all", "assessment_id":"title:Practice Quiz 2 - Mathematics IX",
    })

    assert report["attempts"] == 2
    assert report["matching_students"] == 2
    # Same title + day + FollowUp → one Excel (not one file per teacher copy).
    assert len(report["files"]) == 1
    assert report["files"][0]["filename"] == "FollowUp_2026-10-29.xlsx"
    assert sorted(report["files"][0]["assessment_ids"]) == sorted([first.id, second.id])
    assert {row[1] for row in report["files"][0]["results"]} == {"one@example.com", "two@example.com"}


def test_unmarked_quizzes_are_reported_without_setup(db):
    db.add_all([user(1, "admin@example.com", "admin"), *(user(i, f"s{i}@example.com") for i in (2, 3, 4))]); db.flush()
    seed_attempt(db, 2, submitted=datetime(2026, 10, 28, 7), title="First quiz")
    second, attempt, question = seed_attempt(db, 2, title="Second quiz")
    for student_id in (3, 4):  # student 3 had the first quiz too, student 4 is new
        if student_id == 3:
            first = db.query(Assessment).filter_by(title="First quiz").one()
            db.add(AssessmentAttempt(student_id=3, assessment_id=first.id, status="submitted", score=1, max_score=1,
                                     started_at=datetime(2026, 10, 28, 7), submitted_at=datetime(2026, 10, 28, 8)))
        db.add(AssessmentAttempt(student_id=student_id, assessment_id=second.id, status="submitted", score=1, max_score=1,
                                 started_at=attempt.started_at, submitted_at=attempt.submitted_at))
    db.commit()
    kinds = lambda report: [(item["title"], item["test_type"], len(item["results"])) for item in report["files"]]

    day = {"cohort": "default", "start": "2026-10-29", "end": "2026-10-29", "test_type": "all"}
    report = build_report(db, day)
    # One file for the quiz, although it is the new student's first one.
    assert kinds(report) == [("Second quiz", "FollowUp", 3)]
    assert report["diagnostics"] == {"submitted_candidates": 3, "unclassified": 0}
    assert not any("not configured" in warning for warning in report["warnings"])
    assert kinds(build_report(db, {**day, "student_ids": [4]})) == [("Second quiz", "FollowUp", 1)]
    assert kinds(build_report(db, {**day, "start": "2026-10-28", "end": "2026-10-28"})) == [("First quiz", "Baseline", 2)]
    assert {item["title"]: item["has_results"] for item in reporting_options(db, "default")["assessments"]} == {
        "First quiz": True, "Second quiz": True}

    # The admin's own choice wins, and other cohorts still need one.
    classify_assessment(db, second.id, "default", "Baseline", None, 1); db.commit()
    assert kinds(build_report(db, day)) == [("Second quiz", "Baseline", 3)]
    pilot = build_report(db, {**day, "cohort": "pilot"})
    assert pilot["files"] == [] and any("not configured" in warning for warning in pilot["warnings"])


def test_report_ui_uses_simple_primary_filters_and_cache_busts_loader():
    template = Path("templates/admin/sections/student_reports.html").read_text(encoding="utf-8")
    dashboard = Path("templates/admin/dashboard.html").read_text(encoding="utf-8")

    primary = template.split("<details", 1)[0]
    assert "Test date" in primary and "Assessment" in primary
    assert "ontrolled" not in template and "sr-school" not in template
    assert "Cohort" not in primary and "Test type" not in primary and "FollowUp order" not in template
    assert 'id="sr-cohort" value="default"' in template
    assert "student-reporting.js') }}?v=20261216sr4" in dashboard


def test_workbook_matches_admin_download_format_and_export_zips_per_quiz(db):
    file_data = {
        "test_type": "Baseline",
        "test_date": date(2026, 10, 29),
        "sheet_name": "First Quiz 29-Oct",
        "filename": "Baseline_2026-10-29.xlsx",
        "assessment_id": 1,
        "rows": [[
            "=unsafe", "student@example.com", "School", "Baseline", date(2026, 10, 29),
            "Test", 1, 1, 0, 1.0, 5.0, None, None, None, None, None, None, 2, None,
            "Q1", "Algebra", "Algebraic Formulas/Identities", "2+2?", "B", "B", "Yes", 12,
        ]],
        "results": [["=unsafe", "student@example.com", "School", "Baseline", date(2026, 10, 29), "Test", 1, 1, 0, 1.0, 5.0]],
        "topics": [["Student", "student@example.com", "Algebra", "Algebraic Formulas/Identities", 1, 1, 1.0]],
        "answers": [["Student", "student@example.com", "Q1", "Algebra", "Algebraic Formulas/Identities", "2+2?", "B", "B", "Yes", 12]],
    }
    stream = workbook_for_file(file_data)
    workbook = load_workbook(stream, data_only=False)
    # Exact admin download format: one sheet, 26 columns, navy + teal headers.
    assert workbook.sheetnames == ["First Quiz 29-Oct"]
    sheet = workbook["First Quiz 29-Oct"]
    assert [cell.value for cell in sheet[1]] == list(QUIZ_HEADERS[:26])
    assert sheet["A1"].fill.fgColor.rgb == "001F2865" and sheet["A1"].font.color.rgb == "00FFFFFF"
    assert sheet["N1"].fill.fgColor.rgb == "000D8075" and sheet["S1"].fill.fgColor.rgb == "000D8075"
    assert sheet["T1"].fill.fgColor.rgb == "001F2865"
    assert sheet.freeze_panes == "B2" and sheet.auto_filter.ref == "A1:Z2"
    assert sheet.row_dimensions[1].height == 58
    assert sheet.column_dimensions["W"].width == 70
    assert sheet["J2"].number_format == "0%"
    assert sheet["A2"].data_type == "s"  # formula injection is neutralized
    assert sheet["R2"].value == "2"  # student ID kept as text
    assert sheet["T2"].value == "Q1" and sheet["X2"].value == "B"
    assert sheet["Z2"].value == "Yes" and sheet["Z2"].fill.fgColor.rgb == "00DCF3E6"
    assert sheet.max_column == 26
    second = {
        **file_data,
        "sheet_name": "First Quiz 29-Oct",
        "filename": "Baseline_2026-10-29_2.xlsx",
        "rows": [[
            "Second", "second@example.com", "School B", "Baseline", date(2026, 10, 29),
            "Test B", 1, 0, 1, 0.0, 4.0, None, None, "0:05:00", "0:03:00", 0.0, 0, 3,
            "2026-10-29: chat 0:05:00, practice 0:03:00, total 0 [quiz day, not counted]",
            "Q1", "Numbers", "Laws of Exponents", "3+3?", "A", "B", "No", 8,
        ]],
        "results": [["Second", "second@example.com", "School B", "Baseline", date(2026, 10, 29), "Test B", 1, 0, 1, 0.0, 4.0]],
        "topics": [["Second", "second@example.com", "Numbers", "Laws of Exponents", 0, 1, 0.0]],
        "answers": [["Second", "second@example.com", "Q1", "Numbers", "Laws of Exponents", "3+3?", "A", "B", "No", 8]],
    }
    report = {
        "files": [file_data, second],
        "filters": {"start": "2026-10-29", "end": "2026-10-29"},
        "learning_usage": [],
    }
    bundled, name, mime = export_report(report)
    assert name == "IqbalAI_Performance_2026-10-29.zip"
    assert mime == "application/zip"
    import zipfile
    with zipfile.ZipFile(bundled) as archive:
        assert sorted(archive.namelist()) == [
            "Baseline_2026-10-29.xlsx",
            "Baseline_2026-10-29_2.xlsx",
        ]
        first_book = load_workbook(io.BytesIO(archive.read("Baseline_2026-10-29.xlsx")))
        assert first_book.active["B2"].value == "student@example.com"
        second_book = load_workbook(io.BytesIO(archive.read("Baseline_2026-10-29_2.xlsx")))
        assert second_book.active["Z2"].value == "No"
        assert second_book.active["Z2"].fill.fgColor.rgb == "00FDE2E4"


def test_report_api_requires_login(monkeypatch):
    monkeypatch.setattr("app.utils.auth.sync_session_user", lambda: None)
    app = Flask(__name__); app.secret_key = "test"; app.register_blueprint(bp)
    response = app.test_client().get("/admin/student-reporting/options", headers={"Accept":"application/json"})
    assert response.status_code == 401
    assert response.get_json()["error"] == "Login required"
