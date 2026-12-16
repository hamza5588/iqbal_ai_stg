"""Student performance reports (preview and Analytics-compatible Excel)."""

from __future__ import annotations

import io
import json
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable
from zoneinfo import ZoneInfo

import zipfile

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import and_, func

from app.models.database_models import SystemSettings, TutorDailyUsage, User
from app.models.lms_models import (
    Assessment,
    AssessmentAttempt,
    AssessmentQuestion,
    AssessmentReportClassification,
    AttemptAnswer,
    Question,
    QuestionTaxonomy,
    Topic,
)
from app.services.lms import time_tracking_service
from app.utils.schools import SCHOOL_NAME


REPORT_ZONE = ZoneInfo("Asia/Karachi")
TEST_TYPES = ("Baseline", "FollowUp")
COHORT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,99}$")
# One sheet · one row per student per question — matches login Analytics (IqbalAI_Dashboard_v23)
# upload format (Baseline_/FollowUp_ YYYY-MM-DD.xlsx).
QUIZ_HEADERS = [
    "Student Name",
    "Email",
    "School",
    "Test Type",
    "Test Date",
    "Test Name",
    "Total Questions",
    "Correct Answers",
    "Incorrect",
    "Percentage",
    "Quiz Time Taken (Minutes)",
    "Quiz Page Opens",
    "Time Away from IqbalAI (Minutes)",
    "Learning Chat Time (since previous quiz)",
    "AI-Guided Practice Time (since previous quiz)",
    "Total Time on IqbalAI (Active Minutes, since previous quiz)",
    "Days Learned",
    "IqbalAI Student ID",
    "Daily Learning Detail",
    "Question No",
    "Domain",
    "Topic",
    "Question",
    "Student Selected",
    "Correct Answer",
    "Is Correct",
    "Question Time (Seconds)",
]
# Back-compat aliases used by older unit tests / imports.
RESULT_HEADERS = QUIZ_HEADERS[:11]
TOPIC_HEADERS = ["Student Name", "Email", "Domain", "Topic", "Correct", "Total", "Score %"]
ANSWER_HEADERS = [
    "Student Name", "Email", "Question No", "Domain", "Topic", "Question",
    "Student Selected", "Correct Answer", "Is Correct", "Question Time (Seconds)",
]
LEARNING_USAGE_HEADERS = [
    "Date", "Student ID", "Student Name", "School Name", "AI Tutor Time", "Active Minutes", "Coverage",
]


def normalize_cohort(value) -> str:
    cohort = str(value or "default").strip()
    if not COHORT_RE.fullmatch(cohort):
        raise ValueError("Cohort must be 1-100 letters, numbers, spaces, dots, underscores or dashes.")
    return cohort


def normalize_test_type(value):
    key = str(value or "").strip().lower().replace("-", "")
    aliases = {"baseline": "Baseline", "followup": "FollowUp"}
    if key not in aliases:
        raise ValueError("Test type must be Baseline or FollowUp.")
    return aliases[key]


def _utc_now() -> datetime:
    return datetime.utcnow()


def _local_day(value: datetime) -> date:
    return value.replace(tzinfo=timezone.utc).astimezone(REPORT_ZONE).date()


def _utc_bounds(start_value, end_value, max_days: int | None = 366) -> tuple[date, date, datetime, datetime]:
    try:
        start_day = date.fromisoformat(str(start_value))
        end_day = date.fromisoformat(str(end_value or start_value))
    except (TypeError, ValueError):
        raise ValueError("Use valid report dates in YYYY-MM-DD format.")
    if end_day < start_day:
        raise ValueError("End date cannot be before start date.")
    if max_days is not None and (end_day - start_day).days > max_days:
        raise ValueError("A report range cannot exceed 367 days.")
    start_local = datetime.combine(start_day, time.min, tzinfo=REPORT_ZONE)
    end_local = datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=REPORT_ZONE)
    return (
        start_day,
        end_day,
        start_local.astimezone(timezone.utc).replace(tzinfo=None),
        end_local.astimezone(timezone.utc).replace(tzinfo=None),
    )


