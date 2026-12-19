from flask import Blueprint, request, jsonify, session, render_template, Response, stream_with_context, current_app, send_file, redirect, g
from app.utils.auth import login_required
from app.utils.routes import get_default_route_by_role
from app.utils.rag_service import (
    LESSON_FINALIZED_REPLY,
    begin_chat_request,
    end_chat_request,
    make_chat_step_message,
    take_chat_pending_steps,
    fail_chat_turn,
    chat_summary_break,
    get_chat_final_kind,
    save_chat_summary_to_checkpoint,
    _clear_gk_offer,
    ingest_pdf,
    chatbot,
    thread_has_document,
    thread_document_metadata,
    get_finalized_lesson,
    save_finalized_lesson,
    update_lesson_finalized_status,
    delete_thread,
    clear_thread_conversation_history,
    reset_thread_conversation,
    warmup_rag_embeddings,
    MARKDOWN_EXPORTS_DIR,
    DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF,
    RAG_SYSTEM_SETTING_KEY_WITH_PDF,
    _get_stored_rag_system_template,
    _substitute_rag_system_placeholders,
)
from app.utils.groq_rate_limit import GroqRateLimitError, GroqBusyError
from app.utils.graph_blocks import finalize_graphs
from app.utils import chat_figures
from app.utils.chat_lock import acquire_chat_lock, is_chat_locked, release_chat_lock
from app.utils.chat_response_cleaning import (
    clean_user_reply,
    strip_internal_reasoning as _strip_internal_reasoning_from_response,
    strip_lesson_finalization as _strip_lesson_finalization_from_response,
    strip_tool_names as _strip_tool_names_from_response,
)
from app.utils.db import get_db
from app.models.database_models import RAGThread, RAGPrompt, UserDocument, RAGChunk, RAGHeading
from app.services.chat_service import ChatService
from app.services.conversation_summary_service import ConversationSummaryService
from app.tasks.ingest_tasks import ingest_pdf_task, extract_headings_task
from langchain_core.messages import HumanMessage
from app.utils.chat_messages import ERROR_TEXTS, ROUTE_EMPTY_FALLBACK, get_message_kind, message_text
from app.utils.chat_reply_resolution import is_fixed_notice
import logging
import threading
from typing import Optional
import uuid
from datetime import datetime, timedelta
import os
import re
import json
import time
import base64
import tempfile
import zlib
logger = logging.getLogger(__name__)
bp = Blueprint('rag', __name__)


@bp.teardown_request
def _reset_active_rag_thread(_exc=None):
    """Clear the per-request document pin so a reused worker thread never inherits it."""
    token = g.pop('_rag_active_thread_token', None)
    if token is not None:
        from app.utils.rag_service import reset_active_rag_thread
        reset_active_rag_thread(token)
_CANCELLED_UPLOAD_FILENAME = "__CANCELLED_UPLOAD__"

# Max word count for user-supplied RAG custom prompt (teacher / user UI)
RAG_USER_PROMPT_MAX_WORDS = int(os.getenv("RAG_USER_PROMPT_MAX_WORDS", "300"))


def _count_words(text: str) -> int:
    if not text or not str(text).strip():
        return 0
    return len(re.findall(r"\S+", str(text).strip()))

# Per-thread cross-process lock so only one RAG chat request is processed at a time per
# thread (prevents duplicate/concatenated/cross-wired responses) - see app/utils/chat_lock.py
# for why this must be Redis-backed rather than a plain in-process threading.Lock().
_user_chat_rate = {}
_rate_lock = threading.Lock()


def _check_and_record_user_chat_rate(user_id):
    """
    Per-user burst throttling. Returns (allowed: bool, retry_after_sec: int).
    Uses a sliding window with conservative defaults to protect backend stability.
    """
    max_requests = int(os.getenv("RAG_USER_RATE_LIMIT_COUNT", "6"))
    window_seconds = int(os.getenv("RAG_USER_RATE_LIMIT_WINDOW_SECONDS", "10"))
    now = time.time()
    with _rate_lock:
        history = _user_chat_rate.get(user_id, [])
        cutoff = now - window_seconds
        history = [ts for ts in history if ts >= cutoff]
        if len(history) >= max_requests:
            oldest = history[0]
            retry_after = max(1, int(window_seconds - (now - oldest)))
            _user_chat_rate[user_id] = history
            return False, retry_after
        history.append(now)
        _user_chat_rate[user_id] = history
    return True, 0


def _is_transient_db_connection_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    markers = (
        "server closed the connection unexpectedly",
        "consuming input failed",
        "connection not open",
        "connection reset by peer",
        "ssl syserror: eof detected",
        "terminating connection due to administrator command",
    )
    return any(marker in msg for marker in markers)


def _get_sync_background_threshold_mb() -> float:
    """PDFs at or above this size use async-style polling when Celery is off."""
    # Default 0: corpus stress PDFs are mostly <2MB; sync HTTP ingest contends under parallel QA (BUG-013)
    return float(os.getenv("RAG_SYNC_BACKGROUND_THRESHOLD_MB", "0"))


def _get_ingest_tier(file_size_mb: float) -> dict:
    """
    Resolve ingest execution strategy by file size.
    Large docs get longer task limits and a dedicated queue.
    """
    threshold_mb = float(os.getenv("RAG_LARGE_DOC_THRESHOLD_MB", "40"))
    is_large = float(file_size_mb) > threshold_mb
    if is_large:
        return {
            "name": "large",
            "queue": os.getenv("RAG_INGEST_LARGE_QUEUE", "ingest_large"),
            "soft_time_limit": int(os.getenv("RAG_INGEST_LARGE_SOFT_TIME_LIMIT", "5400")),
            "time_limit": int(os.getenv("RAG_INGEST_LARGE_TIME_LIMIT", "6000")),
            "stream_join_timeout": int(os.getenv("RAG_INGEST_LARGE_STREAM_TIMEOUT", "1800")),
        }
    return {
        "name": "standard",
        "queue": os.getenv("RAG_INGEST_STANDARD_QUEUE", "ingest"),
        "soft_time_limit": int(os.getenv("RAG_INGEST_STANDARD_SOFT_TIME_LIMIT", "2400")),
        "time_limit": int(os.getenv("RAG_INGEST_STANDARD_TIME_LIMIT", "2700")),
        "stream_join_timeout": int(os.getenv("RAG_INGEST_STANDARD_STREAM_TIMEOUT", "600")),
    }


# Upload preflight lives in app/utils/pdf_preflight.py so lesson, quiz and diagnostic
# uploads share one implementation; these aliases keep the existing names working.
from app.utils.pdf_preflight import (  # noqa: E402
    check_decompression_bomb as _check_decompression_bomb,
    preflight_check_pdf as _preflight_check_pdf,
    preflight_check_pdf_inner as _preflight_check_pdf_inner,
)


def _get_openai_client():
    """
    Lazily create an OpenAI client for Whisper STT.
    Expects OPENAI_API_KEY in environment.
    """
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY environment variable is not set")
    return OpenAI(api_key=api_key)


def _get_thread_id(user_id: int, conversation_id: int = None) -> str:
    """
    Generate a unique thread_id for the RAG service.
    Always creates a new unique thread ID for each upload,
    while still encoding the conversation_id when available.
    This allows multiple PDFs per conversation.
    """
    # Generate unique suffix with timestamp and UUID
    unique_id = str(uuid.uuid4())[:8]
    timestamp = int(datetime.utcnow().timestamp())
    if conversation_id:
        # Keep conversation_id in the pattern so existing regex-based
        # logic (e.g. extracting conv_id from thread_id) continues to work,
        # but allow multiple threads per conversation by adding a unique suffix.
        return f"user_{user_id}_conv_{conversation_id}_{timestamp}_{unique_id}"
    return f"user_{user_id}_thread_{timestamp}_{unique_id}"


@bp.route('/chatbot', methods=['GET'])
@login_required
def chatbot_page():
    """
    Render the PDF chat interface.
    """
    try:
        # Legacy behavior previously rendered `chat.html`. Keep backwards
        # compatibility but ensure legacy UI is only reachable explicitly.
        return redirect('/legacy/chat')
    except Exception as e:
        logger.error(f"Error rendering chatbot page: {str(e)}", exc_info=True)
        return jsonify({'error': f'Failed to render page: {str(e)}'}), 500


def _validate_thread_id(thread_id: str, user_id: int) -> bool:
    """
    Validate that a thread_id belongs to the current user.
    Prevents users from accessing other users' threads.
    """
    if not thread_id:
        return False
    
    # Thread ID must start with the user's ID
    expected_prefix = f"user_{user_id}_"
    return thread_id.startswith(expected_prefix)


def _get_thread_id_for_conversation(user_id: int, conversation_id: int):
    """
    Resolve the RAG thread_id for a given conversation (one thread per conversation).
    Returns the most recent thread whose thread_id matches user_X_conv_Y_*.
    NOTE: Do not require has_document=True here; under heavy async load,
    the worker may finish chunk writes before the thread flag update commits.
    Chat flow already validates/repairs has_document based on chunk presence.
    """
    db = get_db()
    prefix = f"user_{user_id}_conv_{conversation_id}_"
    row = (
        db.query(RAGThread.thread_id)
        .filter(
            RAGThread.user_id == user_id,
            RAGThread.thread_id.like(prefix + "%"),
        )
        .order_by(RAGThread.created_at.desc())
        .first()
    )
    return row.thread_id if row else None


def _conversation_id_from_thread_id(thread_id: Optional[str]) -> Optional[int]:
    if not thread_id:
        return None
    match = re.search(r"user_\d+_conv_(\d+)_", str(thread_id))
    return int(match.group(1)) if match else None


def _invalid_chat_link_response():
    return jsonify({
        "error": "This chat couldn't be matched. Please reopen it and try again.",
        "code": "INVALID_CHAT_LINK",
    }), 400


