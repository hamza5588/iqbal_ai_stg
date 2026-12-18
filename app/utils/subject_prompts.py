"""
Subject-scoped admin system prompts.

Admins keep one set of system prompts per subject (same vocabulary as the teacher's lesson
Subject select): the RAG chat bodies (with PDF / no PDF) and an optional AI Guided Practice
tutor prompt. They live in ``system_settings`` under ``<base_key>__<Subject>``.

Fallback for a subject with no saved prompt (per field):
    1. ``<base_key>__<Subject>``
    2. ``<base_key>__Math``        Mathematics is the reference subject
    3. ``<base_key>``              legacy global row (pre-subject prompts, = Mathematics)
    4. nothing -> the caller uses its built-in code default

The legacy global rows are copied to Mathematics once (``migrate_global_prompts_to_math``) and
are kept in step with Mathematics on every admin save/reset, so rolling back to the old code
still finds the current Mathematics prompt.

Which subject an action uses is stored per object in ``content_subjects``: the RAG chat thread
(set from the lesson Subject select at upload, or by a chat request) and the quiz (assessment).
Any failure reading it means "no subject", i.e. the Mathematics prompt - today's behaviour.
"""
import logging
from typing import Dict, List, Optional, Tuple

from app.models.database_models import ContentSubject, SystemSettings

logger = logging.getLogger(__name__)

# (value, label) - values match the lesson Subject select (#lessonSubject).
SUBJECTS: List[Tuple[str, str]] = [
    ("General", "General"),
    ("Math", "Mathematics"),
    ("Science", "Science"),
    ("English", "English"),
    ("History", "History"),
    ("Biology", "Biology"),
    ("Chemistry", "Chemistry"),
    ("Physics", "Physics"),
]
FALLBACK_SUBJECT = "Math"

RAG_WITH_PDF_KEY = "rag_chat_system_body_with_pdf"
RAG_NO_PDF_KEY = "rag_chat_system_body_no_pdf"
AIGP_TUTOR_KEY = "aigp_tutor_system_body"
# Base keys that had a global (subject-less) admin value before subjects existed.
LEGACY_GLOBAL_KEYS = (RAG_WITH_PDF_KEY, RAG_NO_PDF_KEY)

KIND_RAG_THREAD = "rag_thread"
KIND_ASSESSMENT = "assessment"

_ALIASES: Dict[str, str] = {v.lower(): v for v, _ in SUBJECTS}
_ALIASES.update({label.lower(): v for v, label in SUBJECTS})
_ALIASES.update({"maths": "Math", "mathematic": "Math"})


def normalize_subject(value) -> Optional[str]:
    """Canonical subject value ("Mathematics"/"math" -> "Math"); None if unknown or empty."""
    if value is None:
        return None
    return _ALIASES.get(str(value).strip().lower())


def subject_label(subject: Optional[str]) -> str:
    return dict(SUBJECTS).get(subject or "", subject or "")


def subject_key(base_key: str, subject: str) -> str:
    return f"{base_key}__{subject}"


def _setting_text(db, key: str) -> Optional[str]:
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    if row and row.value and str(row.value).strip():
        return str(row.value)
    return None


def resolve_subject_setting(db, base_key: str, subject: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """
    Admin text for ``base_key`` and ``subject`` with the fallback in the module docstring.
    Returns (text, source); source is "subject", "math_fallback", "legacy_global" or None.
    """
    subj = normalize_subject(subject) or FALLBACK_SUBJECT
    text = _setting_text(db, subject_key(base_key, subj))
    if text:
        return text, "subject"
    if subj != FALLBACK_SUBJECT:
        text = _setting_text(db, subject_key(base_key, FALLBACK_SUBJECT))
        if text:
            return text, "math_fallback"
    if base_key in LEGACY_GLOBAL_KEYS:
        text = _setting_text(db, base_key)
        if text:
            return text, "legacy_global"
    return None, None


def migrate_global_prompts_to_math(db) -> int:
    """Copy legacy global RAG prompts to Mathematics if Mathematics has none. Idempotent."""
    copied = 0
    for base_key in LEGACY_GLOBAL_KEYS:
        legacy = db.query(SystemSettings).filter(SystemSettings.key == base_key).first()
        if not legacy or not (legacy.value or "").strip():
            continue
        math_key = subject_key(base_key, FALLBACK_SUBJECT)
        if db.query(SystemSettings).filter(SystemSettings.key == math_key).first():
            continue
        db.add(SystemSettings(
            key=math_key,
            value=legacy.value,
            description=(legacy.description or "") + " [Mathematics; migrated from global]",
            updated_by=legacy.updated_by,
        ))
        copied += 1
    if copied:
        db.commit()
        logger.info("Subject prompts: copied %d global RAG prompt(s) to Mathematics", copied)
    return copied


# --- Subject of a chat thread / quiz ------------------------------------------------------

def _db():  # also used by the AIGP tutor lookup
    from app.utils import db as db_module  # looked up at call time (tests patch get_db)
    return db_module.get_db()


def get_content_subject(kind: str, ref) -> Optional[str]:
    """Stored subject of a thread/quiz, or None. Never raises (a savepoint isolates failures)."""
    if ref is None or str(ref).strip() == "":
        return None
    try:
        db = _db()
        with db.begin_nested():
            row = (
                db.query(ContentSubject)
                .filter(ContentSubject.kind == kind, ContentSubject.ref == str(ref))
                .first()
            )
            return normalize_subject(row.subject) if row else None
    except Exception as e:  # noqa: BLE001 - e.g. table not created yet: use the fallback prompt
        logger.warning("Could not read subject for %s %s: %s", kind, ref, e)
        return None


def set_content_subject(kind: str, ref, subject) -> Optional[str]:
    """Store the subject of a thread/quiz. Returns the canonical subject saved, or None."""
    subj = normalize_subject(subject)
    if not subj or ref is None or str(ref).strip() == "":
        return None
    try:
        db = _db()
        with db.begin_nested():
            row = (
                db.query(ContentSubject)
                .filter(ContentSubject.kind == kind, ContentSubject.ref == str(ref))
                .first()
            )
            if row:
                if row.subject == subj:
                    return subj
                row.subject = subj
            else:
                db.add(ContentSubject(kind=kind, ref=str(ref), subject=subj))
        db.commit()
        return subj
    except Exception as e:  # noqa: BLE001 - never block an upload/chat/quiz on this
        logger.warning("Could not save subject %s for %s %s: %s", subj, kind, ref, e)
        return None


def thread_subject(thread_id) -> Optional[str]:
    return get_content_subject(KIND_RAG_THREAD, thread_id)
