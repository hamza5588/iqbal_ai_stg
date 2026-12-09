"""Teacher → Classes → Roster: time each student spent in Learning Chat and AI Guided Practice.

Read-only. Time is the per-question active dwell the student pages already record
(paused while the tab is hidden, capped at 2 h per question by the writers):

* Learning Chat: ``time_spent_seconds`` on each question of
  ``DeficiencyChatSession.questions_json`` (tracked since 2026-11-09; older
  questions carry none and add nothing - they are counted as ``untimed_questions``).
* AI Guided Practice: ``AIGPSessionItem.time_spent_seconds``.

"Last 7 days" uses the item's ``answered_at`` for AI Guided Practice and the
session's ``updated_at`` for Learning Chat (its questions carry no timestamp).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from app.models.lms_models import AIGPSession, AIGPSessionItem, AIGPTopic, DeficiencyChatSession
from app.services.lms.class_service import list_class_students, teacher_owns_class
from app.services.lms.exceptions import LMSValidationError
from app.utils.db import get_db

RECENT_LIMIT = 5
WINDOW_DAYS = 7


def _iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() if dt else None


def _empty() -> dict:
    return {"total_seconds": 0, "last7_seconds": 0, "sessions": 0, "questions": 0,
            "untimed_questions": 0, "last_active": None, "recent": []}


def _later(a: Optional[str], b: Optional[str]) -> Optional[str]:
    return max(x for x in (a, b) if x) if (a or b) else None


def _lc_topic(session: DeficiencyChatSession, questions: List[dict]) -> str:
    try:
        weak = json.loads(session.weak_topics_json or "[]")
    except (TypeError, ValueError):
        weak = []
    names = [w.get("topic_name") for w in weak if isinstance(w, dict) and w.get("topic_name")]
    if not names:
        names = [q.get("topic_name") for q in questions if q.get("topic_name")]
    seen: List[str] = []
    for n in names:
        if n not in seen:
            seen.append(n)
    return ", ".join(seen[:2]) + (f" +{len(seen) - 2}" if len(seen) > 2 else "") if seen else "Learning Chat"


def _learning_chat(db, student_ids: List[int], since: datetime) -> Dict[int, dict]:
    out: Dict[int, dict] = {}
    rows = (
        db.query(DeficiencyChatSession)
        .filter(DeficiencyChatSession.student_id.in_(student_ids or [-1]))
        .all()
    )
    # Newest activity first, so "recent" is the latest work, not the latest-created row.
    rows.sort(key=lambda r: (r.updated_at or r.created_at or datetime.min, r.id), reverse=True)
    for s in rows:
        try:
            questions = [q for q in json.loads(s.questions_json or "[]") if isinstance(q, dict)]
        except (TypeError, ValueError):
            questions = []
        answered = [q for q in questions if q.get("answered")]
        timed = [int(q.get("time_spent_seconds") or 0) for q in questions]
        seconds = sum(t for t in timed if t > 0)
        if not answered and not seconds:
            continue  # opened and left without working: not study time
        acc = out.setdefault(s.student_id, _empty())
        acc["sessions"] += 1
        acc["questions"] += len(answered)
        acc["untimed_questions"] += sum(1 for q in answered if not int(q.get("time_spent_seconds") or 0))
        acc["total_seconds"] += seconds
        active = s.updated_at or s.created_at
        if active and active >= since:
            acc["last7_seconds"] += seconds
        acc["last_active"] = _later(acc["last_active"], _iso(active))
        if len(acc["recent"]) < RECENT_LIMIT:
            acc["recent"].append({
                "title": _lc_topic(s, questions),
                "date": _iso(active),
                "questions": len(answered),
                "correct": sum(1 for q in answered if q.get("correct") is True),
                "seconds": seconds,
                "status": s.status,
            })
    return out


def _ai_guided_practice(db, student_ids: List[int], since: datetime) -> Dict[int, dict]:
    out: Dict[int, dict] = {}
    sessions = (
        db.query(AIGPSession)
        .filter(AIGPSession.student_id.in_(student_ids or [-1]))
        .all()
    )
    if not sessions:
        return out
    sessions.sort(key=lambda r: (r.last_activity_at or r.completed_at or r.created_at or datetime.min, r.id), reverse=True)
    items: Dict[int, List[AIGPSessionItem]] = {}
    for it in db.query(AIGPSessionItem).filter(AIGPSessionItem.session_id.in_([s.id for s in sessions])).all():
        items.setdefault(it.session_id, []).append(it)
    titles = {
        t.id: t.title
        for t in db.query(AIGPTopic).filter(AIGPTopic.id.in_({s.topic_id for s in sessions} or {-1})).all()
    }
    for s in sessions:
        mine = items.get(s.id, [])
        answered = [it for it in mine if it.answered_at is not None or it.selected_original_index is not None]
        seconds = sum(int(it.time_spent_seconds or 0) for it in mine)
        if not answered and not seconds:
            continue
        acc = out.setdefault(s.student_id, _empty())
        acc["sessions"] += 1
        acc["questions"] += len(answered)
        acc["untimed_questions"] += sum(1 for it in answered if not it.time_spent_seconds)
        acc["total_seconds"] += seconds
        acc["last7_seconds"] += sum(
            int(it.time_spent_seconds or 0) for it in mine
            if (it.answered_at or s.last_activity_at or s.created_at) and (it.answered_at or s.last_activity_at or s.created_at) >= since
        )
        active = s.last_activity_at or s.completed_at or s.created_at
        acc["last_active"] = _later(acc["last_active"], _iso(active))
        if len(acc["recent"]) < RECENT_LIMIT:
            acc["recent"].append({
                "title": titles.get(s.topic_id) or "AI Guided Practice",
                "date": _iso(active),
                "questions": len(answered),
                "correct": sum(1 for it in answered if it.is_correct),
                "seconds": seconds,
                "status": s.status,
            })
    return out


def get_class_study_time(class_id: int, teacher_id: int, now: Optional[datetime] = None) -> dict:
    """Per enrolled student: Learning Chat and AI Guided Practice time (totals, last 7 days, recent sessions)."""
    if not teacher_owns_class(teacher_id, class_id):
        raise LMSValidationError("Not authorized")
    db = get_db()
    student_ids = [e.student_id for e in list_class_students(class_id)]
    since = (now or datetime.utcnow()) - timedelta(days=WINDOW_DAYS)
    lc = _learning_chat(db, student_ids, since)
    aigp = _ai_guided_practice(db, student_ids, since)
    students = []
    for sid in student_ids:
        a, b = lc.get(sid, _empty()), aigp.get(sid, _empty())
        students.append({
            "student_id": sid,
            "learning_chat": a,
            "ai_guided_practice": b,
            "total_seconds": a["total_seconds"] + b["total_seconds"],
            "last7_seconds": a["last7_seconds"] + b["last7_seconds"],
            "last_active": _later(a["last_active"], b["last_active"]),
        })
    return {"class_id": class_id, "window_days": WINDOW_DAYS, "students": students,
            "tracking_note": "Learning Chat time is recorded per question since 9 Nov 2026."}