@bp.route('/ingest', methods=['POST'])
@login_required
def ingest():
    """
    Upload and ingest a PDF document for RAG.
    Expects a file in the 'file' field of the request.
    Optionally accepts 'thread_id' or 'conversation_id' in form data.
    Supports progress streaming via Server-Sent Events if 'stream' parameter is 'true'.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401
        
        user_id = session['user_id']
        
        # Check if streaming is requested
        stream_progress = request.form.get('stream', 'false').lower() == 'true'
        
        # Check if file is present
        if 'file' not in request.files:
            return jsonify({'error': 'No file provided'}), 400

        file = request.files['file']
        if not file or file.filename == '':
            return jsonify({'error': 'No file selected'}), 400

        # Validate file type
        if not file.filename.lower().endswith('.pdf'):
            return jsonify({'error': 'Only PDF files are supported'}), 400

        # Enforce a hard maximum upload size to avoid extremely large PDFs
        # causing ingest timeouts under load (e.g. 90MB+ scanned documents).
        # Default: 100 MB, configurable via MAX_RAG_PDF_MB.
        import os
        max_mb = int(os.getenv("MAX_RAG_PDF_MB", "100"))
        file.seek(0, os.SEEK_END)
        size_bytes = file.tell()
        file.seek(0)
        size_mb = size_bytes / (1024 * 1024)
        ingest_tier = _get_ingest_tier(size_mb)
        if size_mb > max_mb:
            return jsonify({
                'error': f'PDF is too large for ingestion ({size_mb:.1f} MB). '
                         f'Maximum allowed size is {max_mb} MB. '
                         'Please upload a smaller or split document.',
                'code': 'PDF_TOO_LARGE'
            }), 400

        # Get thread_id from request or create new thread
        # IMPORTANT: Each new PDF upload must get its own conversation and thread.
        # When create_new_thread is True, we never reuse the current conversation so we
        # never override the existing thread the user is viewing.
        provided_thread_id = request.form.get('thread_id')
        create_new_thread = request.form.get('create_new_thread', 'true').lower() == 'true'
        # For a new PDF we ignore conversation_id from the client so we always create a fresh thread
        conversation_id = None if create_new_thread else request.form.get('conversation_id', type=int)
        
        # If no conversation_id (new upload or not provided), create a new conversation
        if not conversation_id:
            try:
                api_key = session.get('groq_api_key', '')
                chat_service = ChatService(user_id, api_key)
                # Create conversation with filename as title
                filename = file.filename
                conversation_title = f"Chat: {filename}" if filename else "New Chat"
                conversation_id = chat_service.create_conversation(conversation_title)
                logger.info(f"Auto-created conversation {conversation_id} for file upload: {filename}")
            except Exception as e:
                logger.error(f"Error creating conversation for file upload: {str(e)}")
                # Continue without conversation_id if creation fails
                conversation_id = None
        
        # Verify conversation ownership (but allow multiple PDFs per conversation)
        if conversation_id:
            try:
                from app.models.models import ConversationModel
                conversation_model = ConversationModel(user_id)
                conv = conversation_model.get_conversation_by_id(conversation_id)
                if not conv:
                    # Conversation doesn't exist or doesn't belong to user - create a new one
                    logger.warning(
                        f"Conversation {conversation_id} not found or doesn't belong to user {user_id}, creating new conversation"
                    )
                    filename = file.filename
                    conversation_title = f"Chat: {filename}" if filename else "New Chat"
                    conversation_id = conversation_model.create_conversation(conversation_title)
                    logger.info(f"Created new conversation {conversation_id} for file upload: {filename}")
            except Exception as e:
                logger.error(f"Error verifying conversation ownership: {str(e)}")
                # Try to create a new conversation as fallback
                try:
                    from app.models.models import ConversationModel
                    conversation_model = ConversationModel(user_id)
                    filename = file.filename
                    conversation_title = f"Chat: {filename}" if filename else "New Chat"
                    conversation_id = conversation_model.create_conversation(conversation_title)
                    logger.info(f"Created new conversation {conversation_id} after error: {filename}")
                except Exception as create_error:
                    logger.error(f"Error creating fallback conversation: {str(create_error)}")
                    return jsonify({
                        'error': 'Error verifying conversation ownership. Please try again.'
                    }), 500
        
        # If create_new_thread is False AND a thread_id is provided, use existing thread
        # (This is rare - normally each upload creates a new thread)
        if provided_thread_id and not create_new_thread:
            logger.info(f"Using existing thread {provided_thread_id} for PDF upload (create_new_thread=False)")
            if not _validate_thread_id(provided_thread_id, user_id):
                return jsonify({'error': 'Invalid thread_id. You can only use your own threads.'}), 403
            
            # Check if thread already has a document - only one document per thread allowed
            if thread_has_document(provided_thread_id):
                return jsonify({
                    'error': 'This thread already has a document. Only one document per thread is allowed. Please create a new thread for a new document.'
                }), 400
            
            thread_id = provided_thread_id
        else:
            # Always create/use thread for THIS conversation only (never reuse another conversation's thread).
            # Same document uploaded in a new chat gets a new thread_id (user_X_conv_{conversation_id}).
            # Filtration in RAG uses thread_id, so each chat only sees its own document chunks.
            thread_id = _get_thread_id(user_id, conversation_id)
            logger.info(f"Using thread {thread_id} for PDF upload (filename: {file.filename}, conversation_id: {conversation_id})")
        
        filename = file.filename

        # Read file bytes once so we can reuse them for sync/SSE paths
        file_bytes = file.read()
        if not file_bytes:
            return jsonify({'error': 'File is empty'}), 400

        # Reject PDFs that can never be ingested (corrupted, password-protected,
        # or scanned/image-only with no selectable text) right now, instead of
        # queuing them for background processing and only finding out later.
        # Scanned PDFs pass when OCR is installed: ingest_pdf reads those pages.
        try:
            from app.utils.pdf_ocr import ocr_available
            allow_scanned = ocr_available()
        except Exception as ocr_err:  # noqa: BLE001
            logger.warning("OCR availability check failed: %s", ocr_err)
            allow_scanned = False
        preflight = _preflight_check_pdf(file_bytes, allow_scanned=allow_scanned)
        if not preflight['ok']:
            return jsonify({'error': preflight['message'], 'code': preflight['code']}), 400

        # If streaming is requested, use SSE for backend processing progress (legacy support)
        if stream_progress:
            return _ingest_with_progress(
                file_bytes,
                thread_id,
                filename,
                user_id,
                join_timeout_seconds=ingest_tier["stream_join_timeout"],
            )

        # When Celery is disabled (e.g. local dev), run ingestion synchronously in-process
        # unless the PDF is large enough that blocking the HTTP request would time out clients.
        use_celery = current_app.config.get('USE_CELERY_FOR_INGESTION', False)
        if not use_celery and size_mb >= _get_sync_background_threshold_mb():
            try:
                _ingest_deadline = datetime.utcnow() + timedelta(
                    seconds=ingest_tier["stream_join_timeout"] + 60
                )
                _save_thread_to_db(
                    user_id,
                    thread_id,
                    filename,
                    ingest_result=None,
                    ingest_deadline_at=_ingest_deadline,
                )
            except Exception:
                logger.warning("Failed to precreate thread row for thread_id=%s", thread_id, exc_info=True)

            from app.utils.sync_ingest_registry import create_sync_ingest_job, start_sync_ingest_worker

            app_obj = current_app._get_current_object()
            job = create_sync_ingest_job(user_id, thread_id, filename, conversation_id)

            def _on_success(result):
                _save_thread_to_db(user_id, thread_id, filename, ingest_result=result)
                try:
                    load_test_mode = (
                        app_obj.config.get("LOAD_TEST_MODE", False)
                        or str(app_obj.config.get("ENV", "")).lower() == "staging"
                    )
                    enable_headings = app_obj.config.get("ENABLE_RAG_HEADINGS", True)
                    delay_headings_for_load_test = app_obj.config.get(
                        "DELAY_RAG_HEADINGS_FOR_LOAD_TEST", False
                    )
                    if enable_headings and not (load_test_mode and delay_headings_for_load_test):
                        _start_heading_extraction_background(thread_id, user_id, app_obj)
                except Exception as bg_err:
                    logger.error(
                        "Failed to start background heading extraction for thread %s (sync bg): %s",
                        thread_id,
                        bg_err,
                        exc_info=True,
                    )

            def _on_failure(error_msg: str):
                _save_thread_to_db(user_id, thread_id, filename, ingest_error=error_msg)

            start_sync_ingest_worker(
                app_obj,
                job,
                file_bytes,
                ingest_pdf,
                _on_success,
                _on_failure,
            )
            logger.info(
                "Started in-process background ingest %s for %s (thread_id: %s, tier=%s, %.1f MB)",
                job.task_id,
                filename,
                thread_id,
                ingest_tier["name"],
                size_mb,
            )
            return jsonify({
                'success': True,
                'message': 'PDF ingestion started in background',
                'task_id': job.task_id,
                'status': 'processing',
                'thread_id': thread_id,
                'conversation_id': conversation_id,
                'filename': filename,
                'ingest_tier': ingest_tier["name"],
            })

        if not use_celery:
            try:
                # Warm up embedding model first so it's cached before ingestion and first query is fast
                warmup_rag_embeddings()
                result = ingest_pdf(
                    file_bytes=file_bytes,
                    thread_id=thread_id,
                    filename=filename,
                    progress_callback=None,
                    user_id=user_id,
                )
                _save_thread_to_db(user_id, thread_id, filename, ingest_result=result)
                # Kick off background heading extraction in-process when Celery is disabled
                try:
                    app_obj = current_app._get_current_object()
                    load_test_mode = current_app.config.get("LOAD_TEST_MODE", False) or str(current_app.config.get("ENV", "")).lower() == "staging"
                    enable_headings = current_app.config.get("ENABLE_RAG_HEADINGS", True)
                    delay_headings_for_load_test = current_app.config.get("DELAY_RAG_HEADINGS_FOR_LOAD_TEST", False)
                    if enable_headings and not (load_test_mode and delay_headings_for_load_test):
                        _start_heading_extraction_background(thread_id, user_id, app_obj)
                    elif enable_headings and load_test_mode and delay_headings_for_load_test:
                        # Load-test mode: delay headings extraction so it doesn't contend with ingestion.
                        delay_seconds = current_app.config.get("RAG_HEADINGS_DELAY_SECONDS", 30)
                        t = threading.Timer(
                            delay_seconds,
                            _start_heading_extraction_background,
                            args=(thread_id, user_id, app_obj),
                        )
                        t.daemon = True
                        t.start()
                except Exception as bg_err:
                    logger.error(
                        "Failed to start background heading extraction for thread %s (sync mode): %s",
                        thread_id,
                        bg_err,
                        exc_info=True,
                    )
                logger.info(f"PDF ingested synchronously: {filename} (thread_id: {thread_id})")
                return jsonify({
                    'success': True,
                    'status': 'success',
                    'message': 'PDF ingested successfully',
                    'thread_id': thread_id,
                    'conversation_id': conversation_id,
                    'ingest_tier': ingest_tier["name"],
                    'filename': result.get('filename', filename),
                    'documents': result.get('documents', result.get('num_pages', 0)),
                    'num_pages': result.get('num_pages', result.get('documents', 0)),
                    'pages': result.get('pages', result.get('num_pages', result.get('documents', 0))),
                    'chunks': result.get('chunks', 0),
                    'markdown_download_url': f'/api/rag/download-markdown/{thread_id}',
                    'processing_time_seconds': result.get('processing_time_seconds'),
                    'warning': result.get('warning'),
                })
            except ValueError as e:
                logger.error(f"Value error in sync ingest: {str(e)}")
                return jsonify({'error': str(e)}), 400
            except Exception as e:
                logger.error(f"Error in sync PDF ingestion: {str(e)}", exc_info=True)
                return jsonify({'error': f'Failed to ingest PDF: {str(e)}'}), 500

        # Use Celery for background processing (production).
        # To keep Redis payloads small and avoid broker memory pressure under load,
        # we write the upload to a temporary file and pass only the file path.
        # Pre-create/update the thread row before queueing so conversation->thread
        # resolution is available immediately even if worker-side DB flag update
        # is delayed or transiently fails under load.
        try:
            _ingest_deadline = datetime.utcnow() + timedelta(seconds=ingest_tier["time_limit"] + 60)
            _save_thread_to_db(user_id, thread_id, filename, ingest_result=None, ingest_deadline_at=_ingest_deadline)
        except Exception:
            logger.warning("Failed to precreate thread row for thread_id=%s", thread_id, exc_info=True)

        configured_tmp_dir = current_app.config.get("UPLOAD_TEMP_DIR") or "/app/tmp"
        fallback_tmp_dir = os.path.join(tempfile.gettempdir(), "iqbalai_uploads")
        tmp_dir = configured_tmp_dir
        try:
            os.makedirs(tmp_dir, exist_ok=True)
            if not os.access(tmp_dir, os.W_OK):
                raise OSError(f"Upload temp dir is not writable: {tmp_dir}")
        except OSError:
            # In some staging/container setups `/app` can be read-only.
            # Fall back to system temp so ingestion still works.
            tmp_dir = fallback_tmp_dir
            os.makedirs(tmp_dir, exist_ok=True)
        tmp_kwargs = {"delete": False, "suffix": ".pdf", "dir": tmp_dir}
        with tempfile.NamedTemporaryFile(**tmp_kwargs) as tmp:
            tmp.write(file_bytes)
            tmp.flush()
            tmp_path = tmp.name

        task = ingest_pdf_task.apply_async(
            kwargs={
                "file_path": tmp_path,
                "thread_id": thread_id,
                "filename": filename,
                "user_id": user_id,
                "conversation_id": conversation_id,
            },
            queue=ingest_tier["queue"],
            soft_time_limit=ingest_tier["soft_time_limit"],
            time_limit=ingest_tier["time_limit"],
        )
        logger.info(
            "Started Celery task %s for PDF ingestion: %s (thread_id: %s, tier=%s, queue=%s, limits=%ss/%ss)",
            task.id,
            filename,
            thread_id,
            ingest_tier["name"],
            ingest_tier["queue"],
            ingest_tier["soft_time_limit"],
            ingest_tier["time_limit"],
        )
        # Start a separate Celery task to extract and store headings for this thread
        try:
            started = False
            load_test_mode = current_app.config.get("LOAD_TEST_MODE", False) or str(current_app.config.get("ENV", "")).lower() == "staging"
            enable_headings = current_app.config.get("ENABLE_RAG_HEADINGS", True)
            delay_headings_for_load_test = current_app.config.get("DELAY_RAG_HEADINGS_FOR_LOAD_TEST", False)
            if enable_headings and not (load_test_mode and delay_headings_for_load_test):
                extract_headings_task.delay(thread_id=thread_id, user_id=user_id)
                started = True
            elif enable_headings and load_test_mode and delay_headings_for_load_test:
                delay_seconds = current_app.config.get("RAG_HEADINGS_DELAY_SECONDS", 30)
                extract_headings_task.apply_async(
                    kwargs={"thread_id": thread_id, "user_id": user_id},
                    countdown=delay_seconds,
                )
                started = True
            if started:
                logger.info(
                    "Started Celery task for heading extraction (thread_id=%s, user_id=%s)",
                    thread_id,
                    user_id,
                )
            else:
                logger.info(
                    "Skipping heading extraction dispatch (enable_headings=%s, load_test_mode=%s, delay_headings_for_load_test=%s)",
                    enable_headings,
                    load_test_mode,
                    delay_headings_for_load_test,
                )
        except Exception as e:
            logger.error(
                "Failed to start heading extraction Celery task for thread %s: %s",
                thread_id,
                e,
                exc_info=True,
            )
        return jsonify({
            'success': True,
            'message': 'PDF ingestion started in background',
            'task_id': task.id,
            'status': 'processing',
            'thread_id': thread_id,
            'conversation_id': conversation_id,
            'filename': filename,
            'ingest_tier': ingest_tier["name"],
        })

    except ValueError as e:
        logger.error(f"Value error in ingest: {str(e)}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Error ingesting PDF: {str(e)}", exc_info=True)
        return jsonify({'error': f'Failed to ingest PDF: {str(e)}'}), 500


@bp.route('/download-markdown/<thread_id>', methods=['GET'])
@login_required
def download_markdown(thread_id):
    """Download the PDF-extracted text as a markdown file for the given thread (user must own the thread)."""
    if 'user_id' not in session:
        return jsonify({'error': 'Not authenticated'}), 401
    user_id = session['user_id']
    db = get_db()
    thread = db.query(RAGThread).filter_by(thread_id=thread_id, user_id=user_id).first()
    if not thread:
        return jsonify({'error': 'Thread not found or access denied'}), 404
    matches = list(MARKDOWN_EXPORTS_DIR.glob(f"{thread_id}_*.md"))
    if not matches:
        return jsonify({'error': 'Markdown export not found for this document'}), 404
    md_path = matches[0]
    # NOTE: rstrip() strips a *character set*, not a suffix — e.g.
    # "Chapter_1_pdf.pdf".rstrip(".pdf") wrongly yields "Chapter_1_".
    # Strip the literal ".pdf"/".PDF" suffix instead.
    download_name = thread.filename or "document"
    if download_name.lower().endswith(".pdf"):
        download_name = download_name[:-4]
    download_name = download_name or "document"
    if not download_name.endswith(".md"):
        download_name += ".md"
    return send_file(
        str(md_path),
        as_attachment=True,
        download_name=download_name,
        mimetype="text/markdown",
    )


def _save_thread_to_db(
    user_id: int,
    thread_id: str,
    filename: str,
    ingest_result: dict = None,
    ingest_deadline_at=None,
    ingest_error: str = None,
):
    """
    Save or update RAG thread in database. On success, set has_document, doc_count, num_pages.

    ingest_status transitions:
      - precreate (no ingest_result, no ingest_error): 'processing', deadline set from ingest_deadline_at
      - success (ingest_result provided): 'success'
      - failure (ingest_error provided): 'failed', error message stored for the chat endpoint to surface
    """
    db = get_db()
    try:
        existing_thread = db.query(RAGThread).filter_by(thread_id=thread_id).first()
        now = datetime.utcnow()
        if not existing_thread:
            thread_name = f"Thread {now.strftime('%Y-%m-%d %H:%M')}"
            rag_thread = RAGThread(
                user_id=user_id,
                thread_id=thread_id,
                name=thread_name,
                filename=filename,
                created_at=now,
                updated_at=now,
            )
            db.add(rag_thread)
            db.commit()
            db.refresh(rag_thread)
            existing_thread = rag_thread
            logger.info("Created new thread %s for user %s", thread_id, user_id)

        if ingest_error:
            existing_thread.ingest_status = 'failed'
            existing_thread.ingest_error = ingest_error[:2000]
            existing_thread.updated_at = now
            db.commit()
            logger.info("Marked thread %s as failed: %s", thread_id, ingest_error[:200])
        elif ingest_result:
            existing_thread.filename = filename
            existing_thread.has_document = True
            existing_thread.doc_count = (existing_thread.doc_count or 0) + 1
            existing_thread.num_pages = ingest_result.get("num_pages") or ingest_result.get("pages")
            existing_thread.last_ingested_at = now
            existing_thread.embedding_model = ingest_result.get("embedding_model")
            existing_thread.embedding_dim = ingest_result.get("embedding_dim")
            existing_thread.ingest_status = 'success'
            existing_thread.ingest_error = None
            existing_thread.updated_at = now
            db.commit()
            logger.info("Updated thread %s with has_document=true, doc_count=%s", thread_id, existing_thread.doc_count)
        else:
            if not existing_thread.has_document:
                existing_thread.filename = filename
                existing_thread.ingest_status = 'processing'
                if ingest_deadline_at:
                    existing_thread.ingest_deadline_at = ingest_deadline_at
                existing_thread.updated_at = now
                db.commit()
    except Exception as e:
        logger.error("Error saving thread to database: %s", e)
        db.rollback()


def _ingest_with_progress(
    file_bytes: bytes,
    thread_id: str,
    filename: str,
    user_id: int,
    join_timeout_seconds: int = 300,
):
    """
    Ingest PDF with Server-Sent Events (SSE) for real-time progress updates.
    """
    from flask import current_app
    
    # Capture the Flask app instance from the current request context
    # This must be done before the generator function to capture the app
    app = current_app._get_current_object()
    
    def generate():
        """Generator function for SSE streaming"""
        import queue
        import threading
        
        progress_queue = queue.Queue()
        ingestion_complete = threading.Event()
        result_container = {'result': None, 'error': None}
        
        def progress_callback(step: str, progress: int, message: str):
            """Callback to capture progress updates"""
            try:
                progress_queue.put({
                    'step': step,
                    'progress': progress,
                    'message': message,
                    'timestamp': time.time()
                }, timeout=1)
            except:
                pass  # Ignore queue full errors
        
        def run_ingestion():
            """Run ingestion in background with application context"""
            # Push application context for database operations
            with app.app_context():
                try:
                    result = ingest_pdf(
                        file_bytes=file_bytes,
                        thread_id=thread_id,
                        filename=filename,
                        progress_callback=progress_callback,
                        user_id=user_id,
                    )
                    # Ensure thread_id is in the result
                    if 'thread_id' not in result:
                        result['thread_id'] = thread_id
                    result_container['result'] = result
                    _save_thread_to_db(user_id, thread_id, filename, ingest_result=result)
                except Exception as e:
                    result_container['error'] = str(e)
                    logger.error(f"Error during PDF ingestion: {str(e)}", exc_info=True)
                finally:
                    ingestion_complete.set()
        
        try:
            # Send initial progress
            yield f"data: {json.dumps({'step': 'start', 'progress': 0, 'message': 'Starting PDF ingestion...'})}\n\n"
            
            # Start ingestion in background thread
            ingestion_thread = threading.Thread(target=run_ingestion)
            ingestion_thread.daemon = True
            ingestion_thread.start()
            
            # Stream progress updates
            last_progress = 0
            while not ingestion_complete.is_set() or not progress_queue.empty():
                try:
                    # Get progress update (with timeout)
                    try:
                        update = progress_queue.get(timeout=0.5)
                        yield f"data: {json.dumps(update)}\n\n"
                        last_progress = update.get('progress', last_progress)
                    except queue.Empty:
                        # Send heartbeat to keep connection alive
                        yield f"data: {json.dumps({'step': 'processing', 'progress': last_progress, 'message': 'Processing...'})}\n\n"
                except Exception as e:
                    logger.warning(f"Error sending progress update: {e}")
                    break
            
            # Wait for ingestion to complete
            ingestion_thread.join(timeout=max(30, int(join_timeout_seconds)))
            
            if result_container['error']:
                error_msg = f"Error: {result_container['error']}"
                yield f"data: {json.dumps({'step': 'error', 'progress': 0, 'message': error_msg, 'error': result_container['error']})}\n\n"
            elif result_container['result']:
                res = dict(result_container['result'])
                res['markdown_download_url'] = f'/api/rag/download-markdown/{res.get("thread_id", "")}'
                yield f"data: {json.dumps({'step': 'complete', 'progress': 100, 'message': 'PDF ingestion complete!', 'result': res})}\n\n"
            else:
                yield f"data: {json.dumps({'step': 'error', 'progress': 0, 'message': 'Processing timeout or unknown error'})}\n\n"
                
        except Exception as e:
            logger.error(f"Error in progress streaming: {str(e)}", exc_info=True)
            yield f"data: {json.dumps({'step': 'error', 'progress': 0, 'message': f'Streaming error: {str(e)}', 'error': str(e)})}\n\n"
    
    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',  # Disable nginx buffering
            'Connection': 'keep-alive'
        }
    )


def _start_heading_extraction_background(thread_id: str, user_id: int, app=None):
    """
    Start background heading extraction when Celery is disabled.
    Extracts headings/topics for the given thread and stores them in the database.
    """
    from app.utils.rag_service import extract_and_store_headings_for_thread

    if app is None:
        try:
            app = current_app._get_current_object()
        except RuntimeError:
            logger.error(
                "Cannot start heading extraction without Flask app context "
                "(thread_id=%s, user_id=%s)",
                thread_id,
                user_id,
            )
            return

    def run():
        with app.app_context():
            try:
                from app.utils.llm_gateway import (
                    LlmTelemetryContext,
                    reset_llm_telemetry_context,
                    set_llm_telemetry_context,
                )

                _ts = (
                    "load_test"
                    if os.getenv("LOAD_TEST_MODE", "false").lower() in ("true", "1", "yes")
                    else "production"
                )
                _tok = set_llm_telemetry_context(
                    LlmTelemetryContext(
                        user_id=user_id,
                        workflow="rag_heading_extraction",
                        traffic_source=_ts,
                        thread_id=thread_id,
                        celery_task_name="heading_extraction_background",
                    )
                )
                try:
                    extract_and_store_headings_for_thread(thread_id=thread_id, user_id=user_id)
                finally:
                    reset_llm_telemetry_context(_tok)
            except Exception as e:
                logger.error(
                    "Error in background heading extraction for thread %s: %s",
                    thread_id,
                    e,
                    exc_info=True,
                )

    t = threading.Thread(target=run, daemon=True)
    t.start()


@bp.route('/chat-progress/<thread_id>', methods=['GET'])
@login_required
def chat_progress(thread_id):
    """
    Lightweight polling endpoint: what step is the AI currently on for this in-flight chat
    turn (e.g. "Searching the document...", "Composing your answer...")? Best-effort - returns
    {} if nothing has been recorded yet or Redis is unavailable, which the frontend treats as
    "keep showing the generic thinking indicator". Scoped to the requesting user's own thread.
    """
    if 'user_id' not in session:
        return jsonify({}), 200
    user_id = session['user_id']

    db = get_db()
    owns_thread = db.query(RAGThread).filter_by(thread_id=thread_id, user_id=user_id).first()
    if not owns_thread:
        return jsonify({}), 200

    from app.utils.chat_progress import get_progress
    return jsonify(get_progress(thread_id))


def _verified_turn_status(reply_kind: Optional[str], text: str) -> Optional[str]:
    if reply_kind == "combined":
        return "combined"
    if reply_kind == "clarification":
        return "clarification"
    if reply_kind == "error":
        return "error"
    if reply_kind == "status":
        stripped = (text or "").strip()
        if stripped and stripped != LESSON_FINALIZED_REPLY and is_fixed_notice(stripped):
            return "notice"
    return None


# "summarize our chat AND make a lesson from it": more than a summary. Such a message goes to
# the chat graph, whose router splits it into steps, instead of the summary-only shortcut.
_MORE_THAN_SUMMARY_RE = re.compile(
    r"\b(?:and|aur|or|phir|then|also|plus|after that|us\s+ke\s+baad|is\s+ke\s+baad)\b"
    r".*\b(?:lessons?|lectures?|lesson\s+plan|quiz(?:zes)?|mcqs?|worksheets?|tests?|questions?|"
    r"exercises?|homework|handouts?|notes|slides?|explain|bana\w*|banao|make|create|generate|likh\w*|"
    r"translate|tarjuma)\b",
    re.IGNORECASE | re.DOTALL,
)


def _asks_more_than_a_summary(message: str) -> bool:
    return bool(_MORE_THAN_SUMMARY_RE.search(message or ""))


@bp.route('/chat-last-turn/<thread_id>', methods=['GET'])
@login_required
def chat_last_turn(thread_id):
    """
    Newest saved question and answer of a thread, for a browser that lost its connection
    while POST /chat was running: the turn still finishes and is saved, only the response is
    lost. `age_seconds` is measured on the server so the browser's clock does not matter.
    """
    user_id = session['user_id']
    # Read before the messages: the answer is saved before the lock is released, so
    # "not in progress" always means the answer below is final.
    in_progress = is_chat_locked(thread_id)
    db = get_db()
    conv_match = re.match(rf'user_{int(user_id)}_conv_(\d+)', thread_id)
    owns_thread = db.query(RAGThread).filter_by(thread_id=thread_id, user_id=user_id).first()
    if not owns_thread or not conv_match:
        return jsonify({'error': 'Chat not found.'}), 404

    from app.models.database_models import ChatHistory, Conversation
    conversation_id = int(conv_match.group(1))
    rows = (
        db.query(ChatHistory)
        .join(Conversation, Conversation.id == ChatHistory.conversation_id)
        .filter(ChatHistory.conversation_id == conversation_id, Conversation.user_id == user_id)
        .order_by(ChatHistory.id.desc())
        .limit(2)
        .all()
    )
    result = {'in_progress': in_progress, 'turn': None}
    if len(rows) == 2 and rows[0].role == 'bot' and rows[1].role == 'user' and rows[1].created_at:
        reply = rows[0].message
        result['turn'] = {
            'question': rows[1].message,
            'age_seconds': max(0.0, (datetime.utcnow() - rows[1].created_at).total_seconds()),
            'message': reply,
            'thread_id': thread_id,
            'conversation_id': conversation_id,
            'lesson_finalized': reply.strip() == LESSON_FINALIZED_REPLY,
        }
    return jsonify(result)


@bp.route('/figure/<thread_id>/<name>', methods=['GET'])
@login_required
def chat_figure(thread_id, name):
    """A figure cut from the chat's PDF (see app/utils/chat_figures.py); the owner only."""
    if not _validate_thread_id(thread_id, session.get('user_id')):
        return jsonify({"error": "Not found"}), 404
    path = chat_figures.figure_file(thread_id, name)
    if path is None:
        return jsonify({"error": "Not found"}), 404
    return send_file(path, mimetype='image/png', max_age=86400)


