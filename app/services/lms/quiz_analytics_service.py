"""Per-quiz class analytics for the teacher dashboard (Quiz Results -> Quiz Analysis).

Read-only: nothing here writes to the database. Only submitted attempts of
students actively enrolled in the class count, the same population the
Quiz Results table (``analytics_service.get_class_quiz_results``) uses.

Counting policy (``quiz_analysis_v1``):
* A question "seen" by an attempt is one in that attempt's question list.
* ``correct`` / ``incorrect`` / ``skipped`` (no option chosen) are reported
  separately; percentages are of the responses seen, so they add up to 100.
* Subtopic = the question's mapped Subtopic (``lms_question_taxonomy``) when
  resolved, otherwise the Topic printed on the paper, otherwise the question's
  own topic label; with none of those it is grouped under "Not mapped".
  Nothing is classified or stored on the fly.
* Strong area: >= ``STRONG_PERCENT`` correct; weak area: < ``WEAK_PERCENT``.
  Areas built from fewer than ``MIN_RESPONSES`` responses are flagged
  ``low_evidence`` and are never called strong or weak.
"""
from __future__ import annotations

import json
from statistics import median
from typing import Dict, List, Optional

from app.models.database_models import User as DBUser
from app.models.lms_models import (
    Assessment,
    AssessmentAttempt,
    Assignment,
    AssignmentSubmission,
    AttemptAnswer,
    Question,
    QuestionTaxonomy,
    Subtopic,
    Topic,
)
from app.services.lms.class_service import list_class_students, teacher_owns_class
from app.services.lms.exceptions import LMSNotFoundError, LMSValidationError
from app.utils.db import get_db

POLICY = "quiz_analysis_v1"
STRONG_PERCENT = 75.0
WEAK_PERCENT = 50.0
MIN_RESPONSES = 3
NOT_MAPPED = "Not mapped"
_LABELS = "ABCD"


def _pct(part: float, whole: float) -> Optional[float]:
    return round(100.0 * part / whole, 1) if whole else None


def _band(percent: Optional[float], responses: int) -> str:
    if percent is None or responses < MIN_RESPONSES:
        return "low_evidence"
    if percent >= STRONG_PERCENT:
        return "strong"
    if percent < WEAK_PERCENT:
        return "weak"
    return "developing"


def _options(question: Question) -> List[str]:
    try:
        raw = json.loads(question.options_json or "[]")
    except (ValueError, TypeError):
        return []
    out = []
    for opt in raw if isinstance(raw, list) else []:
        if isinstance(opt, dict):
            out.append(str(opt.get("text") or opt.get("latex") or "").strip())
        else:
            out.append(str(opt).strip())
    return out


def _question_area(question: Question, tax: Optional[QuestionTaxonomy], subtopics: Dict[int, Subtopic],
                   domains: Dict[int, str]) -> dict:
    """Subtopic/domain labels for one question, from data already stored."""
    from app.services.lms.taxonomy_service import clean_label, printed_topic_of

    domain_id = (tax.domain_topic_id if tax else None) or question.topic_id
    domain_name = domains.get(domain_id) if domain_id else None
    if not domain_name:
        domain_name = clean_label((tax.printed_domain if tax else None) or question.domain or "") or None

    sub = subtopics.get(tax.subtopic_id) if tax and tax.subtopic_id else None
    if sub is not None:
        return {"key": f"s{sub.id}", "subtopic_id": sub.id, "subtopic_name": sub.canonical_name,
                "domain_name": domain_name, "mapped": True}
    label = clean_label(
        (tax.printed_topic if tax else None) or printed_topic_of(question) or question.topic_label or ""
    )
    if label:
        return {"key": "l" + label.lower(), "subtopic_id": None, "subtopic_name": label,
                "domain_name": domain_name, "mapped": False}
    return {"key": "none", "subtopic_id": None, "subtopic_name": NOT_MAPPED,
            "domain_name": domain_name, "mapped": False}


