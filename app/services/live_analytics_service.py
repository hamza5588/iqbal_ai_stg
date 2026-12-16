"""Data for the Admin Console Analytics page, read straight from the database.

The page (static/dashboard/iqbalai-teacher-analytics.html) was built for uploaded report files.
It gets the same rows here, without anybody downloading and uploading an Excel file.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from sqlalchemy import func

from app.models.database_models import TutorDailyUsage, User
from app.models.lms_models import AssessmentAttempt
from app.services.student_reporting_service import (
    EXPORT_HEADERS,
    REPORT_ZONE,
    _local_day,
    _tracking_start_day,
    build_report,
)
from app.services.tutor_usage_service import load_activity_seconds
from app.utils.schools import SCHOOL_NAME

_HEAD_COLUMNS = 19  # per student; the rest of EXPORT_HEADERS is per question
_SCHOOL = EXPORT_HEADERS.index("School")
_DATE = EXPORT_HEADERS.index("Test Date")
_STUDENT_ID = 17
_DAILY_DETAIL = 18


def class_label(value) -> str:
    """'9', '9th', 'Grade 9' -> 'Class 9', so one class is not split by how it was typed."""
    text = str(value or "").strip()
    number = re.search(r"\d+", text)
    return f"Class {int(number.group())}" if number else (text or SCHOOL_NAME)


def _day(value, name):
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        raise ValueError(f"Use a valid {name} date (YYYY-MM-DD).") from None


class _QuestionNumbers:
    """Give each different question of a test its own number.

    "Q1" can be another question for another student (each has their own first quiz, shuffled order), and
    the page counts answers per question number. Numbers are kept wherever they do not clash.
    """

    def __init__(self):
        self.labels, self.used, self.seen = {}, set(), {}

    def start_student(self):
        self.seen = {}

    def label(self, number: str, text) -> str:
        text = str(text or "").strip()
        if not text:
            return number
        # The same wording twice in one paper is two questions.
        self.seen[text] = self.seen.get(text, 0) + 1
        key = (text, self.seen[text])
        if key not in self.labels:
            label, nxt = number, len(self.used) + 1
            while label in self.used:
                label, nxt = f"Q{nxt}", nxt + 1
            self.labels[key] = label
            self.used.add(label)
        return self.labels[key]


def _usage_rows(db, student_ids, start_day: date, end_day: date) -> list[list]:
    """[student_id, day, total, chat, practice] in minutes; same totals as the Daily Usage page.

    Days without activity are left out, except the first and last day of the window: they tell the
    page which period is covered, so an inactive student shows 0 and not "no data".
    """
    if not student_ids:
        return []
    track_start = _tracking_start_day(db)
    tutor = {
        (row.user_id, row.usage_date): int(row.active_ms or 0) // 1000
        for row in db.query(TutorDailyUsage).filter(
            TutorDailyUsage.user_id.in_(student_ids),
            TutorDailyUsage.usage_date.between(start_day, end_day),
        )
    }
    activity = load_activity_seconds(db, db.query(User).filter(User.id.in_(student_ids)), start_day, end_day)
    keys = {key for key, seconds in tutor.items() if seconds} | set(activity)
    if track_start and track_start <= end_day:
        edges = {max(start_day, track_start), end_day}
        keys |= {(student_id, day) for student_id in student_ids for day in edges}
    rows = []
    for student_id, day in sorted(keys):
        extra = activity.get((student_id, day), {})
        chat, practice = extra.get("learning_chat", 0), extra.get("ai_guided_practice", 0)
        total = tutor.get((student_id, day), 0) + chat + practice
        rows.append([student_id, day.isoformat(), *(round(value / 60, 2) for value in (total, chat, practice))])
    return rows


def live_analytics(db, start=None, end=None) -> dict:
    today = datetime.now(REPORT_ZONE).date()
    first = db.query(func.min(AssessmentAttempt.submitted_at)).join(
        User, User.id == AssessmentAttempt.student_id
    ).filter(AssessmentAttempt.status == "submitted", User.role == "student").scalar()
    first_day = _local_day(first) if first else today
    start_day, end_day = _day(start, "start") or first_day, _day(end, "end") or today
    if end_day < start_day:
        raise ValueError("End date cannot be before start date.")
    # Nothing exists outside this window; it also keeps odd dates such as year 0001 harmless.
    query_start = min(max(start_day, first_day - timedelta(days=1)), today)
    query_end = min(max(end_day, query_start), today) if end_day >= first_day - timedelta(days=1) else None

    payload = {
        "start": start_day.isoformat(), "end": end_day.isoformat(), "today": today.isoformat(),
        "first_test_day": first_day.isoformat() if first else None,
        "columns": list(EXPORT_HEADERS), "head_columns": _HEAD_COLUMNS,
        "texts": [], "files": [], "students": {}, "usage": [], "automatic_attempts": 0,
    }
    if not first or query_end is None or start_day > today:
        return payload

    report = build_report(
        db, {"start": query_start.isoformat(), "end": query_end.isoformat()}, live_analytics=True
    )
    student_ids = sorted({row[_STUDENT_ID] for item in report["files"] for row in item["rows"]})
    students = {
        user.id: user for user in db.query(User).filter(User.id.in_(student_ids or [-1]))
    }
    labels = {student_id: class_label(user.class_standard) for student_id, user in students.items()}

    # Question texts repeat for every student: send each text once and refer to it by position.
    texts, position = [], {}

    def ref(value):
        if value is None or value == "":
            return None
        value = str(value)
        if value not in position:
            position[value] = len(texts)
            texts.append(value)
        return position[value]

    # All baselines are one test on the page, so they share one question numbering.
    baseline_numbers = _QuestionNumbers()
    for item in report["files"]:
        numbers = baseline_numbers if item["test_type"] == "Baseline" else _QuestionNumbers()
        attempts, current, previous, done = [], None, None, set()
        for row in item["rows"]:
            identity = row[:_HEAD_COLUMNS]
            if identity != previous or row[_HEAD_COLUMNS] in ("Q1", ""):
                previous = identity
                # Same-titled copies taken on one day are one test: keep the latest attempt.
                if row[_STUDENT_ID] in done:
                    current = None
                    continue
                done.add(row[_STUDENT_ID])
                head = list(row[:_HEAD_COLUMNS])
                head[_SCHOOL] = labels.get(row[_STUDENT_ID], SCHOOL_NAME)
                head[_DATE] = row[_DATE].isoformat()
                head[_DAILY_DETAIL] = None
                current = (head, [])
                attempts.append(current)
                numbers.start_student()
            if current is None:
                continue
            question = list(row[_HEAD_COLUMNS:len(EXPORT_HEADERS)])
            if question[0]:
                question[0] = numbers.label(question[0], question[3])
                current[1].append([ref(value) for value in question])
        payload["files"].append({
            "name": item["filename"], "title": item["title"], "test_type": item["test_type"],
            "attempts": attempts,
        })
    payload["texts"] = texts
    payload["students"] = {
        student_id: [user.full_name or user.username, user.useremail, labels[student_id]]
        for student_id, user in students.items()
    }
    payload["usage"] = _usage_rows(db, student_ids, query_start, query_end)
    payload["automatic_attempts"] = report["diagnostics"]["unclassified"]
    return payload