@bp.route('/chat', methods=['POST'])
@login_required
def chat():
    """
    Chat with the RAG-enabled chatbot.
    Accepts JSON or form-data with 'message' and optionally 'thread_id' or 'conversation_id'.
    """
    import json as _json
    # Debug log path under project root (works on any machine); skip log if path missing/unwritable
    _project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
    _log_dir = os.path.join(_project_root, 'logs')
    _log_path = os.path.join(_log_dir, 'rag_debug.log')
    enable_debug_file_logs = current_app.config.get("ENABLE_RAG_DEBUG_FILE_LOGS", False)
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']

        # If audio is sent (voice input), return error - RAG uses Groq/vLLM only, no OpenAI Whisper
        audio_file = request.files.get('audio')
        if audio_file and audio_file.filename:
            return jsonify({
                'error': 'Voice input is not supported for RAG chat. Please use text input.',
                'code': 'VOICE_NOT_SUPPORTED'
            }), 400

        # If audio is sent (voice input), transcribe using local Whisper base model
        audio_text = None
        tmp_path = None
        try:
            audio_file = request.files.get('audio')
            if audio_file and audio_file.filename:
                from app.utils.whisper_stt import transcribe_audio
                with NamedTemporaryFile(delete=False, suffix=".webm") as tmp:
                    audio_file.save(tmp.name)
                    tmp_path = tmp.name
                audio_text = transcribe_audio(tmp_path)
        except Exception as stt_error:
            logger.error(f"Error transcribing audio for RAG chat: {str(stt_error)}", exc_info=True)
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        
        # Try to get JSON data first
        data = request.get_json(force=True, silent=True)
        
        # If no JSON data, try form data
        if not data:
            if request.form:
                data = {
                    'message': request.form.get('message', '').strip(),
                    'thread_id': request.form.get('thread_id'),
                    'conversation_id': request.form.get('conversation_id', type=int)
                }
            elif request.args:  # Also support query parameters
                data = {
                    'message': request.args.get('message', '').strip(),
                    'thread_id': request.args.get('thread_id'),
                    'conversation_id': request.args.get('conversation_id', type=int)
                }
        
            elif audio_text:
                # Pure audio request – use transcribed text as the message
                data = {
                    'message': audio_text,
                    'thread_id': request.args.get('thread_id') if request.args else None,
                    'conversation_id': request.args.get('conversation_id', type=int) if request.args else None
                }
                
        # FormData with audio file: form may have thread_id/conversation_id but no message; use transcription
        if data and not (data.get('message') or '').strip() and audio_text:
            data['message'] = audio_text
            if data.get('thread_id') is None and request.form:
                data['thread_id'] = request.form.get('thread_id') or None
            if data.get('conversation_id') is None and request.form:
                try:
                    data['conversation_id'] = request.form.get('conversation_id', type=int) or None
                except (TypeError, ValueError):
                    data['conversation_id'] = None

        if not data:
            logger.warning("RAG chat 400: No data provided (no JSON/form/audio)")
            return jsonify({'error': 'No data provided. Please send JSON, form-data with "message" field, or an audio file.', 'code': 'NO_DATA'}), 400

        message = (data.get('message') or '').strip()
        if not message:
            logger.warning("RAG chat 400: Empty message")
            return jsonify({'error': 'Message is required', 'code': 'MESSAGE_REQUIRED'}), 400

        # thread_id is REQUIRED for RAG chat (no auto-create, no auto-pick)
        provided_thread_id = data.get('thread_id')
        if isinstance(provided_thread_id, str):
            provided_thread_id = provided_thread_id.strip() or None
        raw_conversation_id = data.get('conversation_id')
        if raw_conversation_id == '' or (isinstance(raw_conversation_id, str) and not raw_conversation_id.strip()):
            raw_conversation_id = None
        conversation_id = None
        if raw_conversation_id is not None:
            try:
                conversation_id = int(raw_conversation_id) if not isinstance(raw_conversation_id, int) else raw_conversation_id
            except (TypeError, ValueError):
                conversation_id = None

        # ── Summary intent: intercept BEFORE thread/document validation ──────────
        # Chat-history summarize still works with no PDF. When a PDF is present,
        # document phrases like "summarize the doc" / bare "summarize" go to RAG.
        _summary_thread = provided_thread_id
        if not _summary_thread and conversation_id is not None:
            _summary_thread = _get_thread_id_for_conversation(user_id, conversation_id)
        _has_document_for_summary = bool(
            _summary_thread and thread_has_document(str(_summary_thread).strip())
        )
        if not isinstance(data.get('chat_step'), dict) and not _asks_more_than_a_summary(message) and ConversationSummaryService.is_summary_intent(
            message,
            user_id=user_id,
            has_document=_has_document_for_summary,
        ):
            allowed, retry_after = _check_and_record_user_chat_rate(user_id)
            if not allowed:
                return jsonify({
                    'error': f'Too many requests in a short time. Please wait {retry_after} seconds and try again.',
                    'code': 'USER_RATE_LIMITED',
                    'retry_after': retry_after,
                }), 429

            from app.models.models import ConversationModel

            conversation_model = ConversationModel(user_id)
            db = get_db()
            verified_thread_id: Optional[str] = None
            db_conversation_id: Optional[int] = None

            if provided_thread_id:
                if not _validate_thread_id(provided_thread_id, user_id):
                    return _invalid_chat_link_response()
                thread_row = db.query(RAGThread).filter_by(
                    thread_id=provided_thread_id,
                    user_id=user_id,
                ).first()
                if not thread_row:
                    return _invalid_chat_link_response()
                embedded = _conversation_id_from_thread_id(provided_thread_id)
                if conversation_id is not None and embedded is not None and embedded != conversation_id:
                    return _invalid_chat_link_response()
                verified_thread_id = provided_thread_id

            if conversation_id:
                conv = conversation_model.get_conversation_by_id(conversation_id)
                if not conv:
                    return _invalid_chat_link_response()
                db_conversation_id = conversation_id
                if verified_thread_id:
                    embedded = _conversation_id_from_thread_id(verified_thread_id)
                    if embedded is not None and embedded != conversation_id:
                        return _invalid_chat_link_response()
                elif not verified_thread_id:
                    verified_thread_id = _get_thread_id_for_conversation(user_id, conversation_id)

            if db_conversation_id is None and verified_thread_id:
                embedded = _conversation_id_from_thread_id(verified_thread_id)
                if embedded is not None and conversation_model.get_conversation_by_id(embedded):
                    db_conversation_id = embedded

            if db_conversation_id is None:
                db_conversation_id = conversation_model.create_conversation(
                    title=message[:50] if len(message) > 50 else message
                )

            chat_lock_handle = None
            lock_wait_seconds = max(1, int(os.getenv("RAG_USER_CHAT_LOCK_WAIT_SECONDS", "5")))
            if verified_thread_id:
                chat_lock_handle = acquire_chat_lock(verified_thread_id, lock_wait_seconds)
                if chat_lock_handle is None:
                    return jsonify({
                        'error': 'Your previous message is still being generated. Please wait for it to finish before sending another.',
                        'code': 'CONCURRENT_REQUEST_TIMEOUT',
                        'retry_after': lock_wait_seconds,
                    }), 429

            user_row_saved = False
            bot_row_saved = False
            summary_text = ""
            try:
                try:
                    conversation_model.save_message(
                        conversation_id=db_conversation_id,
                        message=message,
                        role='user',
                    )
                    user_row_saved = True
                except Exception:
                    logger.warning(
                        "Failed to save summarize intent message for conversation %s",
                        db_conversation_id,
                        exc_info=True,
                    )

                try:
                    summary_result = ConversationSummaryService.generate_and_persist_summary(
                        conversation_id=db_conversation_id,
                        user_id=user_id,
                        force=True,
                        request_text=message,
                    )
                    summary_text = summary_result.get("summary") or "No summary available yet."
                except Exception as summary_err:
                    logger.error(
                        "Summary generation failed for conversation %s: %s",
                        db_conversation_id,
                        type(summary_err).__name__,
                    )
                    return jsonify({
                        'error': 'Failed to generate summary.',
                        'code': 'SUMMARY_FAILED',
                    }), 500

                try:
                    conversation_model.save_message(
                        conversation_id=db_conversation_id,
                        message=summary_text,
                        role='bot',
                    )
                    bot_row_saved = True
                except Exception:
                    logger.warning(
                        "Failed to save summary response message for conversation %s",
                        db_conversation_id,
                        exc_info=True,
                    )

                if verified_thread_id:
                    _clear_gk_offer(verified_thread_id)
                    if user_row_saved and bot_row_saved:
                        save_chat_summary_to_checkpoint(
                            verified_thread_id,
                            message,
                            summary_text,
                        )

                resp_thread_id = verified_thread_id or provided_thread_id or None
                return jsonify({
                    'success': True,
                    'message': summary_text,
                    'thread_id': resp_thread_id,
                    'conversation_id': db_conversation_id,
                    'has_document': thread_has_document(resp_thread_id) if resp_thread_id else False,
                    'summary_generated': True,
                })
            finally:
                if chat_lock_handle is not None:
                    release_chat_lock(chat_lock_handle)
        # ── End summary intent early-exit ─────────────────────────────────────────

        if provided_thread_id:
            thread_id = str(provided_thread_id).strip()
        elif conversation_id is not None:
            # Resolve thread from conversation so each chat uses its own document (no cross-talk)
            thread_id = _get_thread_id_for_conversation(user_id, conversation_id)
            if not thread_id:
                logger.warning("RAG chat 400: No thread with document for conversation_id=%s user_id=%s", conversation_id, user_id)
                return jsonify({
                    "error": "No PDF has been uploaded for this conversation yet. Please upload a PDF document first to chat with your document.",
                    "code": "NO_DOCUMENT_UPLOADED",
                }), 400
        else:
            logger.warning("RAG chat 400: Missing thread_id and conversation_id (user_id=%s)", user_id)
            return jsonify({
                'error': 'thread_id or conversation_id is required for RAG chat. Please select a conversation with an uploaded PDF or upload a PDF first.',
                'code': 'MISSING_THREAD_ID'
            }), 400

        # Validate thread exists and belongs to user
        db = get_db()
        thread_row = db.query(RAGThread).filter_by(thread_id=thread_id, user_id=user_id).first()
        if not thread_row:
            logger.warning("RAG chat 400: No thread found for thread_id=%s user_id=%s", thread_id, user_id)
            return jsonify({
                'error': 'No PDF has been uploaded for this conversation yet. Please upload a PDF document first to chat with your document.',
                'code': 'NO_DOCUMENT_UPLOADED',
                'thread_id': thread_id
            }), 400

        # Ownership verified: pin this turn's document access to this thread so tool
        # calls cannot reach another user's document (reset in _reset_active_rag_thread).
        from app.utils.rag_service import set_active_rag_thread
        g._rag_active_thread_token = set_active_rag_thread(thread_id)

        if (getattr(thread_row, 'filename', None) or "") == _CANCELLED_UPLOAD_FILENAME:
            logger.info("RAG chat blocked: thread_id=%s was marked as cancelled upload", thread_id)
            return jsonify({
                'error': 'This PDF upload was cancelled. Please upload the document again before asking questions.',
                'code': 'UPLOAD_CANCELLED',
                'thread_id': thread_id
            }), 400

        if not getattr(thread_row, 'has_document', False):
            # Auto-repair: if chunks exist in DB, ingest completed but has_document was never set
            chunk_count = db.query(RAGChunk).filter_by(thread_id=thread_id, user_id=user_id).count()
            if chunk_count > 0:
                try:
                    thread_row.has_document = True
                    if getattr(thread_row, 'doc_count', None) is None or thread_row.doc_count == 0:
                        thread_row.doc_count = chunk_count
                    db.commit()
                    logger.info("RAG chat: repaired has_document=True for thread_id=%s (chunk_count=%s)", thread_id, chunk_count)
                except Exception as e:
                    logger.warning("RAG chat: failed to repair has_document for thread_id=%s: %s", thread_id, e)
                    db.rollback()
                    return jsonify({
                        'error': 'Your PDF may still be processing. Please wait a moment and try again, or upload the PDF again.',
                        'code': 'NO_DOCUMENT',
                        'thread_id': thread_id
                    }), 400
            else:
                # Distinguish a genuinely-still-running ingest from one that
                # already failed (explicit failure) or was abandoned (worker
                # hard-killed on Celery's time_limit, so its except block
                # never ran) — instead of returning the same "still processing"
                # message for all three, which used to hide permanent failures
                # forever.
                ingest_status = getattr(thread_row, 'ingest_status', None)
                deadline = getattr(thread_row, 'ingest_deadline_at', None)
                if ingest_status == 'failed':
                    logger.warning("RAG chat 400: thread_id=%s ingestion failed: %s", thread_id, thread_row.ingest_error)
                    return jsonify({
                        'error': f"PDF processing failed: {thread_row.ingest_error or 'unknown error'}. Please upload the document again.",
                        'code': 'INGEST_FAILED',
                        'thread_id': thread_id
                    }), 400
                if deadline and datetime.utcnow() > deadline:
                    logger.warning("RAG chat 400: thread_id=%s ingestion abandoned past deadline=%s", thread_id, deadline)
                    return jsonify({
                        'error': 'PDF processing took too long and did not complete. Please upload the document again.',
                        'code': 'INGEST_TIMEOUT',
                        'thread_id': thread_id
                    }), 400
                logger.warning("RAG chat 400: Thread exists but has_document=False and no chunks thread_id=%s", thread_id)
                return jsonify({
                    'error': 'Your PDF may still be processing. Please wait a moment and try again, or upload the PDF again.',
                    'code': 'NO_DOCUMENT',
                    'thread_id': thread_id
                }), 400

        # Summary intent was already handled above (before thread validation).

        try:
            from app.utils.llm_gateway import update_llm_telemetry_context

            update_llm_telemetry_context(
                workflow="rag_chat",
                thread_id=thread_id,
                conversation_id=conversation_id,
                user_id=user_id,
            )
        except Exception:
            pass

        allowed, retry_after = _check_and_record_user_chat_rate(user_id)
        if not allowed:
            return jsonify({
                'error': f'Too many requests in a short time. Please wait {retry_after} seconds and try again.',
                'code': 'USER_RATE_LIMITED',
                'retry_after': retry_after,
            }), 429

        # One message at a time per thread: enforce a cross-process lock (Redis-backed, see
        # app/utils/chat_lock.py) with a SHORT bounded wait. The wait absorbs normal
        # back-to-back sends, but must stay well under the client timeout: a long wait here
        # means an abandoned turn silently blocks every following message until the browser
        # gives up, turning one slow turn into a cascade of errors.
        #
        # Keyed by thread_id, not user_id: the actual hazard is two requests racing against the
        # same LangGraph thread's checkpointed state. A plain in-process threading.Lock() here
        # only ever serialized requests landing on the same gunicorn worker process - two
        # requests for the same thread on two different workers ran concurrently and could
        # deliver one request's answer back to a different, unrelated request (confirmed live).
        lock_wait_seconds = max(1, int(os.getenv("RAG_USER_CHAT_LOCK_WAIT_SECONDS", "5")))
        chat_lock_handle = acquire_chat_lock(thread_id, lock_wait_seconds)
        if chat_lock_handle is None:
            logger.info(
                "RAG chat busy: previous turn still in flight for user_id=%s (waited %ss)",
                user_id,
                lock_wait_seconds,
            )
            return jsonify({
                'error': 'Your previous message is still being generated. Please wait for it to finish before sending another.',
                'code': 'CONCURRENT_REQUEST_TIMEOUT',
                'retry_after': lock_wait_seconds,
            }), 429

        request_token = None
        try:
            # Prepare config for LangGraph
            max_tool_rounds = max(
                1,
                int(
                    os.getenv(
                        "RAG_LESSON_MAX_TOOL_ROUNDS_PER_TURN",
                        # Must match rag_service.py's own default for this same env var (15) —
                        # otherwise the graph's hard recursion_limit floor below is sized for far
                        # fewer rounds than the soft "stop calling tools" prompt instruction ever
                        # gets a chance to fire at, and the turn crashes with GraphRecursionError
                        # before the model can even see that instruction.
                        os.getenv("RAG_MAX_TOOL_ROUNDS_PER_TURN", "15"),
                    )
                ),
            )
            # chat -> tools -> chat consumes multiple graph steps per tool round.
            # Ensure recursion budget can accommodate configured tool rounds.
            runtime_recursion_limit = max(
                16,
                int(os.getenv("RAG_GRAPH_RECURSION_LIMIT", str((max_tool_rounds * 2) + 8))),
            )
            config = {
                "configurable": {
                    "thread_id": thread_id
                },
                # Defensive: keep recursion bounded under load while allowing deeper tool loops.
                "recursion_limit": runtime_recursion_limit
            }
            # #region agent log
            try:
                if enable_debug_file_logs:
                    os.makedirs(_log_dir, exist_ok=True)
                    with open(_log_path, 'a', encoding='utf-8') as _f:
                        _f.write(_json.dumps({"location": "rag_routes.py:chat:thread_resolved", "message": "thread_id resolved", "data": {"thread_id": thread_id}, "timestamp": __import__('time').time() * 1000, "sessionId": "debug-session", "hypothesisId": "H2,H4"}) + "\n")
            except Exception:
                pass
            # #endregion
            # Multi-step requests ("summarize page 5 and make a lesson from it"): the router splits
            # the message; each step runs as its own graph turn with its own reply. A client that
            # sends supports_steps runs the later steps itself (one request each, so every reply
            # shows as soon as it is ready); otherwise they run here within a time budget.
            raw_step = data.get('chat_step')
            step_number = 0
            step_total = 0
            if isinstance(raw_step, dict):
                try:
                    step_number = int(raw_step.get('n') or 0)
                    step_total = int(raw_step.get('total') or 0)
                except (TypeError, ValueError):
                    step_number = step_total = 0
                if not (2 <= step_number <= max(step_total, 2) <= 10):
                    step_number = step_total = 0
            client_runs_steps = bool(data.get('supports_steps'))
            request_started = time.monotonic()

            def _run_chat_turn(human_message):
                """Run one graph turn for `human_message`; return its reply and any later steps."""
                nonlocal request_token
                if request_token is not None:
                    end_chat_request(request_token)
                    request_token = None
                request_token = begin_chat_request("id:" + human_message.id, thread_id)
                # Always sent, so no earlier turn's flag can be read. (The summary check that can set
                # it is added with the summary follow-up work.)
                graph_input = {
                    "messages": [human_message],
                    "context_break": chat_summary_break(thread_id, conversation_id),
                }

                # Release DB session before long-running invoke so other requests aren't blocked (avoids connection pool exhaustion and long lock waits)
                if 'db' in g:
                    _db = g.pop('db')
                    try:
                        _db.commit()
                    except Exception:
                        _db.rollback()
                    finally:
                        _db.close()

                # Invoke the chatbot - LangGraph returns the final state
                # #region agent log
                try:
                    if enable_debug_file_logs:
                        with open(_log_path, 'a', encoding='utf-8') as _f:
                            _f.write(_json.dumps({"location": "rag_routes.py:chat:invoke_start", "message": "chatbot.invoke start", "data": {}, "timestamp": __import__('time').time() * 1000, "sessionId": "debug-session", "hypothesisId": "H4"}) + "\n")
                except Exception:
                    pass
                # #endregion
                turn_key = "id:" + human_message.id
                try:
                    state = chatbot.invoke(
                        graph_input,
                        config=config
                    )
                except GroqBusyError as busy_exc:
                    fail_reply = fail_chat_turn(thread_id, turn_key, busy_exc)
                    if fail_reply is None:
                        raise
                    state = {"messages": [fail_reply]}
                except Exception as invoke_err:
                    if not _is_transient_db_connection_error(invoke_err):
                        raise
                    logger.warning(
                        "RAG chat invoke hit transient DB connection error; resetting engine and retrying once. "
                        "thread_id=%s user_id=%s err=%s",
                        thread_id,
                        user_id,
                        type(invoke_err).__name__,
                    )
                    try:
                        from app.utils.db import reset_db_engine
                        reset_db_engine()
                    except Exception:
                        logger.warning("Failed to reset DB engine before retry", exc_info=True)
                    state = chatbot.invoke(
                        graph_input,
                        config=config
                    )
                # #region agent log
                _msgs = state.get("messages", [])
                try:
                    if enable_debug_file_logs:
                        with open(_log_path, 'a', encoding='utf-8') as _f:
                            _f.write(_json.dumps({"location": "rag_routes.py:chat:invoke_done", "message": "chatbot.invoke done", "data": {"messages_len": len(_msgs)}, "timestamp": __import__('time').time() * 1000, "sessionId": "debug-session", "hypothesisId": "H4"}) + "\n")
                except Exception:
                    pass
                # #endregion

                reply_kind = get_chat_final_kind(state, turn_key, thread_id)
                raw_response = message_text((state.get("messages") or [])[-1]) if (state.get("messages") or []) else ""
                if reply_kind == "combined":
                    response_content = raw_response
                else:
                    response_content = clean_user_reply(raw_response)

                if not isinstance(response_content, str) or not response_content.strip():
                    logger.warning(
                        "RAG chat produced empty response after invoke (no route recovery). "
                        "thread_id=%s user_id=%s",
                        thread_id,
                        user_id,
                    )
                    response_content = ERROR_TEXTS["empty_reply"]

                # Last-resort fallback to avoid blank frontend messages.
                if not isinstance(response_content, str) or not response_content.strip():
                    response_content = ROUTE_EMPTY_FALLBACK

                # Check and complete the graphs (one or several PDFs, one or several steps alike).
                # A lesson or a fixed notice never gets a graph the model did not write.
                if reply_kind not in ("error", "status", "acknowledgement", "clarification"):
                    response_content = finalize_graphs(
                        response_content,
                        message_text(human_message),
                        allow_added=reply_kind in ("answer", "combined", None),
                    )
                # The figure the vision model read for this turn goes above the answer.
                response_content = chat_figures.strip_figure_blocks(response_content)
                if reply_kind in ("answer", "combined", None):
                    figure_blocks = chat_figures.take_figure_blocks(thread_id, message_text(human_message))
                    if figure_blocks:
                        response_content = figure_blocks + "\n\n" + response_content
                else:
                    chat_figures.forget(thread_id)

                turn_status = _verified_turn_status(reply_kind, response_content)
                if turn_status is None and response_content.strip() in (ERROR_TEXTS["empty_reply"], ROUTE_EMPTY_FALLBACK):
                    turn_status = "error"

                return {
                    'message': response_content,
                    'kind': reply_kind,
                    'turn_status': turn_status,
                    'lesson_finalized': response_content.strip() == LESSON_FINALIZED_REPLY,
                    'pending': take_chat_pending_steps(turn_key, thread_id),
                }

            # The server picks each message's ID (never the client), once per request: it is the
            # turn's key for saved turn data, and the same message is reused if the database
            # fails and the graph is run again.
            if step_number:
                first_message = make_chat_step_message(message, number=step_number, total=step_total)
            else:
                first_message = HumanMessage(content=message, id=str(uuid.uuid4()))
            step_results = [_run_chat_turn(first_message)]
            next_steps = list(step_results[0]['pending'])
            total_steps = 1 + len(next_steps)
            inline_budget = float(os.getenv("RAG_CHAT_INLINE_STEPS_BUDGET_SECONDS", "120"))
            if next_steps and not client_runs_steps:
                while next_steps and time.monotonic() - request_started < inline_budget:
                    step_text = next_steps.pop(0)
                    step_message = make_chat_step_message(
                        step_text, number=len(step_results) + 1, total=total_steps
                    )
                    try:
                        step_results.append(_run_chat_turn(step_message))
                    except Exception as step_err:
                        logger.warning(
                            "RAG chat: step %d of %d failed: %s",
                            len(step_results) + 1, total_steps, type(step_err).__name__,
                        )
                        next_steps.insert(0, step_text)
                        break
            response_content = step_results[-1]['message'] if len(step_results) == 1 else (
                "\n\n---\n\n".join(r['message'] for r in step_results)
            )
            if next_steps and not client_runs_steps:
                response_content += "\n\n---\n\n" + "\n".join(
                    ["Next step(s) - send to continue:"] + [f"- {t}" for t in next_steps]
                )
            turn_status = step_results[-1]['turn_status'] if len(step_results) == 1 else None

            # Save messages to database for chat history
            db_conversation_id = None
            try:
                from app.models.models import ConversationModel
                conversation_model = ConversationModel(user_id)
                
                # Priority 1: Use conversation_id from request if provided (most reliable)
                if conversation_id:
                    conv = conversation_model.get_conversation_by_id(conversation_id)
                    if conv:
                        db_conversation_id = conversation_id
                        logger.info(f"Using provided conversation_id: {conversation_id} for thread {thread_id}")
                    else:
                        # Conversation doesn't exist or doesn't belong to user, create new one
                        db_conversation_id = conversation_model.create_conversation(
                            title=message[:50] if len(message) > 50 else message
                        )
                        logger.info(f"Created new conversation {db_conversation_id} (provided conversation_id {conversation_id} was invalid)")
                else:
                    # Extract conversation_id from thread_id (format: user_{user_id}_conv_{conversation_id})
                    thread_conv_match = re.search(r'user_\d+_conv_(\d+)', thread_id)
                    if thread_conv_match:
                        db_conversation_id = int(thread_conv_match.group(1))
                        conv = conversation_model.get_conversation_by_id(db_conversation_id)
                        if not conv:
                            db_conversation_id = conversation_model.create_conversation(
                                title=message[:50] if len(message) > 50 else message
                            )
                        logger.info("Extracted conversation_id %s from thread_id %s", db_conversation_id, thread_id)
                    else:
                        db_conversation_id = conversation_model.create_conversation(
                            title=message[:50] if len(message) > 50 else message
                        )
                        logger.info("Created new conversation %s for thread %s", db_conversation_id, thread_id)
                
                # Save user message (a later step of a multi-step request is not something
                # the teacher typed: only its reply is saved)
                if not step_number:
                    conversation_model.save_message(
                        conversation_id=db_conversation_id,
                        message=message,
                        role='user'
                    )

                # Save AI response(s): one message per step, as the chat shows them
                for step_result in step_results:
                    conversation_model.save_message(
                        conversation_id=db_conversation_id,
                        message=step_result['message'],
                        role='bot'  # Database constraint requires 'bot' not 'assistant'
                    )
                
                logger.info(f"Saved RAG chat messages to conversation {db_conversation_id} for thread {thread_id}")
            except Exception as save_error:
                # Don't fail the request if saving to database fails
                logger.error(f"Failed to save RAG chat messages to database: {str(save_error)}", exc_info=True)

            # #region agent log
            try:
                if enable_debug_file_logs:
                    with open(_log_path, 'a', encoding='utf-8') as _f:
                        _f.write(_json.dumps({"location": "rag_routes.py:chat:return_success", "message": "returning success", "data": {"response_len": len(response_content)}, "timestamp": __import__('time').time() * 1000, "sessionId": "debug-session", "hypothesisId": "H4,H5"}) + "\n")
            except Exception:
                pass
            # #endregion
            payload = {
                'success': True,
                'message': response_content,
                'thread_id': thread_id,
                'conversation_id': db_conversation_id if db_conversation_id else conversation_id,
                'has_document': thread_has_document(thread_id),
                # True only on the turn that finalized the lesson draft: the dashboard then
                # saves it to My Lessons itself instead of waiting for a second Save click.
                'lesson_finalized': any(r['lesson_finalized'] for r in step_results),
            }
            if turn_status is not None:
                payload['turn_status'] = turn_status
            if len(step_results) > 1 or next_steps or step_number:
                payload['steps'] = [
                    {
                        'message': r['message'],
                        'turn_status': r['turn_status'],
                        'lesson_finalized': r['lesson_finalized'],
                    }
                    for r in step_results
                ]
                payload['step'] = {'n': step_number or 1, 'total': step_total or total_steps}
            if next_steps and client_runs_steps:
                payload['next_steps'] = next_steps
            return jsonify(payload)
        finally:
            if request_token is not None:
                end_chat_request(request_token)
            release_chat_lock(chat_lock_handle)

    except GroqRateLimitError as rl_exc:
        logger.warning(
            "RAG chat: Groq rate limit for user %s — %s retry_after=%ds",
            session.get('user_id'), rl_exc.info.kind, rl_exc.info.retry_after,
        )
        return jsonify({
            'error': 'The AI service is temporarily rate limited. Please wait and try again.',
            'code': rl_exc.info.kind,
            'retry_after': rl_exc.info.retry_after,
        }), 429
    except GroqBusyError as busy_exc:
        logger.warning("RAG chat: Groq semaphore busy for user %s — %s", session.get('user_id'), busy_exc)
        return jsonify({
            'error': 'The AI service is temporarily at capacity. Please try again in a moment.',
            'code': 'SERVICE_AT_CAPACITY',
            'retry_after': 10,
        }), 503
    except Exception as e:
        # #region agent log
        try:
            if enable_debug_file_logs:
                os.makedirs(_log_dir, exist_ok=True)
                with open(_log_path, 'a', encoding='utf-8') as _f:
                    _f.write(_json.dumps({"location": "rag_routes.py:chat:exception", "message": "chat exception", "data": {"error": type(e).__name__}, "timestamp": __import__('time').time() * 1000, "sessionId": "debug-session", "hypothesisId": "H4"}) + "\n")
        except Exception:
            pass
        # #endregion
        logger.error("Error in RAG chat: %s", type(e).__name__)
        # Do NOT leak raw provider error text to clients
        return jsonify({'error': 'Failed to process chat. Please try again.', 'code': 'INTERNAL_ERROR'}), 500