def get_quiz_analysis(class_id: int, assignment_id: int, teacher_id: int) -> dict:
    """Overall, subtopic-wise and question-wise performance of one quiz assignment."""
    from app.services.lms.attempt_service import attempt_question_ids

    if not teacher_owns_class(teacher_id, class_id):
        raise LMSValidationError("Not authorized")
    db = get_db()
    assignment = (
        db.query(Assignment)
        .filter(Assignment.id == assignment_id, Assignment.class_id == class_id)
        .first()
    )
    if assignment is None:
        raise LMSNotFoundError("Quiz assignment not found in this class")
    quiz = db.query(Assessment).filter(Assessment.id == assignment.quiz_id).first()

    student_ids = [e.student_id for e in list_class_students(class_id)]
    subs = (
        db.query(AssignmentSubmission)
        .filter(
            AssignmentSubmission.assignment_id == assignment.id,
            AssignmentSubmission.status == "submitted",
            AssignmentSubmission.attempt_id.isnot(None),
            AssignmentSubmission.student_id.in_(student_ids or [-1]),
        )
        .all()
    )
    attempts = (
        db.query(AssessmentAttempt)
        .filter(
            AssessmentAttempt.id.in_([s.attempt_id for s in subs] or [-1]),
            AssessmentAttempt.status == "submitted",
        )
        .all()
    )
    users = {u.id: u for u in db.query(DBUser).filter(DBUser.id.in_(student_ids or [-1])).all()}

    # Question order: the quiz's own order, then any attempt-only questions.
    order: List[int] = [aq.question_id for aq in sorted(quiz.questions, key=lambda x: x.sort_order)] if quiz else []
    seen_by_attempt = {a.id: attempt_question_ids(a) for a in attempts}
    for qids in seen_by_attempt.values():
        for qid in qids:
            if qid not in order:
                order.append(qid)

    questions = {q.id: q for q in db.query(Question).filter(Question.id.in_(order or [-1])).all()}
    taxonomy = {
        t.question_id: t
        for t in db.query(QuestionTaxonomy).filter(QuestionTaxonomy.question_id.in_(order or [-1])).all()
    }
    subtopics = {
        s.id: s
        for s in db.query(Subtopic).filter(
            Subtopic.id.in_([t.subtopic_id for t in taxonomy.values() if t.subtopic_id] or [-1])
        ).all()
    }
    domain_ids = {t.domain_topic_id for t in taxonomy.values() if t.domain_topic_id}
    domain_ids |= {q.topic_id for q in questions.values() if q.topic_id}
    domains = {t.id: t.name for t in db.query(Topic).filter(Topic.id.in_(domain_ids or [-1])).all()}
    answers: Dict[int, Dict[int, AttemptAnswer]] = {}
    for ans in db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id.in_([a.id for a in attempts] or [-1])).all():
        answers.setdefault(ans.attempt_id, {})[ans.question_id] = ans

    # --- per question --------------------------------------------------------
    q_rows: Dict[int, dict] = {}
    for number, qid in enumerate(order, start=1):
        q = questions.get(qid)
        if q is None:
            continue
        opts = _options(q)
        q_rows[qid] = {
            "question_id": qid,
            "number": number,
            "question_text": q.question_text,
            "options": [{"label": _LABELS[i] if i < 4 else str(i + 1), "text": t, "picked": 0}
                        for i, t in enumerate(opts)],
            "correct_option_index": q.correct_option_index,
            "difficulty": q.printed_difficulty or None,
            "cognitive_level": q.cognitive_level,
            "area": _question_area(q, taxonomy.get(qid), subtopics, domains),
            "correct": 0, "incorrect": 0, "skipped": 0, "_times": [],
        }

    students = []
    for att in attempts:
        row_answers = answers.get(att.id, {})
        correct = 0
        seen = 0
        my_answers: List[dict] = []
        my_areas: Dict[str, dict] = {}
        for qid in seen_by_attempt.get(att.id, []):
            row = q_rows.get(qid)
            if row is None:
                continue
            seen += 1
            ans = row_answers.get(qid)
            area = row["area"]
            mine = my_areas.setdefault(area["key"], {
                "subtopic_id": area["subtopic_id"], "subtopic_name": area["subtopic_name"],
                "correct": 0, "incorrect": 0, "skipped": 0,
            })
            ci = row["correct_option_index"]
            entry = {
                "question_id": qid, "number": row["number"], "subtopic_name": area["subtopic_name"],
                "selected_label": None,
                "correct_label": row["options"][ci]["label"] if ci is not None and 0 <= ci < len(row["options"]) else None,
                "time_spent_seconds": ans.time_spent_seconds if ans is not None else None,
            }
            my_answers.append(entry)
            if ans is None or ans.selected_option_index is None:
                row["skipped"] += 1
                mine["skipped"] += 1
                entry["result"] = "skipped"
                continue
            if ans.is_correct:
                row["correct"] += 1
                mine["correct"] += 1
                correct += 1
                entry["result"] = "correct"
            else:
                row["incorrect"] += 1
                mine["incorrect"] += 1
                entry["result"] = "incorrect"
            idx = ans.selected_option_index
            if 0 <= idx < len(row["options"]):
                row["options"][idx]["picked"] += 1
                entry["selected_label"] = row["options"][idx]["label"]
            if ans.time_spent_seconds:
                row["_times"].append(ans.time_spent_seconds)
        my_answers.sort(key=lambda e: e["number"])
        for mine in my_areas.values():
            n = mine["correct"] + mine["incorrect"] + mine["skipped"]
            mine["responses"] = n
            mine["percent_correct"] = _pct(mine["correct"], n)
            mine["band"] = _band(mine["percent_correct"], n)
        if att.max_score:
            percent = round(100.0 * (att.score or 0) / att.max_score, 1)
        else:
            percent = _pct(correct, seen)
        user = users.get(att.student_id)
        duration = None
        if att.started_at and att.submitted_at:
            duration = max(0, int((att.submitted_at - att.started_at).total_seconds()))
        students.append({
            "student_id": att.student_id,
            "username": (user.full_name or user.username) if user else f"Student #{att.student_id}",
            "score_percent": percent,
            "correct": correct,
            "total": seen,
            "duration_seconds": duration,
            "attempt_id": att.id,
            "submitted_at": att.submitted_at.isoformat() if att.submitted_at else None,
            "subtopics": sorted(my_areas.values(),
                                key=lambda m: (m["percent_correct"] is None, m["percent_correct"] or 0)),
            "answers": my_answers,
        })
    students.sort(key=lambda s: (s["score_percent"] is None, s["score_percent"] or 0))

    question_list = []
    for qid in order:
        row = q_rows.get(qid)
        if row is None:
            continue
        responses = row["correct"] + row["incorrect"] + row["skipped"]
        times = row.pop("_times")
        wrong = [o for i, o in enumerate(row["options"]) if i != row["correct_option_index"] and o["picked"]]
        common_wrong = max(wrong, key=lambda o: o["picked"]) if wrong else None
        row.update({
            "responses": responses,
            "percent_correct": _pct(row["correct"], responses),
            "percent_incorrect": _pct(row["incorrect"], responses),
            "percent_skipped": _pct(row["skipped"], responses),
            "avg_time_seconds": round(sum(times) / len(times)) if times else None,
            "most_common_wrong_option": common_wrong["label"] if common_wrong else None,
            "most_common_wrong_count": common_wrong["picked"] if common_wrong else 0,
        })
        row["band"] = _band(row["percent_correct"], responses)
        question_list.append(row)

    # --- per subtopic --------------------------------------------------------
    areas: Dict[str, dict] = {}
    for row in question_list:
        a = row["area"]
        acc = areas.setdefault(a["key"], {
            "subtopic_id": a["subtopic_id"], "subtopic_name": a["subtopic_name"],
            "domain_name": a["domain_name"], "mapped": a["mapped"],
            "question_numbers": [], "correct": 0, "incorrect": 0, "skipped": 0,
        })
        acc["question_numbers"].append(row["number"])
        for k in ("correct", "incorrect", "skipped"):
            acc[k] += row[k]
    subtopic_list = []
    for acc in areas.values():
        responses = acc["correct"] + acc["incorrect"] + acc["skipped"]
        acc.update({
            "question_count": len(acc["question_numbers"]),
            "responses": responses,
            "percent_correct": _pct(acc["correct"], responses),
            "percent_incorrect": _pct(acc["incorrect"], responses),
            "percent_skipped": _pct(acc["skipped"], responses),
        })
        acc["band"] = _band(acc["percent_correct"], responses)
        subtopic_list.append(acc)
    subtopic_list.sort(key=lambda s: (s["percent_correct"] is None, s["percent_correct"] or 0))

    # --- overall ---------------------------------------------------------------
    scores = [s["score_percent"] for s in students if s["score_percent"] is not None]
    durations = [s["duration_seconds"] for s in students if s["duration_seconds"] is not None]
    total_correct = sum(r["correct"] for r in question_list)
    total_incorrect = sum(r["incorrect"] for r in question_list)
    total_skipped = sum(r["skipped"] for r in question_list)
    total_responses = total_correct + total_incorrect + total_skipped
    distribution = [
        {"label": "0-39%", "min": 0, "max": 40},
        {"label": "40-59%", "min": 40, "max": 60},
        {"label": "60-79%", "min": 60, "max": 80},
        {"label": "80-100%", "min": 80, "max": 100.01},
    ]
    for d in distribution:
        d["count"] = sum(1 for s in scores if d["min"] <= s < d["max"])
        d.pop("min")
        d.pop("max")

    overview = {
        "enrolled_students": len(student_ids),
        "submitted_count": len(students),
        "not_submitted_count": max(0, len(student_ids) - len(students)),
        "completion_percent": _pct(len(students), len(student_ids)),
        "question_count": len(question_list),
        "average_percent": round(sum(scores) / len(scores), 1) if scores else None,
        "median_percent": round(median(scores), 1) if scores else None,
        "highest_percent": max(scores) if scores else None,
        "lowest_percent": min(scores) if scores else None,
        "average_duration_seconds": round(sum(durations) / len(durations)) if durations else None,
        "total_responses": total_responses,
        "correct": total_correct,
        "incorrect": total_incorrect,
        "skipped": total_skipped,
        "percent_correct": _pct(total_correct, total_responses),
        "percent_incorrect": _pct(total_incorrect, total_responses),
        "percent_skipped": _pct(total_skipped, total_responses),
        "score_distribution": distribution,
    }

    strong = [s for s in subtopic_list if s["band"] == "strong"]
    weak = [s for s in subtopic_list if s["band"] == "weak"]
    strong.sort(key=lambda s: -(s["percent_correct"] or 0))
    return {
        "assignment_id": assignment.id,
        "quiz_id": assignment.quiz_id,
        "title": assignment.title,
        "due_date": assignment.due_date.isoformat() if assignment.due_date else None,
        "overview": overview,
        "subtopics": subtopic_list,
        "questions": question_list,
        "class_picture": {
            "strong_areas": [_area_brief(s) for s in strong],
            "weak_areas": [_area_brief(s) for s in weak],
            "hardest_questions": [
                _question_brief(r) for r in sorted(
                    (r for r in question_list if r["band"] == "weak"),
                    key=lambda r: r["percent_correct"] or 0,
                )[:5]
            ],
            "easiest_questions": [
                _question_brief(r) for r in sorted(
                    (r for r in question_list if r["band"] == "strong"),
                    key=lambda r: -(r["percent_correct"] or 0),
                )[:5]
            ],
            "students_needing_support": [
                {k: s[k] for k in ("student_id", "username", "score_percent", "correct", "total")}
                for s in students if s["score_percent"] is not None and s["score_percent"] < WEAK_PERCENT
            ],
        },
        "students": students,
        "not_submitted": _not_submitted(db, assignment.id, student_ids, {s["student_id"] for s in students}),
        "thresholds": {"strong_percent": STRONG_PERCENT, "weak_percent": WEAK_PERCENT,
                       "min_responses": MIN_RESPONSES},
        "policy": POLICY,
    }


