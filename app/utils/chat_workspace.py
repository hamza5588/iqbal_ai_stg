"""
The chat workspace: the objects one RAG chat has produced, so that any later message can refer
to them ("it", "this answer", "the first lesson", "undo that") without the model guessing.

Objects
- Lessons (L1, L2, ...): every lesson made in the chat, each with its version history. One of
  them is *active*: its current version is mirrored into rag_threads.last_lesson_text, which the
  lesson tools (update/finalize) and My Lessons already read. Switching lessons therefore only
  swaps that one column; the rest of the lesson code keeps working unchanged.
- Answers (A1, A2, ...): the assistant's earlier substantive replies. They are not stored here:
  they are numbered from the checkpointed messages by chat_answer_collection, the same numbering
  the "combine answers" feature shows the user.

The pure functions below work on a plain dict and never touch the database, so they can be
tested directly. The small `*_for_thread` wrappers at the end load and save it.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

WORKSPACE_VERSION = 1
MAX_LESSONS = int(os.getenv("RAG_WORKSPACE_MAX_LESSONS", "30"))
MAX_VERSIONS = int(os.getenv("RAG_WORKSPACE_MAX_VERSIONS", "15"))
CARD_MAX_ANSWERS = 8
_TITLE_MAX = 90


def workspace_enabled() -> bool:
    return os.getenv("RAG_CHAT_WORKSPACE_ENABLED", "true").strip().lower() in ("1", "true", "yes")


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds")


def _clip(text: str, limit: int) -> str:
    one_line = " ".join((text or "").split())
    return one_line if len(one_line) <= limit else one_line[: limit - 3].rstrip() + "..."


# --- Workspace dict --------------------------------------------------------------------

def empty_workspace() -> Dict[str, Any]:
    return {"v": WORKSPACE_VERSION, "lessons": [], "active": None, "focus": None, "seq": 0}


def parse_workspace(raw: Any) -> Dict[str, Any]:
    """A valid workspace from stored JSON; anything malformed becomes an empty one."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return empty_workspace()
    if not isinstance(data, dict) or not isinstance(data.get("lessons"), list):
        return empty_workspace()
    ws = empty_workspace()
    lessons = []
    for item in data["lessons"]:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        versions = [
            v for v in (item.get("versions") or [])
            if isinstance(v, dict) and isinstance(v.get("text"), str)
        ]
        if not versions:
            continue
        head = item.get("head")
        if not isinstance(head, int) or not 0 <= head < len(versions):
            head = len(versions) - 1
        lessons.append({
            "id": item["id"],
            "title": str(item.get("title") or ""),
            "status": "saved" if item.get("status") == "saved" else "draft",
            "source": item.get("source") if isinstance(item.get("source"), dict) else None,
            "versions": versions,
            "head": head,
            "created_at": str(item.get("created_at") or ""),
        })
    ws["lessons"] = lessons
    ids = {lesson["id"] for lesson in lessons}
    ws["active"] = data.get("active") if data.get("active") in ids else None
    focus = data.get("focus")
    if isinstance(focus, dict) and focus.get("kind") in ("lesson", "answer"):
        ws["focus"] = {"kind": focus["kind"], "id": focus.get("id")}
    seq = data.get("seq")
    numbers = [int(m.group(1)) for m in (re.fullmatch(r"L(\d+)", i) for i in ids) if m]
    ws["seq"] = max([seq if isinstance(seq, int) else 0] + numbers)
    return ws


def dump_workspace(ws: Dict[str, Any]) -> str:
    return json.dumps(ws, ensure_ascii=False)


# --- Lessons ---------------------------------------------------------------------------

def lesson_by_id(ws: Dict[str, Any], lesson_id: Optional[str]) -> Optional[Dict[str, Any]]:
    for lesson in ws.get("lessons") or []:
        if lesson["id"] == lesson_id:
            return lesson
    return None