@bp.route('/ingest/cancel/<task_id>', methods=['POST'])
@login_required
def cancel_ingest(task_id):
    """
    Gracefully cancel a PDF ingestion task (Celery revoke).
    When USE_CELERY_FOR_INGESTION is False, returns 400.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401
        if not current_app.config.get('USE_CELERY_FOR_INGESTION', False):
            return jsonify({
                'error': 'Cancel is not available. PDF ingestion is running in-process (Celery is disabled).'
            }), 400
        payload = request.get_json(silent=True) or {}
        provided_thread_id = (
            payload.get('thread_id')
            or request.form.get('thread_id')
            or request.args.get('thread_id')
        )
        thread_id = str(provided_thread_id).strip() if provided_thread_id else None
        if thread_id and not _validate_thread_id(thread_id, session['user_id']):
            return jsonify({'error': 'Access denied. You can only cancel your own thread uploads.'}), 403

        task = ingest_pdf_task.AsyncResult(task_id)
        if task.state in ('PENDING', 'PROCESSING', 'RETRY'):
            task.revoke(terminate=True)

        cleanup_performed = False
        if thread_id:
            db = get_db()
            try:
                # Persist a cancellation marker so late worker completion cannot resurrect this thread.
                thread_row = db.query(RAGThread).filter_by(thread_id=thread_id, user_id=session['user_id']).first()
                now = datetime.utcnow()
                if thread_row:
                    thread_row.has_document = False
                    thread_row.doc_count = 0
                    thread_row.num_pages = None
                    thread_row.headings_ready = False
                    thread_row.headings_count = 0
                    thread_row.filename = _CANCELLED_UPLOAD_FILENAME
                    thread_row.updated_at = now
                else:
                    db.add(RAGThread(
                        user_id=session['user_id'],
                        thread_id=thread_id,
                        name=f"Cancelled Upload {now.strftime('%Y-%m-%d %H:%M')}",
                        filename=_CANCELLED_UPLOAD_FILENAME,
                        has_document=False,
                        doc_count=0,
                        created_at=now,
                        updated_at=now,
                    ))
                db.commit()
            except Exception:
                db.rollback()
                logger.warning("Failed to persist cancellation marker for thread_id=%s", thread_id, exc_info=True)

            # Best-effort cleanup of already-written data.
            try:
                delete_thread(thread_id)
            except Exception:
                logger.warning("Failed vector/file cleanup for cancelled thread_id=%s", thread_id, exc_info=True)
            try:
                db.query(RAGChunk).filter_by(thread_id=thread_id, user_id=session['user_id']).delete(synchronize_session=False)
                db.query(RAGHeading).filter_by(thread_id=thread_id, user_id=session['user_id']).delete(synchronize_session=False)
                db.commit()
                cleanup_performed = True
            except Exception:
                db.rollback()
                logger.warning("Failed DB chunk/heading cleanup for cancelled thread_id=%s", thread_id, exc_info=True)

        logger.info(
            "User %s cancelled ingest task %s (thread_id=%s, state=%s, cleanup_performed=%s)",
            session['user_id'],
            task_id,
            thread_id,
            task.state,
            cleanup_performed,
        )
        return jsonify({
            'message': 'Upload cancelled',
            'task_id': task_id,
            'status': 'revoked',
            'thread_id': thread_id,
            'cleanup_performed': cleanup_performed
        }), 200
    except Exception as e:
        logger.error(f"Error cancelling ingest task: {str(e)}", exc_info=True)
        return jsonify({'error': str(e)}), 500


@bp.route('/ingest/status/<task_id>', methods=['GET'])
@login_required
def get_ingest_status(task_id):
    """
    Get the status of a PDF ingestion task.
    Returns task status and progress information.
    Validates that the task belongs to the requesting user.
    When USE_CELERY_FOR_INGESTION is False, ingestion is synchronous and this endpoint is unused.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        use_celery = current_app.config.get('USE_CELERY_FOR_INGESTION', False)

        if not use_celery:
            from app.utils.sync_ingest_registry import get_sync_ingest_job

            job = get_sync_ingest_job(task_id, user_id)
            if job:
                if not _validate_thread_id(job.thread_id, user_id):
                    return jsonify({'error': 'Access denied. This task does not belong to you.'}), 403
                response = job.status_response()
                if response.get('status') == 'success':
                    warmup_rag_embeddings()
                return jsonify(response)
            return jsonify({
                'error': 'Task not found or task status is not available for this upload.'
            }), 404

        # Get task result
        task = ingest_pdf_task.AsyncResult(task_id)
        
        # Security: Validate task belongs to this user
        # Check if task exists
        # STARTED: task_track_started=True reports a running task as STARTED before its first
        # PROCESSING update; treating it as unknown made polls 404 and the UI look stuck.
        if task.state not in ('PENDING', 'STARTED', 'PROCESSING', 'SUCCESS', 'FAILURE', 'REVOKED', 'RETRY'):
            # Task doesn't exist or is in unknown state
            return jsonify({'error': 'Task not found'}), 404
        
        # Validate task ownership by checking thread_id in result or metadata
        # For PENDING/PROCESSING: validate via thread_id if available in metadata
        # For SUCCESS/FAILURE: validate via thread_id in result
        task_thread_id = None
        
        if task.state in ('SUCCESS', 'FAILURE') and task.result:
            # Task completed - check result
            if isinstance(task.result, dict):
                task_thread_id = task.result.get('thread_id')
        elif task.state == 'PROCESSING' and task.info:
            # Task in progress - check metadata (thread_id might be in custom metadata)
            if isinstance(task.info, dict):
                # Thread ID might be stored in custom metadata, but we can't reliably get it here
                # We'll validate on completion instead
                pass
        
        # If we have a thread_id, validate it belongs to the user
        if task_thread_id:
            if not _validate_thread_id(task_thread_id, user_id):
                return jsonify({'error': 'Access denied. This task does not belong to you.'}), 403
        
        # For PENDING/PROCESSING tasks without thread_id in metadata, we can't fully validate
        # but we'll validate on completion. This is acceptable since:
        # 1. Task IDs are UUIDs (hard to guess)
        # 2. We validate on completion
        # 3. No sensitive data is exposed in status endpoint
        
        if task.state == 'PENDING':
            # Task is waiting to be processed
            response = {
                'task_id': task_id,
                'status': 'pending',
                'state': task.state,
                'message': 'Task is waiting to be processed'
            }
        elif task.state in ('PROCESSING', 'STARTED'):
            # Task is being processed
            meta = task.info if isinstance(task.info, dict) else {}
            response = {
                'task_id': task_id,
                'status': 'processing',
                'state': task.state,
                'step': meta.get('step', 'processing'),
                'progress': meta.get('progress', 0),
                'message': meta.get('message', 'Processing PDF...')
            }
        elif task.state == 'SUCCESS':
            # Task completed successfully - warm up embedding model in this process so first query is fast
            result = task.result if isinstance(task.result, dict) else {}
            # ingest_pdf_task catches its own errors and *returns* {'success': False, ...};
            # Celery stores a returned value as SUCCESS, so report it as the failure it is.
            if result.get('success') is False:
                return jsonify({
                    'task_id': task_id,
                    'status': 'failure',
                    'state': 'FAILURE',
                    'error': result.get('error') or result.get('message') or 'PDF processing failed',
                    'message': result.get('message') or result.get('error') or 'PDF processing failed',
                })
            warmup_rag_embeddings()
            thread_id = result.get('thread_id')
            if thread_id:
                try:
                    db = get_db()
                    cancelled_row = db.query(RAGThread).filter_by(
                        thread_id=thread_id,
                        user_id=user_id,
                        filename=_CANCELLED_UPLOAD_FILENAME
                    ).first()
                    if cancelled_row:
                        return jsonify({
                            'task_id': task_id,
                            'status': 'revoked',
                            'state': 'REVOKED',
                            'message': 'Task was cancelled'
                        })
                except Exception:
                    logger.warning("Could not verify cancelled marker for task_id=%s thread_id=%s", task_id, thread_id, exc_info=True)
            response = {
                'task_id': task_id,
                'status': 'success',
                'state': task.state,
                'message': result.get('message', 'PDF ingested successfully'),
                'thread_id': thread_id,
                'conversation_id': result.get('conversation_id'),
                'filename': result.get('filename'),
                'documents': result.get('documents', result.get('num_pages', 0)),
                'num_pages': result.get('num_pages', result.get('documents', 0)),
                'pages': result.get('pages', result.get('num_pages', result.get('documents', 0))),
                'chunks': result.get('chunks', 0),
                'markdown_download_url': result.get('markdown_download_url') or (f'/api/rag/download-markdown/{thread_id}' if thread_id else None),
                'processing_time_seconds': result.get('processing_time_seconds'),
                'warning': result.get('warning'),
            }
        elif task.state == 'FAILURE':
            # Task failed
            error_msg = 'Unknown error occurred'
            if task.info:
                if isinstance(task.info, dict):
                    error_msg = task.info.get('error', task.info.get('message', 'Unknown error occurred'))
                else:
                    error_msg = str(task.info)
            response = {
                'task_id': task_id,
                'status': 'failure',
                'state': task.state,
                'error': error_msg,
                'message': f'PDF ingestion failed: {error_msg}'
            }
        elif task.state == 'REVOKED':
            # Task was revoked/cancelled
            response = {
                'task_id': task_id,
                'status': 'revoked',
                'state': task.state,
                'message': 'Task was cancelled'
            }
        elif task.state == 'RETRY':
            # Task is being retried
            response = {
                'task_id': task_id,
                'status': 'retrying',
                'state': task.state,
                'message': 'Task is being retried'
            }
        else:
            # Unknown state
            response = {
                'task_id': task_id,
                'status': 'unknown',
                'state': task.state,
                'message': f'Task is in {task.state} state'
            }
        
        return jsonify(response)
        
    except Exception as e:
        logger.error(f"Error getting ingest task status: {str(e)}", exc_info=True)
        return jsonify({'error': f'Failed to get task status: {str(e)}'}), 500