def list_quiz_class_assignments(quiz_id: int, teacher_id: int) -> List[dict]:
    """Published/closed assignments of one quiz in this teacher's active classes (newest first)."""
    from app.models.lms_models import ClassEnrollment, SchoolClass

    db = get_db()
    rows = (
        db.query(Assignment, SchoolClass)
        .join(SchoolClass, SchoolClass.id == Assignment.class_id)
        .filter(
            Assignment.quiz_id == quiz_id,
            Assignment.status.in_(("published", "closed")),
            SchoolClass.teacher_id == teacher_id,
            SchoolClass.is_active.is_(True),
        )
        .order_by(Assignment.id.desc())
        .all()
    )
    out = []
    for assignment, klass in rows:
        enrolled = {
            e.student_id
            for e in db.query(ClassEnrollment).filter(
                ClassEnrollment.class_id == klass.id, ClassEnrollment.status == "active"
            ).all()
        }
        submitted = sum(
            1 for s in db.query(AssignmentSubmission).filter(
                AssignmentSubmission.assignment_id == assignment.id,
                AssignmentSubmission.status == "submitted",
            ).all()
            if s.student_id in enrolled
        )
        out.append({
            "assignment_id": assignment.id,
            "class_id": klass.id,
            "class_name": klass.name,
            "grade_level": klass.grade_level,
            "title": assignment.title,
            "due_date": assignment.due_date.isoformat() if assignment.due_date else None,
            "enrolled_students": len(enrolled),
            "submitted_count": submitted,
        })
    return out