def active_lesson(ws: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return lesson_by_id(ws, ws.get("active"))


def lesson_text(lesson: Optional[Dict[str, Any]]) -> str:
    if not lesson:
        return ""
    return lesson["versions"][lesson["head"]]["text"]


_ORDINALS = {
    "first": 1, "1st": 1, "pehla": 1, "pehle": 1, "pehli": 1,
    "second": 2, "2nd": 2, "dusra": 2, "doosra": 2, "dusre": 2, "doosre": 2,
    "third": 3, "3rd": 3, "teesra": 3, "tisra": 3,
}


def resolve_lesson_ref(ws: Dict[str, Any], ref: Optional[str]) -> Optional[Dict[str, Any]]:
    """The lesson a router reference names: "L2", "2", "lesson 2", "first", or part of a title."""
    lessons = ws.get("lessons") or []
    if not ref or not lessons:
        return None
    text = str(ref).strip().lower()
    match = re.fullmatch(r"(?:l|lesson\s*)?(\d+)", text)
    if match:
        return lesson_by_id(ws, f"L{int(match.group(1))}")
    if text in ("active", "current", "this", "it", "the lesson"):
        return active_lesson(ws)
    if text in ("last", "latest", "newest", "akhri", "aakhri"):
        return lessons[-1]
    for word, number in _ORDINALS.items():
        if re.search(rf"\b{word}\b", text):
            return lessons[number - 1] if number <= len(lessons) else None
    words = [w for w in re.findall(r"[^\W_]{3,}", text) if w not in ("lesson", "the", "wala", "wali")]
    best, best_score = None, 0
    for lesson in lessons:
        title = (lesson.get("title") or "").lower()
        score = sum(1 for w in words if w in title)
        if score > best_score:
            best, best_score = lesson, score
    return best


def _new_lesson_id(ws: Dict[str, Any]) -> str:
    ws["seq"] = int(ws.get("seq") or 0) + 1
    return f"L{ws['seq']}"


def add_lesson(
    ws: Dict[str, Any], text: str, title: str = "", *, source: Optional[dict] = None,
    status: str = "draft",
) -> Dict[str, Any]:
    lesson = {
        "id": _new_lesson_id(ws),
        "title": _clip(title or _title_from_text(text), _TITLE_MAX),
        "status": "saved" if status == "saved" else "draft",
        "source": source if isinstance(source, dict) else None,
        "versions": [{"text": text, "at": _now(), "note": "created"}],
        "head": 0,
        "created_at": _now(),
    }
    ws.setdefault("lessons", []).append(lesson)
    if len(ws["lessons"]) > MAX_LESSONS:
        # Drop the oldest lessons that are not active; their saved copies live in My Lessons.
        keep = [l for l in ws["lessons"] if l["id"] in (ws.get("active"), lesson["id"])]
        rest = [l for l in ws["lessons"] if l not in keep]
        ws["lessons"] = sorted(rest[-(MAX_LESSONS - len(keep)):] + keep, key=_lesson_order)
    ws["active"] = lesson["id"]
    ws["focus"] = {"kind": "lesson", "id": lesson["id"]}
    return lesson


def _lesson_order(lesson: Dict[str, Any]) -> int:
    match = re.fullmatch(r"L(\d+)", lesson.get("id") or "")
    return int(match.group(1)) if match else 0


def add_version(lesson: Dict[str, Any], text: str, note: str = "edited") -> bool:
    """Make `text` the lesson's current version. Versions after an undo are dropped (like an
    editor). Returns False when the text is unchanged."""
    if text == lesson_text(lesson):
        return False
    versions = lesson["versions"][: lesson["head"] + 1]
    versions.append({"text": text, "at": _now(), "note": note})
    if len(versions) > MAX_VERSIONS:
        versions = versions[-MAX_VERSIONS:]
    lesson["versions"] = versions
    lesson["head"] = len(versions) - 1
    return True


_SECTION_HEADING_RE = re.compile(r"(?m)^(?=#{1,6}\s)")


def _sections(text: str) -> List[str]:
    return [part.strip() for part in _SECTION_HEADING_RE.split(text or "") if part.strip()]


def changed_sections(old: str, new: str) -> List[str]:
    """The sections (split at markdown headings) of `new` that are not in `old` word for word."""
    before = {" ".join(part.split()) for part in _sections(old)}
    return [part for part in _sections(new) if " ".join(part.split()) not in before]


def edit_summary(ws: Dict[str, Any], max_share: float = 0.6) -> Optional[str]:
    """What the latest edit of the active lesson changed, for the chat reply.

    None when there is no earlier version or the edit rewrote most of the lesson (then the
    whole lesson is the clearer reply).
    """
    lesson = active_lesson(ws)
    if lesson is None or lesson.get("head", 0) < 1:
        return None
    new = lesson_text(lesson)
    old = lesson["versions"][lesson["head"] - 1]["text"]
    changed = changed_sections(old, new)
    if not changed or sum(len(part) for part in changed) > max_share * len(new):
        return None
    version, total = lesson["head"] + 1, len(lesson["versions"])
    return (
        f"Updated lesson {lesson['id']} \"{lesson.get('title') or 'Lesson'}\" "
        f"(now version {version} of {total}). "
        f"{'This part was' if len(changed) == 1 else 'These parts were'} added or changed; "
        "the rest of the lesson is the same. Say \"undo\" to go back, or \"show the full lesson\" to see all of it.\n\n"
        + "\n\n".join(changed)
    )


def _title_from_text(text: str) -> str:
    for line in (text or "").splitlines():
        line = re.sub(r"^[#*\s>-]+|[*#\s]+$", "", line).strip()
        line = re.sub(r"^(lesson|lecture)\s*(plan)?\s*[:\-–]\s*", "", line, flags=re.IGNORECASE)
        if len(line) >= 3:
            return line
    return "Lesson"


def record_lesson_write(
    ws: Dict[str, Any], text: str, title: str = "", *, new_lesson: bool,
    source: Optional[dict] = None,
) -> Dict[str, Any]:
    """Record content the lesson tools just stored as the active lesson.

    new_lesson=True opens a new lesson (a lesson_generation turn); otherwise the active
    lesson gets a new version (an edit). With no active lesson an edit also opens one.
    """
    current = active_lesson(ws)
    if new_lesson or current is None:
        return add_lesson(ws, text, title, source=source)
    add_version(current, text)
    if title:
        current["title"] = _clip(title, _TITLE_MAX)
    # Status follows rag_threads.lesson_finalized, which an edit deliberately leaves as it is
    # (an edit of a saved lesson keeps its My Lessons row in sync).
    ws["focus"] = {"kind": "lesson", "id": current["id"]}
    return current


def sync_with_thread(
    ws: Dict[str, Any], thread_text: str, thread_title: str = "", finalized: bool = False,
) -> bool:
    """Bring the workspace in line with rag_threads, which other code also writes (lessons made
    before this feature, My Lessons edits). Returns True if the workspace changed."""
    thread_text = (thread_text or "").strip()
    if not thread_text:
        return False
    current = active_lesson(ws)
    if current is None:
        for lesson in ws.get("lessons") or []:
            if lesson_text(lesson).strip() == thread_text:
                ws["active"] = lesson["id"]
                return True
        add_lesson(ws, thread_text, thread_title, status="saved" if finalized else "draft")
        return True
    changed = False
    if lesson_text(current).strip() != thread_text:
        add_version(current, thread_text, note="synced")
        changed = True
    status = "saved" if finalized else current["status"]
    if status != current["status"]:
        current["status"] = status
        changed = True
    return changed


def step_version(ws: Dict[str, Any], lesson_id: Optional[str], step: int) -> Tuple[Optional[Dict[str, Any]], str]:
    """Undo (step=-1) or redo (step=+1) on a lesson. Returns (lesson, outcome) where outcome is
    "ok", "no_lesson", "at_oldest" or "at_newest"."""
    lesson = lesson_by_id(ws, lesson_id) if lesson_id else active_lesson(ws)
    if lesson is None:
        return None, "no_lesson"
    target = lesson["head"] + step
    if target < 0:
        return lesson, "at_oldest"
    if target >= len(lesson["versions"]):
        return lesson, "at_newest"
    lesson["head"] = target
    ws["active"] = lesson["id"]
    ws["focus"] = {"kind": "lesson", "id": lesson["id"]}
    return lesson, "ok"


def mark_saved(ws: Dict[str, Any], lesson_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    lesson = lesson_by_id(ws, lesson_id) if lesson_id else active_lesson(ws)
    if lesson is not None:
        lesson["status"] = "saved"
    return lesson


def set_focus(ws: Dict[str, Any], kind: str, ident: Any) -> None:
    if kind in ("lesson", "answer"):
        ws["focus"] = {"kind": kind, "id": ident}


# --- Answers ---------------------------------------------------------------------------

_CITED_PAGES_RE = re.compile(
    r"\(\s*Source:\s*pp?\.\s*([0-9][0-9,\s\-–and&]*)\)|\bpp?\.\s*([0-9]{1,5}(?:\s*[-–]\s*[0-9]{1,5})?)",
    re.IGNORECASE,
)


def cited_pages(text: str, limit: int = 12) -> List[int]:
    """Page numbers an answer cites, e.g. "(Source: p. 12)", "(Source: pp. 451-452)", "p.416"."""
    pages: List[int] = []
    for match in _CITED_PAGES_RE.finditer(text or ""):
        chunk = match.group(1) or match.group(2) or ""
        for part in re.split(r"[,&]|\band\b", chunk):
            bounds = [int(n) for n in re.findall(r"\d+", part)][:2]
            if not bounds:
                continue
            start, end = bounds[0], bounds[-1]
            if end < start or end - start > 20:
                end = start
            for page in range(start, end + 1):
                if page not in pages:
                    pages.append(page)
    return sorted(pages)[:limit]


def answer_summaries(answers: Sequence[Any]) -> List[Dict[str, Any]]:
    """Card-ready view of numbered answers (objects with number/title/text)."""
    out = []
    for answer in answers or ():
        text = getattr(answer, "text", "") or ""
        out.append({
            "n": int(getattr(answer, "number", 0) or 0),
            "title": _clip(getattr(answer, "title", "") or "", 70),
            "pages": cited_pages(text, limit=6),
            "chars": len(text),
        })
    return out


def find_answers(answers: Sequence[Any], numbers: Iterable[int]) -> List[Any]:
    wanted = [int(n) for n in numbers or () if isinstance(n, int) or str(n).isdigit()]
    by_number = {int(getattr(a, "number", 0) or 0): a for a in answers or ()}
    return [by_number[n] for n in wanted if n in by_number]


_DEICTIC_RE = re.compile(
    r"\b(this|it|that|isko|iska|iski|ise|isse|is\s+(?:ka|ki|ko|se|mein|me)|yeh|ye|usko|uska)\b",
    re.IGNORECASE,
)
_EXPLICIT_ANSWER_RE = re.compile(
    r"\b(answer|answers|jawab|reply|replies|above|upar|previous|pichl[aei]|A\d+)\b", re.IGNORECASE
)


def lesson_focus_correction(
    message: str,
    *,
    target: Optional[str],
    referenced_answers: Sequence[int],
    lesson_in_focus: bool,
    active_lesson_id: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Fix "make a quiz from this" right after a lesson: "this" is the lesson, not an old answer.

    The router sometimes still picks the newest answer. When the previous turn wrote the active
    lesson, the message only points ("this", "isko") and names no answer, point it at the lesson.
    Returns the router fields to change, or None.
    """
    if not (lesson_in_focus and active_lesson_id and target == "prior_answer"):
        return None
    text = message or ""
    if not _DEICTIC_RE.search(text) or _EXPLICIT_ANSWER_RE.search(text):
        return None
    return {"target": "lesson", "referenced_lesson": active_lesson_id, "referenced_answers": []}


# --- Card ------------------------------------------------------------------------------

def build_card(
    ws: Dict[str, Any],
    answers: Sequence[Dict[str, Any]],
    *,
    document: str = "",
    num_pages: Optional[int] = None,
) -> str:
    """A short plain-text list of what exists in the chat, with ids, for the router and model."""
    lines: List[str] = []
    if document:
        pages = f", {num_pages} pages" if num_pages else ""
        lines.append(f"Document: {document}{pages}")
    lessons = ws.get("lessons") or []
    if lessons:
        parts = []
        for lesson in lessons[-10:]:
            mark = " <- active" if lesson["id"] == ws.get("active") else ""
            parts.append(
                f'{lesson["id"]} "{lesson["title"]}" (version {lesson["head"] + 1} of '
                f'{len(lesson["versions"])}, {lesson["status"]}){mark}'
            )
        lines.append("Lessons: " + "; ".join(parts))
    else:
        lines.append("Lessons: none yet")
    shown = list(answers or [])[-CARD_MAX_ANSWERS:]
    focus = ws.get("focus") if isinstance(ws.get("focus"), dict) else {}
    if shown:
        parts = []
        for index, answer in enumerate(shown):
            pages = answer.get("pages") or []
            page_note = f" (cites p. {', '.join(str(p) for p in pages)})" if pages else ""
            # Marked only while it is what the teacher is looking at: after a lesson reply the
            # newest answer is no longer "the last thing said".
            is_last = index == len(shown) - 1
            last = (
                " <- last answer" if is_last and focus.get("kind") != "lesson"
                else " (newest answer)" if is_last else ""
            )
            parts.append(f'A{answer["n"]} "{answer["title"]}"{page_note}{last}')
        lines.append("Earlier answers (oldest first): " + "; ".join(parts))
    else:
        lines.append("Earlier answers: none yet")
    if focus.get("id") is not None and focus.get("kind") in ("lesson", "answer"):
        ident = focus["id"] if focus["kind"] == "lesson" else f"A{focus['id']}"
        lines.append(f"Currently discussed: {ident}")
    return "\n".join(lines)


# --- Database --------------------------------------------------------------------------

def _db():
    from app.utils.db import get_db

    return get_db()


def load_for_thread(thread_id: str, *, sync: bool = True) -> Dict[str, Any]:
    """The thread's workspace, synced with rag_threads unless sync=False. Never raises."""
    try:
        from app.models.database_models import RAGChatWorkspace, RAGThread

        db = _db()
        row = db.query(RAGChatWorkspace).filter_by(thread_id=str(thread_id)).first()
        ws = parse_workspace(row.data) if row is not None else empty_workspace()
        if not sync:
            return ws
        thread = db.query(RAGThread).filter_by(thread_id=str(thread_id)).first()
        if thread is not None and sync_with_thread(
            ws,
            getattr(thread, "last_lesson_text", "") or "",
            getattr(thread, "lesson_title", "") or "",
            bool(getattr(thread, "lesson_finalized", False)),
        ):
            save_for_thread(thread_id, ws)
        return ws
    except Exception as ex:
        logger.warning("chat workspace load failed for thread_id=%s: %s", thread_id, ex)
        try:
            _db().rollback()
        except Exception:
            pass
        return empty_workspace()


def save_for_thread(thread_id: str, ws: Dict[str, Any]) -> bool:
    try:
        from app.models.database_models import RAGChatWorkspace

        db = _db()
        row = db.query(RAGChatWorkspace).filter_by(thread_id=str(thread_id)).first()
        if row is None:
            row = RAGChatWorkspace(thread_id=str(thread_id), data=dump_workspace(ws))
            db.add(row)
        else:
            row.data = dump_workspace(ws)
            row.updated_at = datetime.utcnow()
        db.commit()
        return True
    except Exception as ex:
        logger.warning("chat workspace save failed for thread_id=%s: %s", thread_id, ex)
        try:
            _db().rollback()
        except Exception:
            pass
        return False


def delete_for_thread(thread_id: str) -> None:
    try:
        from app.models.database_models import RAGChatWorkspace

        db = _db()
        db.query(RAGChatWorkspace).filter_by(thread_id=str(thread_id)).delete()
        db.commit()
    except Exception as ex:
        logger.warning("chat workspace delete failed for thread_id=%s: %s", thread_id, ex)


def mirror_active_to_thread(thread_id: str, ws: Dict[str, Any]) -> bool:
    """Write the active lesson's current version into rag_threads (what the lesson tools read)."""
    lesson = active_lesson(ws)
    try:
        from app.models.database_models import RAGThread

        db = _db()
        thread = db.query(RAGThread).filter_by(thread_id=str(thread_id)).first()
        if thread is None:
            return False
        thread.last_lesson_text = lesson_text(lesson) if lesson else None
        thread.lesson_title = (lesson or {}).get("title") or None
        thread.lesson_finalized = bool(lesson and lesson["status"] == "saved")
        db.commit()
        return True
    except Exception as ex:
        logger.warning("chat workspace mirror failed for thread_id=%s: %s", thread_id, ex)
        try:
            _db().rollback()
        except Exception:
            pass
        return False


def activate_lesson_for_thread(thread_id: str, ref: Optional[str]) -> Optional[Dict[str, Any]]:
    """Make the referenced lesson the active one (rag_threads mirrors it). None if not found."""
    ws = load_for_thread(thread_id)
    lesson = resolve_lesson_ref(ws, ref) if ref else None
    if lesson is None:
        lesson = active_lesson(ws)
        if lesson is None and ws.get("lessons"):
            lesson = ws["lessons"][-1]
    if lesson is None:
        return None
    changed = ws.get("active") != lesson["id"]
    ws["active"] = lesson["id"]
    ws["focus"] = {"kind": "lesson", "id": lesson["id"]}
    save_for_thread(thread_id, ws)
    if changed:
        mirror_active_to_thread(thread_id, ws)
    return lesson


def step_version_for_thread(thread_id: str, ref: Optional[str], step: int) -> Tuple[Optional[Dict[str, Any]], str]:
    ws = load_for_thread(thread_id)
    target = resolve_lesson_ref(ws, ref) if ref else None
    lesson, outcome = step_version(ws, target["id"] if target else None, step)
    if outcome == "ok":
        save_for_thread(thread_id, ws)
        mirror_active_to_thread(thread_id, ws)
    return lesson, outcome