@bp.route('/thread/status/<thread_id>', methods=['GET'])
@login_required
def get_thread_status(thread_id):
    """
    Get the status of a thread, including whether it has a document.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Validate thread_id belongs to this user
        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        has_doc = thread_has_document(thread_id)
        metadata = thread_document_metadata(thread_id) if has_doc else {}
        # Remove lesson-finalization metadata from API responses (deprecated behavior)
        if isinstance(metadata, dict):
            metadata.pop('lesson_finalized', None)
            metadata.pop('last_lesson_text', None)
            metadata.pop('lesson_title', None)

        return jsonify({
            'thread_id': thread_id,
            'has_document': has_doc,
            'metadata': metadata
        })

    except Exception as e:
        logger.error(f"Error getting thread status: {str(e)}")
        return jsonify({'error': f'Failed to get thread status: {str(e)}'}), 500


@bp.route('/thread/document/<thread_id>', methods=['GET'])
@login_required
def get_thread_document(thread_id):
    """
    Get document metadata for a thread.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Validate thread_id belongs to this user
        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        if not thread_has_document(thread_id):
            return jsonify({
                'error': 'No document found for this thread',
                'thread_id': thread_id
            }), 404

        metadata = thread_document_metadata(thread_id)
        # Do not expose lesson-finalization fields to frontend
        if isinstance(metadata, dict):
            metadata = {k: v for k, v in metadata.items() if k not in ('lesson_finalized', 'lesson_title', 'last_lesson_text')}
        return jsonify({
            'thread_id': thread_id,
            'metadata': metadata
        })

    except Exception as e:
        logger.error(f"Error getting thread document: {str(e)}")
        return jsonify({'error': f'Failed to get thread document: {str(e)}'}), 500


