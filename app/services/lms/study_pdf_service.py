"""Study PDFs per grade: the material Learning Chat and AI Guided Practice teach from.

Each grade has one "study set": a question-less, published ``Assessment`` row of type
``diagnostic`` that only holds the PDFs. The type name is historical (the PDFs used to be
attached to the grade's diagnostic test, which no longer exists); reusing the row keeps the PDFs,
question bank and practice topics schools already uploaded working without a data migration.
Students can never open it as a test: ``attempt_service.start_attempt`` only accepts quizzes.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Callable, List, Optional

from app.models.lms_models import Assessment, DiagnosticTargetPdf
from app.services.lms import assessment_service, class_service
from app.services.lms.exceptions import LMSNotFoundError, LMSValidationError
from app.utils.db import get_db

logger = logging.getLogger(__name__)

Progress = Callable[[int, str], None]


# -- lookup -----------------------------------------------------------------------


def _published_sets():
    return (
        get_db()
        .query(Assessment)
        .filter(Assessment.assessment_type == "diagnostic", Assessment.status == "published")
        .order_by(Assessment.updated_at.desc(), Assessment.id.desc())
    )


def study_set_for_grade(grade_level: Optional[str]) -> Optional[Assessment]:
    """The study set of a grade. With no grade to go on, one is offered only while a single set
    exists: "the newest" would hand the student another grade's material."""
    grade = class_service.normalize_grade(grade_level) if grade_level else None
    if grade:
        return _published_sets().filter(Assessment.grade_level == grade).first()
    found = _published_sets().limit(2).all()
    return found[0] if len(found) == 1 else None


def study_set_for_student(student_id: int) -> Optional[Assessment]:
    return study_set_for_grade(class_service.get_student_study_grade(student_id))


def list_study_sets() -> List[dict]:
    """One entry per grade that has PDFs, lowest grade first."""
    sets, seen = [], set()
    for row in _published_sets():
        if row.grade_level in seen:
            continue  # only the newest set of a grade reaches students
        seen.add(row.grade_level)
        pdfs = assessment_service.list_target_pdfs(row.id)
        if pdfs:
            sets.append({"assessment_id": row.id, "grade_level": row.grade_level, "pdfs": pdfs})
    return sorted(sets, key=lambda s: (int(s["grade_level"]) if str(s["grade_level"]).isdigit() else 99))


def _set_of_pdf(pdf_id: int) -> tuple[Assessment, dict]:
    row = get_db().query(DiagnosticTargetPdf).filter(DiagnosticTargetPdf.id == pdf_id).first()
    if not row:
        raise LMSNotFoundError("Study PDF not found")
    entry = {"id": row.id, "rag_thread_id": row.rag_thread_id, "sort_order": row.sort_order}
    return assessment_service.get_assessment(row.assessment_id), entry


# -- changes ----------------------------------------------------------------------


def _check_file(filename: str, file_bytes: bytes) -> None:
    from app.services.quiz.assessment_doc_validation import assert_supported_assessment_file

    if not file_bytes:
        raise LMSValidationError(f'"{filename}" is empty.')
    assert_supported_assessment_file(filename, file_bytes, label="Study PDF")


def _ingest(user_id: int, file_bytes: bytes, filename: str, progress: Optional[Progress] = None) -> str:
    """Index the PDF for retrieval; returns its RAG thread id."""
    from app.utils.rag_service import extract_and_store_headings_for_thread, ingest_pdf

    thread_id = f"user_{user_id}_lms_{int(datetime.utcnow().timestamp())}_{uuid.uuid4().hex[:8]}"
    callback = None
    if progress:
        def callback(step, percent, message):  # noqa: ARG001 - signature set by ingest_pdf
            progress(int(max(0, min(100, percent)) * 0.7), message or f"Reading {filename}...")
    ingest_pdf(
        file_bytes=file_bytes, thread_id=thread_id, filename=filename, user_id=user_id, progress_callback=callback
    )
    if progress:
        progress(75, f"Finding the topics in {filename}...")
    try:
        extract_and_store_headings_for_thread(
            thread_id=thread_id, user_id=user_id, max_wait_seconds=45, poll_interval_seconds=2.0
        )
    except Exception as exc:  # noqa: BLE001 - Learning Chat still works from the text
        logger.warning("Study PDF heading extraction failed: %s", exc)
    return thread_id


