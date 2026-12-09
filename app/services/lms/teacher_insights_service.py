"""Dataset for the teacher "Full Analysis" page (static/teacher/insights/).

The page runs the reference analytics engine (``teacher-analytics-engine.js``)
in the browser. This module only builds the engine's input, one class at a
time, in the engine's data contract:

    {teachers, classes, students, quizzes, quiz_assignments, questions,
     attempts, responses, learning_usage, action_status}

Read-only except for ``save_action_status`` (the teacher's "Done" ticks).

Population and counting rules
* Students: active enrolments of the class.
* Quizzes: the class's published or closed quiz assignments that at least one
  student has submitted (one quiz per assignment), plus every diagnostic the
  class's students have submitted. A quiz nobody has taken yet would only add
  empty points to the trends, so it is left out until the first submission.
* Attempts: submitted attempts only; for a quiz assignment the attempt linked
  to the student's submission, for a diagnostic the student's FIRST submitted
  attempt (the engine's default "first attempt" policy).
* Responses: one row per question the attempt showed; a question with no
  option chosen is sent as blank (selected_option null, not correct).
* Topic of a question: the same Domain / Subtopic labels as Quiz Analysis
  (``quiz_analytics_service._question_area``); none -> the engine's
  "(no topic recorded)".
* Learning time: Learning Chat and AI Guided Practice seconds per student,
  bucketed by Pakistan day into the period that ends on each quiz's date
  (after the previous quiz, up to and including this one).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from statistics import median
from typing import Dict, List, Optional

from app.models.database_models import User as DBUser
from app.models.lms_models import (
    AIGPSession,
    AIGPSessionItem,
    Assessment,
    AssessmentAttempt,
    Assignment,
    AssignmentSubmission,
    AttemptAnswer,
    DeficiencyChatSession,
    GuidedPracticeAttempt,
    Question,
    QuestionTaxonomy,
    SchoolClass,
    Subtopic,
    TeacherActionStatus,
    Topic,
)
from app.services.lms.class_service import list_class_students, list_teacher_classes, teacher_owns_class
from app.services.lms.exceptions import LMSValidationError
from app.services.lms.quiz_analytics_service import NOT_MAPPED, _question_area
from app.utils.db import get_db

_LETTERS = "ABCD"
_PK_OFFSET = timedelta(hours=5)  # Asia/Karachi, no daylight saving
_QUIZ_STATUSES = ("published", "closed")
_MAX_KEY = 500


def _pk_day(value: Optional[datetime]) -> Optional[str]:
    return (value + _PK_OFFSET).date().isoformat() if value else None


def _letter(index: Optional[int]) -> Optional[str]:
    if index is None or index < 0:
        return None
    return _LETTERS[index] if index < len(_LETTERS) else str(index + 1)


def _name(user: Optional[DBUser], fallback: str) -> str:
    if user is None:
        return fallback
    return (user.full_name or "").strip() or user.username or fallback


def _minutes(seconds: float) -> float:
    return round(seconds / 60.0, 2)


def list_classes(teacher_id: int) -> List[dict]:
    return [{"class_id": str(c.id), "class_name": c.name, "grade_level": c.grade_level}
            for c in list_teacher_classes(teacher_id)]


def _require_class(teacher_id: int, class_id: int) -> SchoolClass:
    if not teacher_owns_class(teacher_id, class_id):
        raise LMSValidationError("Not authorized")
    return get_db().query(SchoolClass).filter(SchoolClass.id == class_id).first()


def build_class_dataset(class_id: int, teacher_id: int) -> dict:
    """The engine's dataset for one class of this teacher."""
    from app.services.lms.attempt_service import attempt_question_ids

    klass = _require_class(teacher_id, class_id)
    db = get_db()
    cid = str(class_id)
    student_ids = [e.student_id for e in list_class_students(class_id)]
    users = {u.id: u for u in db.query(DBUser).filter(DBUser.id.in_(student_ids + [teacher_id])).all()}

    # --- quizzes: assignments of this class + diagnostics its students took ---
    sources = []  # (quiz_id, assessment, attempts {student_id: attempt}, fallback date)
    assignments = (
        db.query(Assignment)
        .filter(Assignment.class_id == class_id, Assignment.status.in_(_QUIZ_STATUSES))
        .order_by(Assignment.id)
        .all()
    )
    assessments = {
        a.id: a for a in db.query(Assessment).filter(
            Assessment.id.in_([x.quiz_id for x in assignments] or [-1])).all()
    }
    if assignments and student_ids:
        subs = (
            db.query(AssignmentSubmission)
            .filter(
                AssignmentSubmission.assignment_id.in_([a.id for a in assignments]),
                AssignmentSubmission.status == "submitted",
                AssignmentSubmission.attempt_id.isnot(None),
                AssignmentSubmission.student_id.in_(student_ids),
            )
            .all()
        )
        atts = {
            a.id: a for a in db.query(AssessmentAttempt).filter(
                AssessmentAttempt.id.in_([s.attempt_id for s in subs] or [-1]),
                AssessmentAttempt.status == "submitted",
            ).all()
        }
    else:
        subs, atts = [], {}
    by_assignment: Dict[int, Dict[int, AssessmentAttempt]] = {}
    for s in subs:
        att = atts.get(s.attempt_id)
        if att is not None:
            by_assignment.setdefault(s.assignment_id, {})[s.student_id] = att
    for a in assignments:
        quiz = assessments.get(a.quiz_id)
        if quiz is None or not by_assignment.get(a.id):
            continue  # nobody has submitted it yet: nothing to analyse (Quiz Results still lists it)
        sources.append((f"A{a.id}", a.title or quiz.title, quiz, by_assignment.get(a.id, {}),
                        a.publish_at or a.created_at))

    if student_ids:
        diag_attempts = (
            db.query(AssessmentAttempt)
            .join(Assessment, Assessment.id == AssessmentAttempt.assessment_id)
            .filter(
                Assessment.assessment_type == "diagnostic",
                AssessmentAttempt.status == "submitted",
                AssessmentAttempt.student_id.in_(student_ids),
            )
            .order_by(AssessmentAttempt.submitted_at, AssessmentAttempt.id)
            .all()
        )
        firsts: Dict[int, Dict[int, AssessmentAttempt]] = {}
        for att in diag_attempts:
            firsts.setdefault(att.assessment_id, {}).setdefault(att.student_id, att)
        diag = {a.id: a for a in db.query(Assessment).filter(Assessment.id.in_(list(firsts) or [-1])).all()}
        for aid, per_student in firsts.items():
            quiz = diag.get(aid)
            if quiz is not None:
                sources.append((f"D{aid}", quiz.title or "Diagnostic test", quiz, per_student, quiz.created_at))

    # --- questions, labels and answers ---
    all_attempts = [att for _, _, _, per, _ in sources for att in per.values()]
    seen = {att.id: attempt_question_ids(att) for att in all_attempts}
    qids = set()
    for _, _, quiz, _, _ in sources:
        qids.update(aq.question_id for aq in quiz.questions)
    for ids in seen.values():
        qids.update(ids)
    questions = {q.id: q for q in db.query(Question).filter(Question.id.in_(list(qids) or [-1])).all()}
    taxonomy = {t.question_id: t for t in db.query(QuestionTaxonomy).filter(
        QuestionTaxonomy.question_id.in_(list(qids) or [-1])).all()}
    subtopics = {s.id: s for s in db.query(Subtopic).filter(
        Subtopic.id.in_([t.subtopic_id for t in taxonomy.values() if t.subtopic_id] or [-1])).all()}
    domain_ids = {t.domain_topic_id for t in taxonomy.values() if t.domain_topic_id}
    domain_ids |= {q.topic_id for q in questions.values() if q.topic_id}
    domains = {t.id: t.name for t in db.query(Topic).filter(Topic.id.in_(list(domain_ids) or [-1])).all()}
    answers: Dict[int, Dict[int, AttemptAnswer]] = {}
    for ans in db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id.in_([a.id for a in all_attempts] or [-1])).all():
        answers.setdefault(ans.attempt_id, {})[ans.question_id] = ans
    areas: Dict[int, dict] = {}

    def area(qid: int) -> dict:
        if qid not in areas:
            areas[qid] = _question_area(questions[qid], taxonomy.get(qid), subtopics, domains)
        return areas[qid]

    quizzes, quiz_assignments, q_rows, attempts_out, responses = [], [], [], [], []
    for quiz_id, title, quiz, per_student, fallback in sources:
        canonical = [aq.question_id for aq in sorted(quiz.questions, key=lambda x: x.sort_order)
                     if aq.question_id in questions]
        number = {qid: i for i, qid in enumerate(canonical, start=1)}
        emitted = set()

        def emit_question(qid: int, no: int) -> None:
            key = (qid, no)
            if key in emitted:
                return
            emitted.add(key)
            q = questions[qid]
            a = area(qid)
            topic = a["subtopic_name"] if a["subtopic_name"] != NOT_MAPPED else None
            q_rows.append({
                "question_id": f"{quiz_id}-Q{no}-{qid}", "quiz_id": quiz_id, "question_no": no,
                "version": 1, "text": q.question_text, "domain": a["domain_name"], "topic": topic,
                "correct_option": _letter(q.correct_option_index),
            })

        for qid in canonical:
            emit_question(qid, number[qid])
        dates = []
        for student_id, att in per_student.items():
            shown = [qid for qid in (seen.get(att.id) or canonical) if qid in questions]
            got = answers.get(att.id, {})
            attempt_key = f"{quiz_id}-T{att.id}"
            correct = 0
            for pos, qid in enumerate(shown, start=1):
                no = number.get(qid, pos)  # a variant question takes its slot in this attempt
                emit_question(qid, no)
                ans = got.get(qid)
                sel = _letter(ans.selected_option_index) if ans is not None else None
                ok = bool(ans is not None and sel is not None and ans.is_correct)
                correct += ok
                responses.append({"attempt_id": attempt_key, "question_id": f"{quiz_id}-Q{no}-{qid}",
                                  "selected_option": sel, "is_correct": ok})
            minutes = None
            if att.started_at and att.submitted_at:
                minutes = round(max(0.0, (att.submitted_at - att.started_at).total_seconds()) / 60.0, 1)
            day = _pk_day(att.submitted_at)
            if day:
                dates.append(day)
            attempts_out.append({
                "attempt_id": attempt_key, "quiz_id": quiz_id, "student_id": str(student_id),
                "submitted_at": day, "time_taken_min": minutes,
                "reported_correct": correct, "reported_total": len(shown),
            })
        quiz_date = sorted(dates)[len(dates) // 2] if dates else _pk_day(fallback)
        quizzes.append({
            "quiz_id": quiz_id, "title": title, "quiz_date": quiz_date,
            # The longest paper shown: a shorter (older) attempt is scored from its own questions.
            "total_questions": max([len(canonical)] + [len(seen.get(a.id) or canonical) for a in per_student.values()]),
            "is_diagnostic": quiz.assessment_type == "diagnostic",
        })
        quiz_assignments.append({"quiz_id": quiz_id, "class_id": cid, "assigned_date": quiz_date})

    students = [{"student_id": str(sid), "student_name": _name(users.get(sid), f"Student {sid}"), "class_id": cid}
                for sid in student_ids]
    teacher = users.get(teacher_id)
    return {
        "teachers": [{"teacher_id": str(teacher_id), "teacher_name": _name(teacher, "Teacher")}],
        "classes": [{"class_id": cid, "class_name": klass.name if klass else cid, "teacher_id": str(teacher_id)}],
        "students": students,
        "quizzes": quizzes,
        "quiz_assignments": quiz_assignments,
        "questions": q_rows,
        "attempts": attempts_out,
        "responses": responses,
        "learning_usage": _learning_usage(db, student_ids, quizzes),
        "action_status": _action_status(db, class_id),
    }


def _learning_usage(db, student_ids: List[int], quizzes: List[dict]) -> List[dict]:
    """Learning Chat / AI Guided Practice minutes per student in each quiz period."""
    dated = sorted((q for q in quizzes if q["quiz_date"]), key=lambda q: q["quiz_date"])
    if not student_ids or not dated:
        return []
    chat: Dict[tuple, float] = {}
    practice: Dict[tuple, float] = {}

    def add(bucket, sid, when, seconds):
        day = _pk_day(when)
        if day and seconds and seconds > 0:
            bucket[(sid, day)] = bucket.get((sid, day), 0.0) + float(seconds)

    for sid, when, raw in db.query(DeficiencyChatSession.student_id, DeficiencyChatSession.updated_at,
                                   DeficiencyChatSession.questions_json).filter(
            DeficiencyChatSession.student_id.in_(student_ids)).all():
        try:
            items = json.loads(raw or "[]")
        except (TypeError, ValueError):
            items = []
        total = 0
        for q in items if isinstance(items, list) else []:
            if isinstance(q, dict):
                try:
                    total += max(0, int(q.get("time_spent_seconds") or 0))
                except (TypeError, ValueError):
                    pass
        add(chat, sid, when, total)
    for sid, when, sec in db.query(GuidedPracticeAttempt.student_id, GuidedPracticeAttempt.answered_at,
                                   GuidedPracticeAttempt.time_spent_seconds).filter(
            GuidedPracticeAttempt.student_id.in_(student_ids)).all():
        add(practice, sid, when, sec)
    for sid, when, sec in db.query(AIGPSession.student_id, AIGPSessionItem.answered_at,
                                   AIGPSessionItem.time_spent_seconds).join(
            AIGPSession, AIGPSession.id == AIGPSessionItem.session_id).filter(
            AIGPSession.student_id.in_(student_ids)).all():
        add(practice, sid, when, sec)

    def by_student(bucket):
        out: Dict[int, List[tuple]] = {}
        for (sid, day), sec in bucket.items():
            out.setdefault(sid, []).append((day, sec))
        return out

    chat_by, practice_by = by_student(chat), by_student(practice)

    def period_sum(per_student, sid, start, end):
        return sum(v for d, v in per_student.get(sid, ()) if (start is None or d > start) and d <= end)

    rows, start = [], None
    for q in dated:
        end = q["quiz_date"]
        for sid in student_ids:
            rows.append({
                "student_id": str(sid), "period_end_quiz_id": q["quiz_id"], "period_end_date": end,
                "learning_chat_min": _minutes(period_sum(chat_by, sid, start, end)),
                "ai_practice_min": _minutes(period_sum(practice_by, sid, start, end)),
            })
        start = end
    return rows


def _action_status(db, class_id: int) -> List[dict]:
    return [
        {"class_id": str(r.class_id), "quiz_id": r.quiz_id, "action_key": r.action_key, "status": r.status,
         "done_at": r.done_at}
        for r in db.query(TeacherActionStatus).filter(TeacherActionStatus.class_id == class_id).all()
    ]


def save_action_status(class_id: int, teacher_id: int, payload: dict) -> dict:
    """Store one "Done" tick of the action plan (upsert by class + action key)."""
    _require_class(teacher_id, class_id)
    key = str((payload or {}).get("action_key") or "").strip()
    status = (payload or {}).get("status")
    if not key or len(key) > _MAX_KEY or status not in ("done", "todo"):
        raise ValueError("action_key and status (done|todo) are required")
    done_at = (str(payload.get("done_at") or "")[:10] or None) if status == "done" else None
    db = get_db()
    row = (
        db.query(TeacherActionStatus)
        .filter(TeacherActionStatus.class_id == class_id, TeacherActionStatus.action_key == key)
        .first()
    )
    if row is None:
        row = TeacherActionStatus(class_id=class_id, action_key=key)
        db.add(row)
    row.teacher_id = teacher_id
    row.quiz_id = str(payload.get("quiz_id") or "")[:64] or None
    row.status = status
    row.done_at = done_at
    db.commit()
    return {"class_id": str(class_id), "quiz_id": row.quiz_id, "action_key": key, "status": status,
            "done_at": done_at}


_AI_SYSTEM = (
    "You are an experienced mathematics teacher trainer in Pakistan (Matric / Class 9). Give short, "
    "practical classroom advice a busy teacher can use tomorrow. Use only the data given; do not invent "
    "student results."
)
_AI_SHAPE = ('{"topics":[{"topic":"","why_students_struggle":"","how_to_teach_it":"","worked_example":"",'
             '"practice_questions":["","",""]}],"misconceptions":[{"question_no":0,"what_students_think":"",'
             '"how_to_correct_it":""}],"general_tip":""}')


def ai_suggestions(class_id: int, teacher_id: int, context: dict, language: str = "en") -> dict:
    """Topic-specific teaching ideas for one quiz, from the engine's prompt context.

    ``context`` is ``TeacherAnalytics.aiSuggestionPrompt(...).context`` built in the browser from
    this class's own data; it is used only as data inside the prompt.
    """
    from app.utils.groq_rate_limit import invoke_with_groq_rate_limit
    from app.utils.llm_factory import get_chat_model

    _require_class(teacher_id, class_id)
    if not isinstance(context, dict):
        raise ValueError("context is required")
    data = json.dumps(context, ensure_ascii=False)
    if len(data) > 40000:
        raise ValueError("context is too large")
    lang = "Urdu (keep maths terms and formulas in English)" if language == "ur" else "English"
    user = (f"Quiz results for one class are below as JSON. Reply in {lang} as JSON with this shape:\n{_AI_SHAPE}\n"
            "Keep each text under 60 words. Use LaTeX between $ signs for maths. Reply with the JSON only.\n\n"
            f"DATA:\n{data}")
    # Generous max_tokens: reasoning models spend part of it before the answer; length is set by the prompt.
    llm = get_chat_model(temperature=0.3, max_tokens=4096)
    reply = invoke_with_groq_rate_limit(
        lambda: llm.invoke([("system", _AI_SYSTEM), ("user", user)]),
        description="teacher insights ai suggestions",
    )
    text = getattr(reply, "content", reply)
    if isinstance(text, list):
        text = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in text)
    text = str(text or "").strip()
    start, end = text.find("{"), text.rfind("}")
    try:
        out = json.loads(text[start:end + 1]) if start >= 0 and end > start else {}
    except ValueError:
        out = {}
    if not isinstance(out, dict) or not (out.get("topics") or out.get("misconceptions") or out.get("general_tip")):
        raise RuntimeError("The AI did not return suggestions. Please try again.")
    return out