@bp.route('/threads', methods=['GET'])
@login_required
def get_threads():
    """
    Get all RAG threads for the current user, ordered by most recent first.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        db = get_db()
        try:
            # Get all threads for this user, ordered by most recent first
            threads = db.query(RAGThread).filter_by(user_id=user_id).order_by(RAGThread.created_at.desc()).all()
            
            threads_list = []
            for thread in threads:
                threads_list.append({
                    'thread_id': thread.thread_id,
                    'name': thread.name,
                    'filename': thread.filename,
                    'created_at': thread.created_at.isoformat() if thread.created_at else None,
                    'updated_at': thread.updated_at.isoformat() if thread.updated_at else None,
                    'has_document': getattr(thread, 'has_document', False),
                    # Persistent ingestion warning (e.g. chunk cap hit, or a
                    # legacy thread flagged by identify_truncated_threads.py)
                    # - stays attached to the thread, unlike the one-time
                    # upload toast. See #19.
                    'ingest_warning': getattr(thread, 'ingest_warning', None),
                })
            
            return jsonify({
                'success': True,
                'threads': threads_list
            })
        except Exception as e:
            logger.error(f"Error retrieving threads from database: {str(e)}")
            return jsonify({'error': f'Failed to retrieve threads: {str(e)}'}), 500
    except Exception as e:
        logger.error(f"Error getting threads: {str(e)}")
        return jsonify({'error': f'Failed to get threads: {str(e)}'}), 500


@bp.route('/prompt', methods=['GET'])
@login_required
def get_rag_prompt():
    """
    Get the custom RAG prompt for the current user.
    Prompts are user-level and apply to all threads for that user.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        db = get_db()
        try:
            # Get user-specific prompt (applies to all threads)
            prompt_obj = db.query(RAGPrompt).filter(
                RAGPrompt.user_id == user_id,
                RAGPrompt.thread_id.is_(None)
            ).order_by(RAGPrompt.updated_at.desc()).first()
            
            if prompt_obj:
                return jsonify({
                    'success': True,
                    'prompt': prompt_obj.prompt,
                    'thread_id': None,
                    'updated_at': prompt_obj.updated_at.isoformat() if prompt_obj.updated_at else None
                })
            else:
                return jsonify({
                    'success': True,
                    'prompt': None,
                    'message': 'No custom prompt set'
                })
        except Exception as e:
            logger.error(f"Error retrieving RAG prompt: {str(e)}")
            return jsonify({'error': f'Failed to retrieve prompt: {str(e)}'}), 500
    except Exception as e:
        logger.error(f"Error getting RAG prompt: {str(e)}")
        return jsonify({'error': f'Failed to get prompt: {str(e)}'}), 500