def classify_assessment(db, assessment_id, cohort, test_type, followup_order, actor_id) -> dict:
    cohort = normalize_cohort(cohort)
    assessment = db.query(Assessment).filter(Assessment.id == int(assessment_id)).one_or_none()
    if not assessment:
        raise ValueError("Assessment not found.")
    existing = db.query(AssessmentReportClassification).filter_by(assessment_id=assessment.id, cohort_key=cohort).one_or_none()
    if test_type in (None, ""):
        if existing:
            db.delete(existing)
        return {"assessment_id": assessment.id, "title": assessment.title, "test_type": None, "followup_order": None}
    test_type = normalize_test_type(test_type)
    if test_type == "Baseline":
        duplicate = db.query(AssessmentReportClassification).filter(
            AssessmentReportClassification.cohort_key == cohort,
            AssessmentReportClassification.test_type == "Baseline",
            AssessmentReportClassification.assessment_id != assessment.id,
        ).first()
        if duplicate:
            raise ValueError("There is already a Baseline assessment. Reclassify it first.")
        order = None
    else:
        if followup_order in (None, ""):
            if existing and existing.test_type == "FollowUp" and existing.followup_order:
                order = existing.followup_order
            else:
                maximum = db.query(func.max(AssessmentReportClassification.followup_order)).filter(
                    AssessmentReportClassification.cohort_key == cohort,
                    AssessmentReportClassification.test_type == "FollowUp",
                ).scalar() or 0
                order = maximum + 1
        else:
            try:
                order = int(followup_order)
            except (TypeError, ValueError):
                raise ValueError("FollowUp order must be a positive number.")
            if order < 1:
                raise ValueError("FollowUp order must be a positive number.")
    row = existing
    if not row:
        row = AssessmentReportClassification(assessment_id=assessment.id, cohort_key=cohort)
        db.add(row)
    row.test_type = test_type
    row.followup_order = order
    row.classified_by = actor_id
    row.updated_at = _utc_now()
    return {"assessment_id": assessment.id, "title": assessment.title, "test_type": test_type, "followup_order": order}


def reporting_options(db, cohort_value) -> dict:
    cohort = normalize_cohort(cohort_value)
    classifications = {row.assessment_id: row for row in db.query(AssessmentReportClassification).filter_by(cohort_key=cohort).all()}
    assessments = db.query(Assessment).order_by(Assessment.created_at.desc(), Assessment.id.desc()).all()
    students = db.query(User).filter(User.role == "student").order_by(func.lower(func.coalesce(User.full_name, User.username))).all()
    with_results = {row[0] for row in db.query(AssessmentAttempt.assessment_id).join(
        User, User.id == AssessmentAttempt.student_id
    ).filter(
        AssessmentAttempt.status == "submitted", AssessmentAttempt.submitted_at.isnot(None), User.role == "student"
    ).distinct()}
    return {
        "cohort": cohort,
        "assessments": [
            {"id": item.id, "title": item.title, "status": item.status, "has_results": item.id in with_results,
             "test_type": classifications[item.id].test_type if item.id in classifications else None,
             "followup_order": classifications[item.id].followup_order if item.id in classifications else None}
            for item in assessments
        ],
        "students": [{"id": item.id, "name": item.full_name or item.username, "email": item.useremail,
                      "class_standard": item.class_standard or ""} for item in students],
    }


def _option_value(question: Question, index):
    if index is None:
        return ""
    try:
        options = json.loads(question.options_json or "[]")
        option = options[int(index)]
        if isinstance(option, dict):
            return str(option.get("label") or option.get("text") or "")
        return str(option)
    except (ValueError, TypeError, IndexError, json.JSONDecodeError):
        return ""


def _domain_topic_labels(question: Question, topic: Topic | None, taxonomy: QuestionTaxonomy | None):
    """Prefer printed Domain/Topic labels; fall back to LMS topic name as Topic."""
    domain = ""
    topic_name = ""
    if taxonomy:
        domain = (taxonomy.printed_domain or "").strip()
        topic_name = (taxonomy.printed_topic or "").strip()
    if not topic_name and topic:
        topic_name = (topic.name or "").strip()
    if not domain and topic and topic_name and topic.name and topic.name.strip() != topic_name:
        domain = topic.name.strip()
    return domain, topic_name


def _tracking_start_day(db) -> date | None:
    row = db.query(SystemSettings).filter(SystemSettings.key == "tutor_usage_started_at").one_or_none()
    if not row or not row.value:
        return None
    try:
        started = datetime.fromisoformat(str(row.value).replace("Z", ""))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return started.astimezone(REPORT_ZONE).date()