def _not_submitted(db, assignment_id: int, student_ids: List[int], submitted: set) -> List[dict]:
    """Enrolled students with no submitted attempt, and how far they got."""
    missing = [sid for sid in student_ids if sid not in submitted]
    if not missing:
        return []
    status = {
        s.student_id: s.status
        for s in db.query(AssignmentSubmission).filter(
            AssignmentSubmission.assignment_id == assignment_id,
            AssignmentSubmission.student_id.in_(missing),
        ).all()
    }
    users = {u.id: u for u in db.query(DBUser).filter(DBUser.id.in_(missing)).all()}
    out = []
    for sid in missing:
        user = users.get(sid)
        st = status.get(sid) or "not_started"
        out.append({
            "student_id": sid,
            "username": (user.full_name or user.username) if user else f"Student #{sid}",
            "status": "in_progress" if st == "submitted" else st,
        })
    out.sort(key=lambda s: s["username"].lower())
    return out


def _area_brief(s: dict) -> dict:
    return {k: s[k] for k in ("subtopic_id", "subtopic_name", "domain_name", "percent_correct",
                              "correct", "incorrect", "skipped", "responses", "question_numbers")}


def _question_brief(r: dict) -> dict:
    return {
        "question_id": r["question_id"], "number": r["number"], "percent_correct": r["percent_correct"],
        "subtopic_name": r["area"]["subtopic_name"], "most_common_wrong_option": r["most_common_wrong_option"],
    }