@bp.route('/prompt/preview', methods=['GET'])
@login_required
def get_rag_prompt_system_preview():
    """
    Read-only full system prompt for PDF chats: optional user custom text + separator + server RAG instructions.
    Uses sample values for {filename}, {page_info}, and {thread_id} so teachers can see the combined shape.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'success': False, 'error': 'Not authenticated', 'code': 'NOT_AUTHENTICATED'}), 401

        user_id = session['user_id']
        db = get_db()
        prompt_obj = (
            db.query(RAGPrompt)
            .filter(RAGPrompt.user_id == user_id, RAGPrompt.thread_id.is_(None))
            .order_by(RAGPrompt.updated_at.desc())
            .first()
        )
        custom = (prompt_obj.prompt or "").strip() if prompt_obj else ""

        template_src = (
            _get_stored_rag_system_template(RAG_SYSTEM_SETTING_KEY_WITH_PDF)
            or DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF
        )
        demo_filename = "your-document.pdf"
        demo_page_info = " The PDF has 12 pages."
        demo_thread_id = f"user_{user_id}_conv_<conversation_id>_…"
        rag_body = _substitute_rag_system_placeholders(
            template_src,
            filename=demo_filename,
            page_info=demo_page_info,
            thread_id=demo_thread_id,
        )
        if custom:
            full = f"{custom}\n\n---\n\n{rag_body}"
        else:
            full = rag_body

        return jsonify({
            'success': True,
            'custom_prompt': custom,
            'rag_system_body': rag_body,
            'full_combined_preview': full,
            'note': (
                'Sample values are used for filename, page count, and thread id. '
                'Real chats substitute the actual PDF name and thread id.'
            ),
        })
    except Exception as e:
        logger.error(f"Error building RAG prompt preview: {str(e)}", exc_info=True)
        return jsonify({
            'success': False,
            'error': 'Could not build the prompt preview. Try again in a moment.',
            'code': 'PREVIEW_FAILED',
            'detail': str(e),
        }), 500


@bp.route('/prompt', methods=['POST'])
@login_required
def set_rag_prompt():
    """
    Set or update the custom RAG prompt for the current user.
    Prompts are user-level and apply to all threads for that user.
    Thread_id parameter is ignored - prompts always apply to all threads.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        data = request.get_json()
        
        if not data:
            return jsonify({'error': 'No data provided'}), 400
        
        prompt = data.get('prompt', '').strip()
        
        if not prompt:
            return jsonify({
                'success': False,
                'error': 'Prompt cannot be empty. Enter your custom instructions (up to '
                f'{RAG_USER_PROMPT_MAX_WORDS} words), or use Delete to remove your custom prompt.',
                'code': 'PROMPT_REQUIRED',
            }), 400

        wc = _count_words(prompt)
        if wc > RAG_USER_PROMPT_MAX_WORDS:
            return jsonify({
                'success': False,
                'error': (
                    f'Your custom prompt is {wc} words. '
                    f'Shorten it to {RAG_USER_PROMPT_MAX_WORDS} words or fewer, then save again.'
                ),
                'code': 'PROMPT_TOO_LONG',
                'max_words': RAG_USER_PROMPT_MAX_WORDS,
                'word_count': wc,
                # backwards compatibility for older clients
                'max_length': RAG_USER_PROMPT_MAX_WORDS,
                'length': wc,
            }), 400
        
        db = get_db()
        try:
            # Delete existing user-level prompt (thread_id is always None)
            db.query(RAGPrompt).filter(
                RAGPrompt.user_id == user_id,
                RAGPrompt.thread_id.is_(None)
            ).delete()
            
            # Create new user-level prompt (applies to all threads)
            rag_prompt = RAGPrompt(
                user_id=user_id,
                thread_id=None,  # Always None - prompts are user-level
                prompt=prompt
            )
            db.add(rag_prompt)
            db.commit()
            db.refresh(rag_prompt)
            
            return jsonify({
                'success': True,
                'message': 'Prompt saved successfully. It will apply to all your threads.',
                'prompt_id': rag_prompt.id,
                'thread_id': None
            })
        except Exception as e:
            logger.error(f"Error saving RAG prompt: {str(e)}")
            db.rollback()
            return jsonify({'error': f'Failed to save prompt: {str(e)}'}), 500
    except Exception as e:
        logger.error(f"Error setting RAG prompt: {str(e)}")
        return jsonify({'error': f'Failed to set prompt: {str(e)}'}), 500