def _ms_to_hms(ms: int | None) -> str | None:
    if ms is None:
        return None
    total_sec = max(0, int(ms) // 1000)
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


def _learning_usage_rows(db, students: list[User], start_day: date, end_day: date) -> list[list]:
    """Legacy daily AI Tutor rows (still returned in preview diagnostics / older consumers)."""
    if not students:
        return []
    ids = [student.id for student in students]
    usage_map = {
        (row.user_id, row.usage_date): int(row.active_ms or 0)
        for row in db.query(TutorDailyUsage).filter(
            TutorDailyUsage.user_id.in_(ids),
            TutorDailyUsage.usage_date >= start_day,
            TutorDailyUsage.usage_date <= end_day,
        ).all()
    }
    track_start = _tracking_start_day(db)
    rows = []
    day = start_day
    while day <= end_day:
        for student in sorted(students, key=lambda item: ((item.full_name or item.username or "").lower(), item.id)):
            tracked = track_start is not None and day >= track_start
            ms = usage_map.get((student.id, day)) if tracked else None
            if tracked and ms is None:
                ms = 0
            coverage = "Not tracked" if not tracked else ("Partial day" if day == track_start else "Tracked")
            rows.append([
                day,
                student.id,
                student.full_name or student.username,
                SCHOOL_NAME,
                timedelta(seconds=ms // 1000) if ms is not None else None,
                round(ms / 60000, 2) if ms is not None else None,
                coverage,
            ])
        day += timedelta(days=1)
    return rows


def _usage_map_for_students(db, student_ids: Iterable[int], start_day: date, end_day: date) -> dict[tuple[int, date], int]:
    ids = list(student_ids)
    if not ids:
        return {}
    return {
        (row.user_id, row.usage_date): int(row.active_ms or 0)
        for row in db.query(TutorDailyUsage).filter(
            TutorDailyUsage.user_id.in_(ids),
            TutorDailyUsage.usage_date >= start_day,
            TutorDailyUsage.usage_date <= end_day,
        ).all()
    }


def _learning_since_previous(
    *,
    student_id: int,
    quiz_day: date,
    previous_day: date | None,
    usage_map: dict[tuple[int, date], int],
    track_start: date | None,
    learning_chat_seconds: int = 0,
    ai_guided_practice_seconds: int = 0,
) -> tuple[str | None, str | None, float | None, int | None, str | None]:
    """Aggregate IqbalAI usage between the previous quiz and this quiz day.

    Learning Chat / AI-Guided Practice H:M:S come from per-question dwell sums
    (``time_tracking_service``). Daily total minutes still come from ``tutor_daily_usage.active_ms``.
    """
    chat_hms = time_tracking_service.seconds_to_hms(learning_chat_seconds) or "0:00:00"
    practice_hms = time_tracking_service.seconds_to_hms(ai_guided_practice_seconds) or "0:00:00"
    if track_start is None:
        # Still expose dwell-based chat/practice even when heartbeat tracking has not started.
        return chat_hms, practice_hms, None, None, None
    window_start = previous_day + timedelta(days=1) if previous_day else track_start
    if window_start < track_start:
        window_start = track_start
    if window_start > quiz_day:
        return chat_hms, practice_hms, 0.0, 0, None

    detail_parts: list[str] = []
    counted_ms = 0
    days_learned = 0
    day = window_start
    while day <= quiz_day:
        tracked = day >= track_start
        if not tracked:
            day += timedelta(days=1)
            continue
        ms = int(usage_map.get((student_id, day), 0))
        minutes = round(ms / 60000, 2)
        if day == quiz_day:
            detail_parts.append(
                f"{day.isoformat()}: chat {chat_hms}, practice {practice_hms}, total {minutes} [quiz day, not counted]"
            )
        else:
            if minutes > 0:
                days_learned += 1
                counted_ms += ms
            suffix = " (partial day)" if day == track_start else ""
            if minutes or day == track_start:
                detail_parts.append(f"{day.isoformat()}: total {minutes}{suffix}")
            else:
                detail_parts.append(f"{day.isoformat()}: 0")
        day += timedelta(days=1)

    total_minutes = round(counted_ms / 60000, 2)
    return chat_hms, practice_hms, total_minutes, days_learned, "; ".join(detail_parts) if detail_parts else None


def _automatic_test_types(db, rows) -> dict[tuple[int, int], str]:
    """(student_id, assessment_id) -> Baseline / FollowUp for the live Analytics page.

    What the admin marked always wins. Otherwise the first test a student ever submitted is their
    Baseline and the rest are FollowUps. The first one is looked up in all their attempts, so it
    does not depend on the chosen dates.
    """
    marked = {row[3].assessment_id: row[3].test_type for row in rows if row[3] is not None}
    student_ids = {row[2].id for row in rows}
    cohort_baselines = {
        row.assessment_id for row in db.query(AssessmentReportClassification).filter_by(
            cohort_key="default", test_type="Baseline"
        )
    }
    cohort_marked = {
        row.assessment_id for row in db.query(AssessmentReportClassification).filter_by(cohort_key="default")
    }
    first_test: dict[int, int] = {}
    has_marked_baseline = set()
    taken = db.query(AssessmentAttempt.student_id, AssessmentAttempt.assessment_id).filter(
        AssessmentAttempt.student_id.in_(student_ids or {-1}),
        AssessmentAttempt.status == "submitted",
        AssessmentAttempt.submitted_at.isnot(None),
    ).order_by(AssessmentAttempt.submitted_at, AssessmentAttempt.id)
    for student_id, assessment_id in taken:
        if assessment_id in cohort_baselines:
            has_marked_baseline.add(student_id)
        elif assessment_id not in cohort_marked:
            first_test.setdefault(student_id, assessment_id)
    result = {}
    for _, assessment, student, _ in rows:
        automatic = (
            "Baseline"
            if student.id not in has_marked_baseline and first_test.get(student.id) == assessment.id
            else "FollowUp"
        )
        result[(student.id, assessment.id)] = marked.get(assessment.id) or automatic
    return result


def _automatic_quiz_types(db, rows) -> dict[int, str]:
    """assessment_id -> one type per unmarked test for the Excel report.

    The report makes one file per quiz, so a quiz is Baseline only when it was the first test for most
    of the students who ever took it. Dates and student filters do not change the answer.
    """
    unmarked = {assessment.id for _, assessment, _, classification in rows if classification is None}
    if not unmarked:
        return {}
    takers = db.query(AssessmentAttempt, Assessment, User).join(
        Assessment, Assessment.id == AssessmentAttempt.assessment_id
    ).join(User, User.id == AssessmentAttempt.student_id).filter(
        AssessmentAttempt.assessment_id.in_(unmarked),
        AssessmentAttempt.status == "submitted",
        AssessmentAttempt.submitted_at.isnot(None),
        User.role == "student",
    ).all()
    votes = defaultdict(list)
    for (_, assessment_id), kind in _automatic_test_types(db, [(*row, None) for row in takers]).items():
        votes[assessment_id].append(kind == "Baseline")
    return {key: "Baseline" if sum(first) * 2 > len(first) else "FollowUp" for key, first in votes.items()}


def build_report(db, filters, *, live_analytics: bool = False) -> dict:
    """Results of the submitted attempts in a date window.

    ``live_analytics`` is the Analytics page reading the database directly. It differs from the
    Excel report in three ways: unmarked tests are typed per student, a test counts on the day it
    was taken whenever it was created, and the per-quiz learning time is skipped (the page gets
    learning time per day instead).
    """
    cohort = normalize_cohort(filters.get("cohort"))
    start_day, end_day, start_utc, end_utc = _utc_bounds(
        filters.get("start"), filters.get("end"), None if live_analytics else 366
    )
    type_scope = str(filters.get("test_type") or "all").strip().lower().replace("-", "")
    if type_scope not in {"all", "baseline", "followup"}:
        raise ValueError("Invalid test type selection.")
    assessment_value = filters.get("assessment_id")
    assessment_id = None
    assessment_title = None
    try:
        if isinstance(assessment_value, str) and assessment_value.startswith("title:"):
            assessment_title = assessment_value[6:].strip()
            if not assessment_title or len(assessment_title) > 512:
                raise ValueError
        elif assessment_value not in (None, "", "all"):
            assessment_id = int(assessment_value)
        student_ids = {int(value) for value in (filters.get("student_ids") or [])}
    except (TypeError, ValueError):
        raise ValueError("Invalid assessment or student selection.")

    query = db.query(AssessmentAttempt, Assessment, User, AssessmentReportClassification).join(
        Assessment, Assessment.id == AssessmentAttempt.assessment_id
    ).join(User, User.id == AssessmentAttempt.student_id).outerjoin(
        AssessmentReportClassification,
        and_(AssessmentReportClassification.assessment_id == AssessmentAttempt.assessment_id,
             AssessmentReportClassification.cohort_key == cohort),
    ).filter(
        AssessmentAttempt.status == "submitted",
        AssessmentAttempt.submitted_at.isnot(None),
        AssessmentAttempt.submitted_at >= start_utc,
        AssessmentAttempt.submitted_at < end_utc,
        User.role == "student",
    )
    all_assessments = assessment_id is None and assessment_title is None
    if all_assessments and not live_analytics:
        query = query.filter(
            Assessment.created_at >= start_utc,
            Assessment.created_at < end_utc,
        )
    if assessment_id:
        query = query.filter(AssessmentAttempt.assessment_id == assessment_id)
    elif assessment_title:
        query = query.filter(Assessment.title == assessment_title)
    if student_ids:
        query = query.filter(User.id.in_(student_ids))
    raw_candidates = query.order_by(AssessmentAttempt.submitted_at.desc(), AssessmentAttempt.id.desc()).all()
    unclassified_count = sum(classification is None for _, _, _, classification in raw_candidates)
    if live_analytics:
        types = _automatic_test_types(db, raw_candidates)
        raw_candidates = [
            (attempt, assessment, student, SimpleNamespace(test_type=types[(student.id, assessment.id)]))
            for attempt, assessment, student, _ in raw_candidates
        ]
    elif cohort == "default":
        # What the admin marked wins; every other test is typed here, so no setup is needed.
        quiz_types = _automatic_quiz_types(db, raw_candidates)
        raw_candidates = [
            row if row[3] is not None else (*row[:3], SimpleNamespace(test_type=quiz_types[row[1].id]))
            for row in raw_candidates
        ]
        unclassified_count = 0
    candidates = [
        row for row in raw_candidates
        if row[3] is not None and (
            type_scope == "all"
            or row[3].test_type == ("Baseline" if type_scope == "baseline" else "FollowUp")
        )
    ]
    selected = []
    seen = set()
    for attempt, assessment, student, classification in candidates:
        # Latest submitted attempt per student and assessment in the chosen window.
        key = (attempt.student_id, attempt.assessment_id)
        if key in seen:
            continue
        seen.add(key)
        selected.append((attempt, assessment, student, classification))

    attempt_ids = [row[0].id for row in selected]
    answer_rows = db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id.in_(attempt_ids or {-1})).all()
    answers_by_attempt = defaultdict(dict)
    for answer in answer_rows:
        answers_by_attempt[answer.attempt_id][answer.question_id] = answer
    assessment_ids = {row[0].assessment_id for row in selected}
    aq_rows = db.query(AssessmentQuestion).filter(AssessmentQuestion.assessment_id.in_(assessment_ids or {-1})).order_by(AssessmentQuestion.sort_order, AssessmentQuestion.id).all()
    default_question_ids = defaultdict(list)
    for row in aq_rows:
        default_question_ids[row.assessment_id].append(row.question_id)
    all_question_ids = set()
    ordered_question_ids = {}
    for attempt, *_ in selected:
        ids = None
        if attempt.question_ids_json:
            try:
                ids = [int(value) for value in json.loads(attempt.question_ids_json)]
            except (TypeError, ValueError, json.JSONDecodeError):
                ids = None
        ids = ids or default_question_ids[attempt.assessment_id] or list(answers_by_attempt[attempt.id])
        ordered_question_ids[attempt.id] = ids
        all_question_ids.update(ids)
    question_rows = db.query(Question, Topic).outerjoin(Topic, Topic.id == Question.topic_id).filter(Question.id.in_(all_question_ids or {-1})).all()
    questions = {question.id: (question, topic) for question, topic in question_rows}
    taxonomy_rows = db.query(QuestionTaxonomy).filter(QuestionTaxonomy.question_id.in_(all_question_ids or {-1})).all()
    taxonomies = {row.question_id: row for row in taxonomy_rows}

    warnings = set()
    if not raw_candidates:
        warnings.add("No submitted assessment attempts were found for the selected Pakistan-time date and filters.")
    if unclassified_count and not live_analytics:
        warnings.add(
            f"{unclassified_count} submitted attempt(s) were excluded because their assessment is not configured as Baseline or FollowUp."
        )

    # Previous quiz day per student (for "since previous quiz" learning columns).
    prior_days: dict[int, list[date]] = defaultdict(list)
    for attempt, _, student, _ in selected:
        prior_days[student.id].append(_local_day(attempt.submitted_at))
    for student_id, days in prior_days.items():
        prior_days[student_id] = sorted(set(days))

    usage_student_ids = {student.id for _, _, student, _ in selected}
    usage_map = _usage_map_for_students(db, usage_student_ids, start_day - timedelta(days=60), end_day)
    track_start = _tracking_start_day(db)

    # Cache Learning Chat / AI-Guided Practice dwell by (student_id, previous_day, quiz_day).
    activity_cache: dict[tuple[int, date | None, date], dict] = {}
    quiz_timing_by_attempt: dict[int, dict] = {}
    time_tracking_students: dict[str, dict] = {}

    files = defaultdict(lambda: {
        "rows": [], "results": [], "topics": [], "answers": [], "assessment_id": None,
        "assessment_ids": [], "title": "", "time_tracking": [],
    })
    scores = []
    for attempt, assessment, student, classification in selected:
        submitted_day = _local_day(attempt.submitted_at)
        # One workbook per test type + day + quiz title.
        # Same-titled copies from different teachers/classes merge into one Excel
        # (e.g. four "Practice Quiz 4" FollowUp sections → one FollowUp_DATE.xlsx).
        title_key = (assessment.title or "").strip() or f"assessment:{assessment.id}"
        file_key = (classification.test_type, submitted_day, title_key)
        bucket = files[file_key]
        if bucket["assessment_id"] is None:
            bucket["assessment_id"] = assessment.id
        if assessment.id not in bucket["assessment_ids"]:
            bucket["assessment_ids"].append(assessment.id)
        bucket["title"] = assessment.title or bucket["title"] or ""
        answer_map = answers_by_attempt[attempt.id]
        graded = [answer for answer in answer_map.values() if answer.is_correct is not None]
        total = len(graded)
        correct = sum(answer.is_correct is True for answer in graded)
        incorrect = sum(answer.is_correct is False for answer in graded)
        percentage = correct / total if total else None
        if total == 0:
            warnings.add("Some attempts have no stored grading outcomes; their percentages are blank.")

        quiz_timing = time_tracking_service.quiz_attempt_timing(
            attempt, answer_map.values(), ordered_question_ids[attempt.id]
        )
        quiz_timing_by_attempt[attempt.id] = quiz_timing
        minutes = quiz_timing.get("wall_clock_minutes")
        if minutes is None:
            warnings.add("Some attempts do not have a reliable duration; Quiz Time Taken is blank.")
        time_away = None
        if getattr(attempt, "offline_credit_seconds", None):
            time_away = round(int(attempt.offline_credit_seconds or 0) / 60, 2)

        earlier = [day for day in prior_days.get(student.id, []) if day < submitted_day]
        previous_day = earlier[-1] if earlier else None
        activity_key = (student.id, previous_day, submitted_day)
        if activity_key not in activity_cache:
            activity_cache[activity_key] = {} if live_analytics else time_tracking_service.activity_times_for_window(
                db, [student.id], previous_day, submitted_day
            ).get(student.id) or {
                "learning_chat_seconds": 0,
                "ai_guided_practice_seconds": 0,
                "learning_chat_hms": "0:00:00",
                "ai_guided_practice_hms": "0:00:00",
                "learning_chat": {"total_time_spent_seconds": 0, "sessions": [], "questions": []},
                "ai_guided_practice": {
                    "total_time_spent_seconds": 0,
                    "bank_questions": [],
                    "aigp_questions": [],
                    "questions": [],
                },
            }
        activity = activity_cache[activity_key]
        chat_hms, practice_hms, total_learn_min, days_learned, daily_detail = _learning_since_previous(
            student_id=student.id,
            quiz_day=submitted_day,
            previous_day=previous_day,
            usage_map=usage_map,
            track_start=track_start,
            learning_chat_seconds=int(activity.get("learning_chat_seconds") or 0),
            ai_guided_practice_seconds=int(activity.get("ai_guided_practice_seconds") or 0),
        )

        shared = [
            student.full_name or student.username,
            student.useremail,
            SCHOOL_NAME,
            classification.test_type,
            submitted_day,
            assessment.title,
            total,
            correct,
            incorrect,
            percentage,
            minutes,
            None,  # Quiz Page Opens — not tracked per attempt yet
            time_away,
            chat_hms,
            practice_hms,
            total_learn_min,
            days_learned,
            student.id,
            daily_detail,
        ]
        # Keep a one-row-per-student summary for preview counts / older tests.
        bucket["results"].append(shared[:11])
        if percentage is not None:
            scores.append(percentage)

        student_tt = time_tracking_students.setdefault(
            str(student.id),
            {
                "student_id": student.id,
                "email": student.useremail,
                "name": student.full_name or student.username,
                "quizzes": [],
                "learning_chat_seconds": 0,
                "ai_guided_practice_seconds": 0,
            },
        )
        student_tt["quizzes"].append(
            {
                "attempt_id": attempt.id,
                "assessment_id": assessment.id,
                "test_type": classification.test_type,
                "test_date": submitted_day.isoformat(),
                "wall_clock_seconds": quiz_timing.get("wall_clock_seconds"),
                "wall_clock_minutes": quiz_timing.get("wall_clock_minutes"),
                "question_dwell_total_seconds": quiz_timing.get("question_dwell_total_seconds"),
                "questions": quiz_timing.get("questions") or [],
                "learning_chat_seconds": int(activity.get("learning_chat_seconds") or 0),
                "ai_guided_practice_seconds": int(activity.get("ai_guided_practice_seconds") or 0),
                "learning_chat": activity.get("learning_chat"),
                "ai_guided_practice": activity.get("ai_guided_practice"),
            }
        )
        student_tt["learning_chat_seconds"] = max(
            int(student_tt["learning_chat_seconds"] or 0),
            int(activity.get("learning_chat_seconds") or 0),
        )
        student_tt["ai_guided_practice_seconds"] = max(
            int(student_tt["ai_guided_practice_seconds"] or 0),
            int(activity.get("ai_guided_practice_seconds") or 0),
        )
        bucket["time_tracking"].append(student_tt["quizzes"][-1])

        topic_totals = defaultdict(lambda: [0, 0])
        question_rows_written = 0
        q_time_by_number = {
            int(item["question_number"]): int(item.get("time_spent_seconds") or 0)
            for item in (quiz_timing.get("questions") or [])
        }
        for number, question_id in enumerate(ordered_question_ids[attempt.id], 1):
            pair = questions.get(question_id)
            if not pair:
                warnings.add("Some attempt questions no longer exist; missing question rows were omitted.")
                continue
            question, topic = pair
            answer = answer_map.get(question_id)
            domain_name, topic_name = _domain_topic_labels(question, topic, taxonomies.get(question_id))
            if not topic_name and not domain_name:
                warnings.add("Some questions have no domain/topic metadata; Domain/Topic are blank and no topic score is invented.")
            if answer and answer.is_correct is not None and topic_name:
                topic_totals[(domain_name, topic_name)][1] += 1
                topic_totals[(domain_name, topic_name)][0] += int(answer.is_correct is True)
            selected_label = _option_value(question, answer.selected_option_index) if answer else ""
            correct_label = (
                _option_value(question, question.correct_option_index) or question.correct_answer_raw or ""
            )
            is_correct = (
                "Yes" if answer and answer.is_correct is True
                else "No" if answer and answer.is_correct is False
                else ""
            )
            q_text = question.question_text or question.question_latex or ""
            q_seconds = q_time_by_number.get(number, int(getattr(answer, "time_spent_seconds", 0) or 0) if answer else 0)
            bucket["answers"].append([
                student.full_name or student.username, student.useremail, f"Q{number}", domain_name, topic_name,
                q_text, selected_label, correct_label, is_correct, q_seconds,
            ])
            bucket["rows"].append(shared + [
                f"Q{number}", domain_name, topic_name, q_text, selected_label, correct_label, is_correct, q_seconds,
            ])
            question_rows_written += 1
        if question_rows_written == 0:
            # Still emit a student row so Analytics can see the attempt score.
            bucket["rows"].append(shared + ["", "", "", "", "", "", "", None])
        for (domain_name, topic_name), (topic_correct, topic_total) in sorted(topic_totals.items()):
            bucket["topics"].append([
                student.full_name or student.username, student.useremail, domain_name, topic_name,
                topic_correct, topic_total, topic_correct / topic_total if topic_total else None,
            ])

    file_list = []
    same_day_sequence = defaultdict(int)
    for key in sorted(files, key=lambda item: (item[1], item[0], item[2])):
        test_type, test_day, title_key = key
        sequence_key = (test_type, test_day)
        same_day_sequence[sequence_key] += 1
        # Suffix only when different quiz titles share the same type/day.
        suffix = f"_{same_day_sequence[sequence_key]}" if same_day_sequence[sequence_key] > 1 else ""
        data = files[key]
        sheet_kind = "First Quiz" if test_type == "Baseline" else "Quiz"
        data.update({
            "test_type": test_type,
            "test_date": test_day,
            "sheet_name": f"{sheet_kind} {test_day.strftime('%d-%b')}",
            "filename": f"{test_type}_{test_day.isoformat()}{suffix}.xlsx",
            "merge_key": title_key,
        })
        file_list.append(data)
    selected_students = []
    seen_student_ids = set()
    for attempt, _, student, _ in selected:
        if student.id in seen_student_ids:
            continue
        seen_student_ids.add(student.id)
        selected_students.append(student)
    learning_usage = _learning_usage_rows(db, selected_students, start_day, end_day)

    for student_data in time_tracking_students.values():
        student_data["learning_chat_hms"] = time_tracking_service.seconds_to_hms(
            student_data.get("learning_chat_seconds")
        )
        student_data["ai_guided_practice_hms"] = time_tracking_service.seconds_to_hms(
            student_data.get("ai_guided_practice_seconds")
        )

    return {
        "filters": {"cohort": cohort, "start": start_day.isoformat(), "end": end_day.isoformat(),
                    "test_type": type_scope, "assessment_id": assessment_id, "assessment_title": assessment_title,
                    "student_ids": sorted(student_ids)},
        "matching_students": len({row[0].student_id for row in selected}),
        "attempts": len(selected), "average_score": (sum(scores) / len(scores) if scores else None),
        "topic_rows": sum(len(item["topics"]) for item in file_list), "files": file_list,
        "learning_usage": learning_usage,
        "time_tracking": {
            "students": list(time_tracking_students.values()),
            "quiz_attempts": list(quiz_timing_by_attempt.values()),
            "sources": {
                "quiz_wall_clock": "assessment_attempts.started_at → submitted_at",
                "quiz_per_question": "attempt_answers.time_spent_seconds",
                "learning_chat": "deficiency_chat_sessions.questions_json[*].time_spent_seconds",
                "ai_guided_practice": (
                    "lms_guided_practice_attempts.time_spent_seconds + "
                    "lms_aigp_session_items.time_spent_seconds"
                ),
            },
        },
        "warnings": sorted(warnings),
        "diagnostics": {
            "submitted_candidates": len(raw_candidates),
            "unclassified": unclassified_count,
        },
        "attempt_rule": (
            "All tests: assessment creation and attempt submission must both fall within the selected Pakistan-time date window."
            if all_assessments else
            "Selected assessment: latest submitted attempt per student within the selected Pakistan-time date window."
        ),
        "metric_rules": {
            "quiz_minutes": "Minutes from attempt started_at to submitted_at for this quiz.",
            "question_time_seconds": "Per-MCQ dwell from attempt_answers.time_spent_seconds.",
            "learning_chat_time": (
                "Sum of Learning Chat per-question dwell (questions_json.time_spent_seconds) "
                "since the student's previous quiz."
            ),
            "ai_guided_practice_time": (
                "Sum of bank Guided Practice + AI Guided Practice per-question dwell "
                "since the student's previous quiz."
            ),
            "learning_usage": (
                "Total Time on IqbalAI still comes from tutor_daily_usage.active_ms; "
                "Learning Chat / AI-Guided Practice columns use dwell sums above."
            ),
            "domain_topic": "Prefer printed Domain/Topic from question taxonomy; otherwise use the linked LMS topic name.",
            "export_format": (
                "One quiz title per workbook (same-day teacher/class copies merge), "
                "one sheet, one row per student per question — "
                "Analytics-compatible columns plus Question Time (Seconds)."
            ),
        },
    }


def _safe_text_cells(ws):
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"


def _sheet_title(file_data) -> str:
    name = str(file_data.get("sheet_name") or "Quiz").strip() or "Quiz"
    return name[:31]


# Exact admin download format (FollowUp_YYYY-MM-DD.xlsx):
# one sheet, one row per student per question, 26 columns, navy headers with the
# learning-usage block in teal, student-banded rows and coloured Is Correct cells.
EXPORT_HEADERS = QUIZ_HEADERS[:26]
_EXPORT_WIDTHS = [22, 34, 13, 10, 11, 30, 9, 9, 9, 10, 11, 9, 12, 13, 13, 15, 9, 10, 60, 9, 11, 40, 70, 9, 9, 9]
_EXPORT_NAVY = PatternFill("solid", fgColor="1F2865")
_EXPORT_TEAL = PatternFill("solid", fgColor="0D8075")
_EXPORT_TEAL_COLS = range(14, 20)  # N..S learning-usage columns
_EXPORT_CENTER_COLS = set(range(7, 19)) | {20, 24, 25, 26}  # G..R, T, X, Y, Z
_EXPORT_BAND = PatternFill("solid", fgColor="F3F5FA")
_EXPORT_YES = PatternFill("solid", fgColor="DCF3E6")
_EXPORT_NO = PatternFill("solid", fgColor="FDE2E4")
_EXPORT_BLANK = PatternFill("solid", fgColor="EEEEEE")
_EXPORT_BORDER = Border(bottom=Side(style="thin", color="E3E6EE"))


def workbook_for_file(file_data, learning_usage=None) -> io.BytesIO:
    """Build one quiz workbook in the exact admin download format (single sheet)."""
    rows = file_data.get("rows")
    if rows is None:
        # Older callers that only supply results/answers.
        rows = []
        by_email = {row[1]: row for row in (file_data.get("results") or [])}
        for answer in file_data.get("answers") or []:
            base = by_email.get(answer[1]) or [
                answer[0], answer[1], "",
                file_data.get("test_type") or "", file_data.get("test_date"),
                "", None, None, None, None, None,
            ]
            head = (list(base[:11]) + [None] * 19)[:19]
            rows.append(head + (list(answer[2:]) + [None] * 7)[:7])

    workbook = Workbook()
    ws = workbook.active
    ws.title = _sheet_title(file_data)
    ws.append(list(EXPORT_HEADERS))
    header_font = Font(bold=True, color="FFFFFF")
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for col, cell in enumerate(ws[1], 1):
        cell.fill = _EXPORT_TEAL if col in _EXPORT_TEAL_COLS else _EXPORT_NAVY
        cell.font = header_font
        cell.alignment = header_align
    ws.row_dimensions[1].height = 58

    center = Alignment(horizontal="center")
    band_index = -1
    previous_student = object()
    for row in rows:
        values = (list(row) + [None] * 26)[:26]
        if values[17] is not None:
            values[17] = str(values[17])  # IqbalAI Student ID is text in the reference file
        ws.append(values)
        r = ws.max_row
        student_key = values[1] or values[0]
        if student_key != previous_student:
            band_index += 1
            previous_student = student_key
        banded = band_index % 2 == 1
        no_answers = values[19] in (None, "")  # student row without question rows → grey row
        for col in range(1, 27):
            cell = ws.cell(r, col)
            cell.border = _EXPORT_BORDER
            if col in _EXPORT_CENTER_COLS:
                cell.alignment = center
            if no_answers:
                cell.fill = _EXPORT_BLANK
            elif col == 26:
                verdict = str(cell.value or "").strip().lower()
                cell.fill = _EXPORT_YES if verdict == "yes" else _EXPORT_NO if verdict == "no" else _EXPORT_BLANK
            elif banded:
                cell.fill = _EXPORT_BAND
        ws.cell(r, 5).number_format = "yyyy-mm-dd"
        ws.cell(r, 10).number_format = "0%"

    for col, width in enumerate(_EXPORT_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(26)}{ws.max_row}"
    _safe_text_cells(ws)
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


def export_report(report) -> tuple[io.BytesIO, str, str]:
    files = report["files"]
    if not files:
        raise ValueError("No matching submitted attempts were found. Nothing was exported.")
    if len(files) == 1:
        item = files[0]
        return (
            workbook_for_file(item),
            item["filename"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    # Analytics expects one file per quiz named TestType_YYYY-MM-DD.xlsx
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        used_names: set[str] = set()
        for item in files:
            name = item["filename"]
            if name in used_names:
                stem = Path(name).stem
                name = f"{stem}_{len(used_names) + 1}.xlsx"
            used_names.add(name)
            archive.writestr(name, workbook_for_file(item).getvalue())
    buffer.seek(0)
    start = report["filters"]["start"]
    end = report["filters"]["end"]
    date_label = start if start == end else f"{start}_to_{end}"
    filename = f"IqbalAI_Performance_{date_label}.zip"
    return buffer, filename, "application/zip"