def _import_bank(study_set: Assessment, user_id: int, file_bytes: bytes, filename: str) -> None:
    """Questions printed in the PDF go to the question bank, where the admin approves them."""
    from app.services.lms.target_bank_service import import_target_bank_safely

    import_target_bank_safely(
        file_bytes, filename, study_set.grade_level or "", assessment_id=study_set.id, user_id=user_id
    )


def add_study_pdf(
    grade_level: str, user_id: int, file_bytes: bytes, filename: str, progress: Optional[Progress] = None
) -> dict:
    """Add one PDF to a grade's study set, creating the set on the first upload."""
    from app.services.lms import ai_guided_practice_service

    grade = class_service.normalize_grade(grade_level)
    if not grade:
        raise LMSValidationError("Choose a grade.")
    filename = (filename or "").strip() or "study.pdf"
    _check_file(filename, file_bytes)

    def current() -> Optional[Assessment]:
        found = study_set_for_grade(grade)
        if found and filename.lower() in {
            (p.get("original_filename") or "").strip().lower() for p in assessment_service.list_target_pdfs(found.id)
        }:
            raise LMSValidationError(f'"{filename}" is already added to Grade {grade}.')
        return found

    current()  # refuse a duplicate before the slow part
    thread_id = _ingest(user_id, file_bytes, filename, progress)
    study_set = current()
    if study_set is None:
        study_set = Assessment(
            title=f"Study PDFs - Grade {grade}", assessment_type="diagnostic", creation_mode="manual",
            created_by=user_id, grade_level=grade, status="published",
        )
        get_db().add(study_set)
        get_db().commit()
    entry = assessment_service.add_target_pdf(study_set.id, thread_id, filename)
    if progress:
        progress(85, f"Looking for practice questions in {filename}...")
    _import_bank(study_set, user_id, file_bytes, filename)
    ai_guided_practice_service.on_target_pdf_attached(
        thread_id, assessment_id=study_set.id, grade_level=grade, filename=filename, owner_id=user_id,
        pdf_bytes=file_bytes,
    )
    return {"assessment_id": study_set.id, "pdf_id": entry.id, "filename": filename}


def replace_study_pdf(pdf_id: int, user_id: int, file_bytes: bytes, filename: str) -> dict:
    """Swap one PDF without a gap for students: the old one stays until the new one is ready."""
    from app.services.lms import ai_guided_practice_service

    study_set, old = _set_of_pdf(pdf_id)
    filename = (filename or "").strip() or "study.pdf"
    _check_file(filename, file_bytes)
    old_version = ai_guided_practice_service.version_for_thread(old["rag_thread_id"])
    thread_id = _ingest(user_id, file_bytes, filename)
    version = ai_guided_practice_service.register_version(
        thread_id, assessment_id=study_set.id, grade_level=study_set.grade_level or "", filename=filename,
        owner_id=user_id, pdf_bytes=file_bytes, replaces_version_id=old_version.id if old_version else None,
    )
    version = ai_guided_practice_service.process_version(version.id)
    if version.status != "ready":
        raise LMSValidationError(
            f'"{filename}" could not be processed ({version.error_message or "unknown error"}). '
            "The current PDF is still active."
        )
    # One transaction that claims the old row first, so two admins replacing the same PDF at
    # once cannot both attach theirs.
    db = get_db()
    claimed = (
        db.query(DiagnosticTargetPdf).filter(DiagnosticTargetPdf.id == pdf_id).delete(synchronize_session=False)
    )
    if claimed != 1:
        db.rollback()
        raise LMSValidationError("This PDF was already replaced or removed by someone else. Refresh and try again.")
    entry = DiagnosticTargetPdf(
        assessment_id=study_set.id, rag_thread_id=thread_id, original_filename=filename,
        sort_order=old["sort_order"] or 0,
    )
    db.add(entry)
    db.commit()
    first = assessment_service.list_target_pdfs(study_set.id)[0]
    assessment_service.link_target_pdf(study_set.id, first["rag_thread_id"], first.get("original_filename"))
    _import_bank(study_set, user_id, file_bytes, filename)
    return {"assessment_id": study_set.id, "pdf_id": entry.id, "filename": filename}


def remove_study_pdf(pdf_id: int) -> dict:
    study_set, _ = _set_of_pdf(pdf_id)
    assessment_service.remove_target_pdf(study_set.id, pdf_id)
    return {"assessment_id": study_set.id, "remaining": len(assessment_service.list_target_pdfs(study_set.id))}