@bp.route('/prompt', methods=['DELETE'])
@login_required
def delete_rag_prompt():
    """
    Delete the custom RAG prompt for the current user.
    Prompts are user-level and apply to all threads.
    Thread_id parameter is ignored - always deletes the user-level prompt.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        db = get_db()
        try:
            # Delete user-level prompt (thread_id is always None)
            deleted_count = db.query(RAGPrompt).filter(
                RAGPrompt.user_id == user_id,
                RAGPrompt.thread_id.is_(None)
            ).delete()
            db.commit()
            
            if deleted_count > 0:
                return jsonify({
                    'success': True,
                    'message': 'Prompt deleted successfully'
                })
            else:
                return jsonify({
                    'success': True,
                    'message': 'No prompt found to delete'
                })
        except Exception as e:
            logger.error(f"Error deleting RAG prompt: {str(e)}")
            db.rollback()
            return jsonify({'error': f'Failed to delete prompt: {str(e)}'}), 500
    except Exception as e:
        logger.error(f"Error deleting RAG prompt: {str(e)}")
        return jsonify({'error': f'Failed to delete prompt: {str(e)}'}), 500


@bp.route('/thread/<thread_id>/finalized-lesson', methods=['GET'])
@login_required
def get_finalized_lesson_route(thread_id):
    """
    Get the last finalized lesson for a thread (last_lesson_text, lesson_title).
    Used by the frontend so the download/save button uses the finalized lecture, not the last message.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']

        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        lesson = get_finalized_lesson(thread_id)
        if lesson is None:
            return jsonify({'error': 'Thread not found'}), 404

        return jsonify({
            'success': True,
            'last_lesson_text': lesson.get('last_lesson_text', ''),
            'lesson_title': lesson.get('lesson_title', ''),
            'lesson_finalized': lesson.get('lesson_finalized', False),
        })
    except Exception as e:
        logger.error(f"Error getting finalized lesson: {str(e)}")
        return jsonify({'error': f'Failed to get finalized lesson: {str(e)}'}), 500


@bp.route('/thread/<thread_id>/workspace', methods=['GET'])
@login_required
def get_chat_workspace_route(thread_id):
    """
    The lessons this chat has made (L1, L2, ...), each with its versions, and which one is
    active. Read-only; lesson text is returned for the current version of each lesson only.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401
        if not _validate_thread_id(thread_id, session['user_id']):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        from app.utils import chat_workspace

        ws = chat_workspace.load_for_thread(thread_id)
        lessons = [
            {
                'id': lesson['id'],
                'title': lesson['title'],
                'status': lesson['status'],
                'source': lesson.get('source'),
                'version': lesson['head'] + 1,
                'versions': len(lesson['versions']),
                'created_at': lesson.get('created_at'),
                'text': chat_workspace.lesson_text(lesson),
            }
            for lesson in ws.get('lessons') or []
        ]
        return jsonify({'success': True, 'active': ws.get('active'), 'lessons': lessons})
    except Exception as e:
        logger.error(f"Error getting chat workspace: {str(e)}")
        return jsonify({'error': 'Failed to get chat workspace'}), 500


@bp.route('/thread/<thread_id>/finalized-lesson', methods=['PUT'])
@login_required
def put_finalized_lesson_route(thread_id):
    """
    Save the finalized lesson (last_lesson_text, lesson_title) for a thread.
    Used when the UI shows "Lesson Finalized: true" but the backend did not persist it (e.g. Groq).
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']

        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400

        last_lesson_text = data.get('last_lesson_text', '')
        lesson_title = data.get('lesson_title', '')
        if not (last_lesson_text or '').strip():
            return jsonify({'error': 'last_lesson_text is required'}), 400

        success = save_finalized_lesson(thread_id, last_lesson_text, lesson_title)
        if not success:
            return jsonify({'error': 'Thread not found'}), 404

        return jsonify({
            'success': True,
            'message': 'Finalized lesson saved',
            'thread_id': thread_id,
        })
    except Exception as e:
        logger.error(f"Error saving finalized lesson: {str(e)}")
        return jsonify({'error': f'Failed to save finalized lesson: {str(e)}'}), 500


@bp.route('/thread/<thread_id>/lesson-finalized', methods=['PUT'])
@login_required
def update_lesson_finalized(thread_id):
    """
    Update the lesson_finalized status for a thread.
    Expects JSON with 'finalized' boolean field.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Validate thread_id belongs to this user
        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only access your own threads.'}), 403

        data = request.get_json()
        if not data:
            return jsonify({'error': 'No data provided'}), 400
        
        finalized = data.get('finalized')
        if not isinstance(finalized, bool):
            return jsonify({'error': 'finalized must be a boolean value'}), 400

        # Update the status
        success = update_lesson_finalized_status(thread_id, finalized)
        
        if success:
            return jsonify({
                'success': True,
                'message': f'Lesson finalized status updated to {finalized}',
                'thread_id': thread_id,
                'finalized': finalized
            })
        else:
            return jsonify({
                'error': 'Thread not found or no document associated with this thread'
            }), 404

    except Exception as e:
        logger.error(f"Error updating lesson finalized status: {str(e)}")
        return jsonify({'error': f'Failed to update lesson finalized status: {str(e)}'}), 500


@bp.route('/conversation/<int:conversation_id>/thread', methods=['GET'])
@login_required
def get_thread_for_conversation(conversation_id):
    """
    Get the RAG thread_id associated with a conversation.
    Returns thread_id if conversation is a RAG conversation, None otherwise.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Method 1: Check DB for thread with conversation pattern
        expected_thread_id = f"user_{user_id}_conv_{conversation_id}"
        db = get_db()
        thread_row = db.query(RAGThread).filter_by(thread_id=expected_thread_id, user_id=user_id).first()
        if thread_row and thread_row.has_document:
            return jsonify({
                'success': True,
                'is_rag_conversation': True,
                'thread_id': expected_thread_id,
                'has_document': True
            })
        
        # Method 2: Check RAGThread table (DB-based)
        db = get_db()
        try:
            threads = db.query(RAGThread).filter_by(user_id=user_id).all()
            for thread in threads:
                import re
                thread_conv_match = re.search(r'user_\d+_conv_(\d+)', thread.thread_id)
                if thread_conv_match:
                    thread_conv_id = int(thread_conv_match.group(1))
                    if thread_conv_id == conversation_id and thread.has_document:
                        return jsonify({
                            'success': True,
                            'is_rag_conversation': True,
                            'thread_id': thread.thread_id,
                            'has_document': True,
                            'filename': thread.filename
                        })
        except Exception as e:
            logger.warning("Error checking RAGThread for conversation %s: %s", conversation_id, e)
        
        # Not a RAG conversation
        return jsonify({
            'success': True,
            'is_rag_conversation': False,
            'thread_id': None,
            'has_document': False
        })

    except Exception as e:
        logger.error(f"Error getting thread for conversation: {str(e)}")
        return jsonify({'error': f'Failed to get thread: {str(e)}'}), 500


@bp.route('/conversation/<int:conversation_id>/pdf-info', methods=['GET'])
@login_required
def get_pdf_info_for_conversation(conversation_id):
    """
    Get PDF information for a conversation (for tooltip display).
    Returns filename if conversation has a PDF, None otherwise.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Method 1: Check DB for thread with conversation pattern
        expected_thread_id = f"user_{user_id}_conv_{conversation_id}"
        db = get_db()
        thread_row = db.query(RAGThread).filter_by(thread_id=expected_thread_id, user_id=user_id).first()
        if thread_row and thread_row.has_document:
            # Warm up embedding model in background so first query in this chat is fast
            t = threading.Thread(target=warmup_rag_embeddings, daemon=True)
            t.start()
            return jsonify({
                'success': True,
                'has_pdf': True,
                'filename': thread_row.filename or 'Unknown PDF',
                'thread_id': expected_thread_id
            })
        
        # Method 2: Check RAGThread table
        db = get_db()
        try:
            threads = db.query(RAGThread).filter_by(user_id=user_id).all()
            for thread in threads:
                import re
                thread_conv_match = re.search(r'user_\d+_conv_(\d+)', thread.thread_id)
                if thread_conv_match:
                    thread_conv_id = int(thread_conv_match.group(1))
                    if thread_conv_id == conversation_id and thread.has_document:
                        t = threading.Thread(target=warmup_rag_embeddings, daemon=True)
                        t.start()
                        return jsonify({
                            'success': True,
                            'has_pdf': True,
                            'filename': thread.filename or 'Unknown PDF',
                            'thread_id': thread.thread_id
                        })
        except Exception as e:
            logger.warning("Error checking RAGThread for conversation %s: %s", conversation_id, e)
        
        # No PDF found for this conversation
        return jsonify({
            'success': True,
            'has_pdf': False,
            'filename': None,
            'thread_id': None
        })

    except Exception as e:
        logger.error(f"Error getting PDF info for conversation: {str(e)}")
        return jsonify({'error': f'Failed to get PDF info: {str(e)}'}), 500


@bp.route('/thread/<thread_id>', methods=['DELETE'])
@login_required
def delete_thread_route(thread_id):
    """
    Delete a thread and all associated data.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']
        
        # Validate thread_id belongs to this user
        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only delete your own threads.'}), 403

        # Delete thread from RAG service (metadata, etc.)
        result = delete_thread(thread_id)
        
        if not result.get('success'):
            return jsonify({'error': result.get('message', 'Failed to delete thread')}), 500

        # Delete thread from database
        db = get_db()
        try:
            thread = db.query(RAGThread).filter_by(thread_id=thread_id).first()
            if thread:
                db.delete(thread)
                db.commit()
                logger.info(f"Deleted thread {thread_id} from database")
            else:
                logger.warning(f"Thread {thread_id} not found in database, but metadata was deleted")
        except Exception as e:
            logger.error(f"Error deleting thread from database: {str(e)}")
            db.rollback()
            # Continue even if database deletion fails - metadata is already deleted

        return jsonify({
            'success': True,
            'message': result.get('message', 'Thread deleted successfully'),
            'thread_id': thread_id
        })

    except Exception as e:
        logger.error(f"Error deleting thread: {str(e)}", exc_info=True)
        return jsonify({'error': f'Failed to delete thread: {str(e)}'}), 500


def _save_chat_reset_marker(user_id: int, thread_id: str) -> None:
    """Mark the reset in chat history (kept on reset) so chat summaries start after it and a
    reloaded chat shows where the reset happened. Best effort: never fails the reset."""
    try:
        from app.models.models import ConversationModel
        from app.services.conversation_summary_service import CHAT_RESET_MARKER

        conv_id = _conversation_id_from_thread_id(thread_id)
        if conv_id:
            ConversationModel(user_id).save_message(
                conversation_id=conv_id, message=CHAT_RESET_MARKER, role='bot'
            )
    except Exception as exc:
        logger.warning("Could not save the chat reset marker for %s: %s", thread_id, type(exc).__name__)


@bp.route('/thread/<thread_id>/reset', methods=['POST'])
@login_required
def reset_thread_conversation_route(thread_id):
    """
    Reset a thread's conversation: clears the LangGraph checkpointed message
    history so the next message starts fresh, but keeps the uploaded document
    (vectors / file) intact. Used by the "Reset Chat" button.
    """
    try:
        if 'user_id' not in session:
            return jsonify({'error': 'Not authenticated'}), 401

        user_id = session['user_id']

        if not _validate_thread_id(thread_id, user_id):
            return jsonify({'error': 'Access denied. You can only reset your own threads.'}), 403

        lock_wait = float(os.getenv("RAG_CHAT_LOCK_WAIT_SECONDS", "30"))
        chat_lock_handle = acquire_chat_lock(thread_id, lock_wait)
        if chat_lock_handle is None:
            return jsonify({'error': 'Chat is busy. Please try again in a moment.'}), 429
        try:
            if not _validate_thread_id(thread_id, user_id):
                return jsonify({'error': 'Access denied. You can only reset your own threads.'}), 403
            result = reset_thread_conversation(thread_id)
            if not result.get('success'):
                return jsonify({'error': 'Could not reset the chat. Please try again.'}), 500
            _save_chat_reset_marker(user_id, thread_id)
            return jsonify({
                'success': True,
                'message': result.get('message', 'Conversation reset successfully'),
                'thread_id': thread_id
            })
        finally:
            release_chat_lock(chat_lock_handle)

    except Exception as e:
        logger.warning("Error resetting thread conversation: %s", type(e).__name__)
        return jsonify({'error': 'Could not reset the chat. Please try again.'}), 500

