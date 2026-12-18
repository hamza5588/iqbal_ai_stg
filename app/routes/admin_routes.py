"""
Admin routes for system management
Provides comprehensive admin functionality including user management,
RAG prompt management, coupon management, and lesson management.
"""
from flask import Blueprint, request, jsonify, session, render_template, send_file
from app.utils.auth import login_required
from app.rbac.decorators import admin_only
from app.models import UserModel
from app.models.models import LessonModel
from app.utils.db import get_db
from app.utils.passwords import hash_password, password_problem
from app.utils.schools import school_name_problem
import re
from app.models.database_models import (
    User as DBUser,
    UserDocument,
    Coupon,
    CouponRedemption,
    Lesson as DBLesson,
    UserPrompt,
    RAGPrompt,
    SystemSettings,
    UserSettings,
    LLMUsageEvent,
    LLMModelPricing,
)
from app.utils.rag_service import (
    ANSWER_QUALITY_GATE_SETTING_KEY,
    DEFAULT_RAG_CHAT_SYSTEM_BODY_NO_PDF,
    DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF,
    RAG_SYSTEM_SETTING_KEY_NO_PDF,
    RAG_SYSTEM_SETTING_KEY_WITH_PDF,
    RAG_SUBJECT_TOOL_INSTRUCTIONS,
    _answer_quality_gate_enabled,
)
from app.utils import subject_prompts
from sqlalchemy import or_, func, desc, cast, Date
from datetime import datetime, timedelta
from decimal import Decimal
import logging
import os

logger = logging.getLogger(__name__)
bp = Blueprint('admin', __name__, url_prefix='/admin')


def _estimate_tokens_rough(text: str) -> int:
    """Conservative token estimate (~4 characters per token) for admin prompt limits."""
    if not text:
        return 0
    return max(0, len(text) // 4)


def get_rag_admin_system_prompt_limits() -> dict:
    """
    Token budget for admin-edited RAG system bodies.

    Groq model docs (e.g. openai/gpt-oss-120b) list CONTEXT WINDOW 131,072 — same model limit on free vs paid;
    paid tiers mainly increase throughput (TPM/RPM), not context size.

    We reserve space for: completion, multi-turn history + tool messages, user custom RAG prompt (~300 words),
    and misc overhead so admin prompts cannot consume the full window.
    """
    context = int(os.getenv("GROQ_MODEL_CONTEXT_WINDOW_TOKENS", "131072"))
    reserved_out = int(os.getenv("RAG_RESERVED_OUTPUT_TOKENS", "8192"))
    reserved_history = int(os.getenv("RAG_RESERVED_HISTORY_TOKENS", "52000"))
    reserved_user_custom = int(os.getenv("RAG_RESERVED_USER_RAG_PROMPT_TOKENS", "800"))
    reserved_misc = int(os.getenv("RAG_RESERVED_MISC_TOKENS", "8192"))
    max_body = context - reserved_out - reserved_history - reserved_user_custom - reserved_misc
    max_body = max(4096, int(max_body))
    return {
        "context_window_tokens": context,
        "reserved_output_tokens": reserved_out,
        "reserved_history_tokens": reserved_history,
        "reserved_user_custom_rag_prompt_tokens": reserved_user_custom,
        "reserved_misc_tokens": reserved_misc,
        "max_system_body_tokens_estimated": max_body,
        "doc_note": (
            "Based on Groq model context limits (e.g. GPT-OSS 120B: 131,072 tokens — "
            "see console.groq.com/docs/model/openai-gpt-oss-120b). Paid plan increases rate limits, not context window."
        ),
    }


def is_admin():
    """Check if current user is admin"""
    if 'user_id' not in session:
        return False
    try:
        user_model = UserModel(session['user_id'])
        return user_model.is_admin()
    except:
        return False


# ==================== TARGET PDF QUESTION BANK REVIEW ====================

@bp.route('/target-bank')
@login_required
@admin_only
def target_bank_review():
    """Review extracted Target PDF MCQs (page preview, rendering, checks) before publishing."""
    return render_template('admin/target_bank_review.html')


# ==================== DASHBOARD ====================

@bp.route('/')
@login_required
@admin_only
def dashboard():
    """Admin dashboard"""
    try:
        db = get_db()
        
        # Get statistics
        total_users = db.query(DBUser).count()
        total_teachers = db.query(DBUser).filter(DBUser.role == 'teacher').count()
        total_students = db.query(DBUser).filter(DBUser.role == 'student').count()
        total_lessons = db.query(DBLesson).count()
        total_documents = db.query(UserDocument).count()
        total_coupons = db.query(Coupon).count()
        
        stats = {
            'total_users': total_users,
            'total_teachers': total_teachers,
            'total_students': total_students,
            'total_lessons': total_lessons,
            'total_documents': total_documents,
            'total_coupons': total_coupons
        }
        
        return render_template('admin/dashboard.html', stats=stats)
    except Exception as e:
        logger.error(f"Error loading admin dashboard: {str(e)}", exc_info=True)
        return render_template('admin/dashboard.html', stats={
            'total_users': 0,
            'total_teachers': 0,
            'total_students': 0,
            'total_lessons': 0,
            'total_documents': 0,
            'total_coupons': 0
        }, error=str(e))


# ==================== USER MANAGEMENT ====================

SUBSCRIPTION_TIERS = ('free', 'pro', 'pro_plus')
_EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
_NON_GRADE_STANDARDS = {'', 'n/a', 'college', 'university', 'other'}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ''


def _int_arg(name: str, default: int, lo: int, hi: int) -> int:
    """Query-string integer clamped to [lo, hi]; garbage falls back to the default."""
    try:
        return max(lo, min(hi, int(request.args.get(name, default))))
    except (TypeError, ValueError):
        return default


def _username_problem(username: str) -> str:
    if not username:
        return 'Username is required'
    if len(username) > 80:
        return 'Username must be 80 characters or fewer'
    return ''


def _email_problem(email: str) -> str:
    if not email:
        return 'Email is required'
    if len(email) > 255 or not _EMAIL_RE.match(email):
        return 'Enter a valid email address'
    return ''


def _name_problem(name: str, required: bool = False) -> str:
    if required and not name:
        return 'Name is required'
    if len(name) > 255:
        return 'Name must be 255 characters or fewer'
    return ''


def _class_standard_problem(value: str, role: str) -> str:
    """Students need a real grade (it selects their diagnostic); teachers may list several."""
    from app.services.lms.grade_utils import normalize_grade, parse_teaching_grades
    if len(value) > 100:
        return 'Class standard is too long'
    if value.lower() in _NON_GRADE_STANDARDS:
        return ''
    ok = bool(parse_teaching_grades(value)) if role == 'teacher' else normalize_grade(value) is not None
    return '' if ok else 'Class standard must be a grade from 1 to 12 (e.g. 9 or 9th)'


def _is_last_admin(db, user) -> bool:
    return db.query(DBUser).filter(DBUser.role == 'admin', DBUser.id != user.id).count() == 0

@bp.route('/users', methods=['GET'])
@login_required
@admin_only
def list_users():
    """List all users with filtering"""
    try:
        db = get_db()
        role_filter = request.args.get('role', 'all')  # all, teacher, student, admin
        search = request.args.get('search', '').strip()
        page = _int_arg('page', 1, 1, 100000)
        per_page = _int_arg('per_page', 50, 1, 200)

        query = db.query(DBUser)

        # Apply role filter
        if role_filter != 'all':
            query = query.filter(DBUser.role == role_filter)

        # Apply search filter (the term is literal: % and _ are not wildcards)
        if search:
            like = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
            query = query.filter(
                or_(
                    DBUser.username.ilike(like, escape='\\'),
                    DBUser.useremail.ilike(like, escape='\\'),
                    DBUser.full_name.ilike(like, escape='\\'),
                    DBUser.school_name.ilike(like, escape='\\'),
                )
            )
        
        # Get total count
        total = query.count()
        
        # Paginate
        users = query.order_by(DBUser.id.desc()).offset((page - 1) * per_page).limit(per_page).all()
        
        users_list = []
        for user in users:
            users_list.append({
                'id': user.id,
                'username': user.username,
                'full_name': user.full_name or user.username,
                'school_name': user.school_name or '',
                'useremail': user.useremail,
                'role': user.role,
                'class_standard': user.class_standard or '',
                'medium': user.medium or '',
                'subscription_tier': user.subscription_tier or 'free',
                'is_active': bool(user.is_active),
                'approval_status': user.approval_status or 'approved',
                'created_at': user.created_at.isoformat() if user.created_at else None
            })
        
        return jsonify({
            'success': True,
            'users': users_list,
            'total': total,
            'page': page,
            'per_page': per_page,
            'total_pages': (total + per_page - 1) // per_page
        })
    except Exception as e:
        logger.error(f"Error listing users: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/users', methods=['POST'])
@login_required
@admin_only
def create_user():
    """Create a new user account"""
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'A JSON body is required'}), 400
        username = _text(data.get('username'))
        full_name = _text(data.get('full_name') or data.get('name')) or username
        school_name = data.get('school_name')
        useremail = _text(data.get('useremail'))
        password = data.get('password') if isinstance(data.get('password'), str) else ''
        role = _text(data.get('role')) or 'student'
        class_standard = _text(data.get('class_standard'))
        medium = _text(data.get('medium'))

        # Validation
        if not username or not useremail or not password.strip():
            return jsonify({'success': False, 'error': 'Username, email, and password are required'}), 400

        if role not in ['student', 'teacher', 'admin']:
            return jsonify({'success': False, 'error': 'Invalid role'}), 400

        problem = (
            _username_problem(username) or _email_problem(useremail) or password_problem(password)
            or _name_problem(full_name) or school_name_problem(school_name)
            or _class_standard_problem(class_standard, role)
        )
        if problem:
            return jsonify({'success': False, 'error': problem}), 400

        # Check if user already exists
        db = get_db()
        existing = db.query(DBUser).filter(
            or_(DBUser.username == username, DBUser.useremail == useremail)
        ).first()
        
        if existing:
            return jsonify({'success': False, 'error': 'Username or email already exists'}), 400
        
        # Create user
        user_id = UserModel.create_user(
            username=username,
            useremail=useremail,
            password=password,
            class_standard=class_standard,
            medium=medium,
            groq_api_key='',
            role=role,
            full_name=full_name or username,
            school_name=school_name.strip(),
        )
        
        return jsonify({
            'success': True,
            'message': 'User created successfully',
            'user_id': user_id
        })
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Error creating user: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== ACCOUNT APPROVALS ====================
# Self-registered accounts start approval_status='pending' and is_active=False;
# they cannot log in until an admin approves them here.

APPROVAL_STATUSES = ('pending', 'approved', 'rejected')


@bp.route('/approvals', methods=['GET'])
@login_required
@admin_only
def list_approvals():
    """List self-registered accounts by approval status (default: pending)."""
    try:
        db = get_db()
        status = request.args.get('status', 'pending')
        if status not in APPROVAL_STATUSES:
            return jsonify({'success': False, 'error': 'Invalid status'}), 400
        users = (db.query(DBUser)
                 .filter(DBUser.approval_status == status)
                 .order_by(DBUser.id.desc())
                 .limit(500).all())
        pending_count = db.query(DBUser).filter(DBUser.approval_status == 'pending').count()
        return jsonify({
            'success': True,
            'status': status,
            'pending_count': pending_count,
            'users': [{
                'id': u.id,
                'username': u.username,
                'full_name': u.full_name or u.username,
                'school_name': u.school_name or '',
                'useremail': u.useremail,
                'role': u.role,
                'class_standard': u.class_standard or '',
                'medium': u.medium or '',
                'is_active': bool(u.is_active),
                'approval_status': u.approval_status,
                'created_at': u.created_at.isoformat() if u.created_at else None,
            } for u in users],
        })
    except Exception as e:
        logger.error(f"Error listing approvals: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


def _set_approval(user_id, status):
    db = get_db()
    try:
        user = db.query(DBUser).filter(DBUser.id == user_id).first()
        if not user:
            return jsonify({'success': False, 'error': 'User not found'}), 404
        if user.role == 'admin':
            return jsonify({'success': False, 'error': 'Admin accounts are not managed here'}), 400
        user.approval_status = status
        user.is_active = (status == 'approved')
        db.commit()
        logger.info("Admin %s set approval_status=%s for user %s (%s)",
                    session.get('user_id'), status, user.id, user.useremail)
        return jsonify({'success': True, 'message': f'Account {status}'})
    except Exception as e:
        logger.error(f"Error updating approval for user {user_id}: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/users/<int:user_id>/approve', methods=['POST'])
@login_required
@admin_only
def approve_user(user_id):
    """Approve a self-registered account so it can log in."""
    return _set_approval(user_id, 'approved')


@bp.route('/users/<int:user_id>/reject', methods=['POST'])
@login_required
@admin_only
def reject_user(user_id):
    """Reject a self-registered account; it stays unable to log in."""
    return _set_approval(user_id, 'rejected')


@bp.route('/users/<int:user_id>', methods=['GET'])
@login_required
@admin_only
def get_user(user_id):
    """Get a single user by ID"""
    try:
        db = get_db()
        user = db.query(DBUser).filter(DBUser.id == user_id).first()
        
        if not user:
            return jsonify({'success': False, 'error': 'User not found'}), 404
        
        return jsonify({
            'success': True,
            'user': {
                'id': user.id,
                'username': user.username,
                'full_name': user.full_name or user.username,
                'school_name': user.school_name or '',
                'useremail': user.useremail,
                'role': user.role,
                'class_standard': user.class_standard or '',
                'medium': user.medium or '',
                'subscription_tier': user.subscription_tier or 'free',
                'created_at': user.created_at.isoformat() if user.created_at else None
            }
        })
    except Exception as e:
        logger.error(f"Error getting user: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/users/<int:user_id>', methods=['PUT'])
@login_required
@admin_only
def update_user(user_id):
    """Update user account"""
    db = get_db()
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({'success': False, 'error': 'A JSON body is required'}), 400
        user = db.query(DBUser).filter(DBUser.id == user_id).first()

        if not user:
            return jsonify({'success': False, 'error': 'User not found'}), 404

        # Validate everything first so a bad field never half-applies the update.
        new_role = _text(data['role']) if 'role' in data else user.role
        if new_role not in ['student', 'teacher', 'admin']:
            return jsonify({'success': False, 'error': 'Invalid role'}), 400
        if user.role == 'admin' and new_role != 'admin' and _is_last_admin(db, user):
            return jsonify({'success': False, 'error': 'Cannot change the role of the last admin account'}), 400
        problem = ''
        if 'username' in data:
            problem = problem or _username_problem(_text(data['username']))
            clash = db.query(DBUser.id).filter(DBUser.username == _text(data['username']), DBUser.id != user_id).first()
            problem = problem or ('Username already exists' if clash else '')
        if 'useremail' in data:
            problem = problem or _email_problem(_text(data['useremail']))
            clash = db.query(DBUser.id).filter(DBUser.useremail == _text(data['useremail']), DBUser.id != user_id).first()
            problem = problem or ('Email already exists' if clash else '')
        if 'full_name' in data:
            problem = problem or _name_problem(_text(data['full_name']), required=True)
        if 'school_name' in data:
            # Existing accounts may predate school collection; retain edit access.
            problem = problem or school_name_problem(data['school_name'], required=bool(user.school_name))
        if data.get('password'):
            problem = problem or password_problem(str(data['password']))
        if 'class_standard' in data:
            problem = problem or _class_standard_problem(_text(data['class_standard']), new_role)
        if 'subscription_tier' in data and data['subscription_tier'] not in SUBSCRIPTION_TIERS:
            problem = problem or 'Invalid subscription tier'
        if problem:
            return jsonify({'success': False, 'error': problem}), 400

        # Update fields
        if 'username' in data:
            user.username = _text(data['username'])
        if 'full_name' in data:
            user.full_name = _text(data['full_name'])
        if 'school_name' in data:
            user.school_name = _text(data['school_name']) or None
        if 'useremail' in data:
            user.useremail = _text(data['useremail'])
        if data.get('password'):
            user.password = hash_password(str(data['password']))
        user.role = new_role
        if 'class_standard' in data:
            user.class_standard = _text(data['class_standard'])
        if 'medium' in data:
            user.medium = _text(data['medium'])
        if 'subscription_tier' in data:
            user.subscription_tier = data['subscription_tier']

        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'User updated successfully'
        })
    except Exception as e:
        logger.error(f"Error updating user: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/users/<int:user_id>', methods=['DELETE'])
@login_required
@admin_only
def delete_user(user_id):
    """Delete user account"""
    db = get_db()
    try:
        user = db.query(DBUser).filter(DBUser.id == user_id).first()

        if not user:
            return jsonify({'success': False, 'error': 'User not found'}), 404

        # An admin can never remove themselves or the last remaining admin.
        if user.id == session.get('user_id'):
            return jsonify({'success': False, 'error': 'You cannot delete your own account'}), 400
        if user.role == 'admin' and _is_last_admin(db, user):
            return jsonify({'success': False, 'error': 'Cannot delete the last admin account'}), 400

        # Classes and assignments cascade from the teacher row and would take the students'
        # enrolments and submission records with them. Hand them to the admin doing the
        # deletion instead, so student data outlives the teacher account.
        kept = {'classes': 0, 'assignments': 0}
        if user.role == 'teacher':
            from app.models.lms_models import Assignment, SchoolClass
            kept['classes'] = db.query(SchoolClass).filter(SchoolClass.teacher_id == user.id).update(
                {SchoolClass.teacher_id: session['user_id']}, synchronize_session=False)
            kept['assignments'] = db.query(Assignment).filter(Assignment.teacher_id == user.id).update(
                {Assignment.teacher_id: session['user_id']}, synchronize_session=False)
            db.flush()
            db.expire(user)

        db.delete(user)
        db.commit()

        message = 'User deleted successfully'
        if kept['classes'] or kept['assignments']:
            message += (f". {kept['classes']} class(es) and {kept['assignments']} assignment(s) with their "
                        "student records were kept and transferred to your account")
        return jsonify({
            'success': True,
            'message': message,
            'transferred': kept,
        })
    except Exception as e:
        logger.error(f"Error deleting user: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/users/<int:user_id>/change-password', methods=['POST'])
@login_required
@admin_only
def change_user_password(user_id):
    """Change user password"""
    db = get_db()
    try:
        data = request.get_json(silent=True) or {}
        new_password = data.get('password') if isinstance(data.get('password'), str) else ''

        problem = password_problem(new_password)
        if problem:
            return jsonify({'success': False, 'error': problem}), 400

        user = db.query(DBUser).filter(DBUser.id == user_id).first()

        if not user:
            return jsonify({'success': False, 'error': 'User not found'}), 404

        user.password = hash_password(new_password)
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'Password changed successfully'
        })
    except Exception as e:
        logger.error(f"Error changing password: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== PDF/DOCUMENT MANAGEMENT ====================

@bp.route('/documents', methods=['GET'])
@login_required
@admin_only
def list_documents():
    """List all documents with filtering"""
    try:
        db = get_db()
        user_id = request.args.get('user_id', type=int)
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 50))
        
        query = db.query(UserDocument)
        
        if user_id:
            query = query.filter(UserDocument.user_id == user_id)
        
        total = query.count()
        documents = query.order_by(UserDocument.uploaded_at.desc()).offset((page - 1) * per_page).limit(per_page).all()
        
        docs_list = []
        for doc in documents:
            user = db.query(DBUser).filter(DBUser.id == doc.user_id).first()
            docs_list.append({
                'id': doc.id,
                'user_id': doc.user_id,
                'username': user.username if user else 'Unknown',
                'file_name': doc.file_name,
                'file_size': doc.file_size,
                'file_type': doc.file_type,
                'processed': doc.processed,
                'uploaded_at': doc.uploaded_at.isoformat() if doc.uploaded_at else None
            })
        
        return jsonify({
            'success': True,
            'documents': docs_list,
            'total': total,
            'page': page,
            'per_page': per_page
        })
    except Exception as e:
        logger.error(f"Error listing documents: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/documents/<int:doc_id>', methods=['DELETE'])
@login_required
@admin_only
def delete_document(doc_id):
    """Delete a document"""
    try:
        db = get_db()
        doc = db.query(UserDocument).filter(UserDocument.id == doc_id).first()
        
        if not doc:
            return jsonify({'success': False, 'error': 'Document not found'}), 404
        
        # Delete file from filesystem if it exists
        if doc.file_path and os.path.exists(doc.file_path):
            try:
                os.remove(doc.file_path)
            except Exception as e:
                logger.warning(f"Error deleting file {doc.file_path}: {str(e)}")
        
        db.delete(doc)
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'Document deleted successfully'
        })
    except Exception as e:
        logger.error(f"Error deleting document: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== RAG / PDF CHAT SYSTEM PROMPT (system_settings) ====================

def _upsert_or_delete_system_text(db, key: str, value: str, user_id: int, description: str = None):
    """Persist non-empty text; delete row if value is empty (revert to app default)."""
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    cleaned = (value or "").strip()
    if not cleaned:
        if row:
            db.delete(row)
        return
    if row:
        row.value = cleaned
        row.updated_at = datetime.utcnow()
        row.updated_by = user_id
        if description is not None:
            row.description = description
    else:
        db.add(
            SystemSettings(
                key=key,
                value=cleaned,
                description=description,
                updated_by=user_id,
            )
        )


# Admin prompt fields: (request/response field, setting base key, label). Mathematics is the
# default subject and keeps both of its fields exactly as before subjects existed. Every other
# subject has only its own teaching prompt for PDF chat; the tool instructions are added to it in
# code (RAG_SUBJECT_TOOL_INSTRUCTIONS), and without one it uses the Mathematics prompt.
_MATH_PROMPT_FIELDS = (
    ("prompt_with_pdf", RAG_SYSTEM_SETTING_KEY_WITH_PDF, "When a PDF is uploaded"),
    ("prompt_no_pdf", RAG_SYSTEM_SETTING_KEY_NO_PDF, "When no PDF is uploaded"),
)
_SUBJECT_PROMPT_FIELDS = (
    ("prompt_with_pdf", RAG_SYSTEM_SETTING_KEY_WITH_PDF, "Teaching prompt"),
)
_RAG_PROMPT_DEFAULTS = {
    "prompt_with_pdf": DEFAULT_RAG_CHAT_SYSTEM_BODY_WITH_PDF,
    "prompt_no_pdf": DEFAULT_RAG_CHAT_SYSTEM_BODY_NO_PDF,
}


def _rag_prompt_fields(subject: str):
    return _MATH_PROMPT_FIELDS if subject == subject_prompts.FALLBACK_SUBJECT else _SUBJECT_PROMPT_FIELDS


def _rag_prompt_max_tokens(subject: str, limits) -> int:
    """Admin text budget. A subject's own prompt also carries the code-owned tool block."""
    max_tok = limits["max_system_body_tokens_estimated"]
    if subject != subject_prompts.FALLBACK_SUBJECT:
        max_tok -= _estimate_tokens_rough(RAG_SUBJECT_TOOL_INSTRUCTIONS)
    return max(0, max_tok)


def _rag_prompt_subject(raw):
    """(subject, error). A missing subject means Mathematics (older clients sent none)."""
    if raw is None or str(raw).strip() == "":
        return subject_prompts.FALLBACK_SUBJECT, None
    subject = subject_prompts.normalize_subject(raw)
    if not subject:
        return None, f"Unknown subject: {raw}"
    return subject, None


def _rag_prompt_keys(base_key: str, subject: str):
    """Setting keys one subject field is written to. Mathematics also keeps the legacy global
    row in step, so the pre-subject code (rollback) still reads the current Mathematics prompt."""
    keys = [subject_prompts.subject_key(base_key, subject)]
    if subject == subject_prompts.FALLBACK_SUBJECT and base_key in subject_prompts.LEGACY_GLOBAL_KEYS:
        keys.append(base_key)
    return keys


def _rag_subject_statuses(db):
    """Per subject: 'default' (Mathematics), 'own' (has its own prompt) or 'math' (uses Mathematics)."""
    statuses = {}
    for value, _label in subject_prompts.SUBJECTS:
        if value == subject_prompts.FALLBACK_SUBJECT:
            statuses[value] = "default"
            continue
        _text, source = subject_prompts.resolve_subject_setting(db, RAG_SYSTEM_SETTING_KEY_WITH_PDF, value)
        statuses[value] = "own" if source == "subject" else "math"
    return statuses


@bp.route('/prompt/rag', methods=['GET'])
@login_required
@admin_only
def get_rag_system_prompt():
    """Admin system prompts for one subject (?subject=, default Mathematics).

    Mathematics returns its stored prompts or the built-in defaults (as before subjects).
    Another subject returns only its own teaching prompt ('' when it uses Mathematics)."""
    try:
        subject, err = _rag_prompt_subject(request.args.get('subject'))
        if err:
            return jsonify({'success': False, 'error': err, 'code': 'UNKNOWN_SUBJECT'}), 400
        db = get_db()
        subject_prompts.migrate_global_prompts_to_math(db)
        is_math = subject == subject_prompts.FALLBACK_SUBJECT

        payload = {}
        sources = {}
        updated_at = None
        for field, base_key, _label in _rag_prompt_fields(subject):
            text, source = subject_prompts.resolve_subject_setting(db, base_key, subject)
            if source == "legacy_global":
                source = "subject"  # not migrated yet: the global rows are the Mathematics prompts
            if source != "subject":
                text = _RAG_PROMPT_DEFAULTS[field] if is_math else ""
            payload[field] = text or ""
            sources[field] = "subject" if source == "subject" else ("default" if is_math else "math_fallback")
            if source == "subject":
                row = db.query(SystemSettings).filter(
                    SystemSettings.key.in_(_rag_prompt_keys(base_key, subject))
                ).order_by(SystemSettings.updated_at.desc()).first()
                if row and row.updated_at and (updated_at is None or row.updated_at > updated_at):
                    updated_at = row.updated_at

        limits = get_rag_admin_system_prompt_limits()
        return jsonify({
            'success': True,
            'subject': subject,
            'subject_label': subject_prompts.subject_label(subject),
            'is_default_subject': is_math,
            'subjects': [{'value': v, 'label': l} for v, l in subject_prompts.SUBJECTS],
            'subject_statuses': _rag_subject_statuses(db),
            'fallback_subject': subject_prompts.FALLBACK_SUBJECT,
            **payload,
            'sources': sources,
            'using_defaults_with_pdf': sources['prompt_with_pdf'] != 'subject',
            'using_defaults_no_pdf': sources.get('prompt_no_pdf', 'default') != 'subject',
            'updated_at': updated_at.isoformat() if updated_at else None,
            'limits': limits,
            'max_prompt_tokens': _rag_prompt_max_tokens(subject, limits),
            'estimated_tokens': {
                'with_pdf': _estimate_tokens_rough(payload['prompt_with_pdf']),
                'no_pdf': _estimate_tokens_rough(payload.get('prompt_no_pdf', '')),
            },
        })
    except Exception as e:
        logger.error(f"Error getting RAG system prompt: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/prompt/rag', methods=['POST'])
@login_required
@admin_only
def set_rag_system_prompt():
    """Save one subject's prompts. Only fields present in the body change; an empty string removes
    the override (Mathematics then uses the built-in default, another subject uses Mathematics)."""
    db = None
    try:
        data = request.get_json(silent=True) or {}
        subject, err = _rag_prompt_subject(data.get('subject'))
        if err:
            return jsonify({'success': False, 'error': err, 'code': 'UNKNOWN_SUBJECT'}), 400

        limits = get_rag_admin_system_prompt_limits()
        max_tok = _rag_prompt_max_tokens(subject, limits)
        fields = _rag_prompt_fields(subject)

        for field_name, _base_key, label in fields:
            text = data.get(field_name)
            if not isinstance(text, str) or not text.strip():
                continue
            est = _estimate_tokens_rough(text)
            if est > max_tok:
                # Never truncate: the admin must shorten the prompt.
                return jsonify({
                    'success': False,
                    'error': (
                        f'The {subject_prompts.subject_label(subject)} prompt ("{label}") is too long: '
                        f'about {est:,} tokens (~4 characters per token), the limit is {max_tok:,}. '
                        f'Please reduce the prompt size so the AI still has room for the chat, the PDF '
                        f'and its answer. Nothing was saved.'
                    ),
                    'code': 'RAG_PROMPT_TOO_LONG',
                    'field': field_name,
                    'subject': subject,
                    'estimated_tokens': est,
                    'max_system_body_tokens_estimated': max_tok,
                    'limits': limits,
                }), 400

        db = get_db()
        subject_prompts.migrate_global_prompts_to_math(db)
        label_s = subject_prompts.subject_label(subject)
        for field_name, base_key, label in fields:
            if field_name not in data:
                continue
            for key in _rag_prompt_keys(base_key, subject):
                _upsert_or_delete_system_text(
                    db,
                    key,
                    data.get(field_name) if isinstance(data.get(field_name), str) else '',
                    session['user_id'],
                    description=f'{label} system prompt ({label_s})'
                    + (' - placeholders {filename}, {page_info}, {thread_id}'
                       if subject == subject_prompts.FALLBACK_SUBJECT and base_key == RAG_SYSTEM_SETTING_KEY_WITH_PDF
                       else ''),
                )
        db.commit()

        return jsonify({'success': True, 'subject': subject,
                        'message': f'Prompt for {label_s} saved'})
    except Exception as e:
        logger.error(f"Error saving RAG system prompt: {str(e)}")
        if db is not None:
            db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/prompt/rag', methods=['DELETE'])
@login_required
@admin_only
def delete_rag_system_prompt():
    """Remove one subject's stored prompts (?subject=, default Mathematics). Another subject then
    uses Mathematics; Mathematics uses the built-in defaults."""
    db = None
    try:
        subject, err = _rag_prompt_subject(request.args.get('subject'))
        if err:
            return jsonify({'success': False, 'error': err, 'code': 'UNKNOWN_SUBJECT'}), 400
        db = get_db()
        subject_prompts.migrate_global_prompts_to_math(db)
        # Both chat fields, so no hidden per-subject row is left behind.
        for _field, base_key, _label in _MATH_PROMPT_FIELDS:
            for key in _rag_prompt_keys(base_key, subject):
                row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
                if row:
                    db.delete(row)
        db.commit()
        return jsonify({'success': True, 'subject': subject,
                        'message': f'Prompt for {subject_prompts.subject_label(subject)} reset'})
    except Exception as e:
        logger.error(f"Error deleting RAG system prompt: {str(e)}")
        if db is not None:
            db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/coupons', methods=['GET'])
@login_required
@admin_only
def list_coupons():
    """List all coupons"""
    try:
        db = get_db()
        coupons = db.query(Coupon).order_by(Coupon.created_at.desc()).all()
        
        coupons_list = []
        for coupon in coupons:
            coupons_list.append({
                'id': coupon.id,
                'code': coupon.code,
                'subscription_tier': coupon.subscription_tier,
                'description': coupon.description,
                'max_uses': coupon.max_uses,
                'used_count': coupon.used_count,
                'expires_at': coupon.expires_at.isoformat() if coupon.expires_at else None,
                'is_active': coupon.is_active,
                'created_at': coupon.created_at.isoformat() if coupon.created_at else None
            })
        
        return jsonify({
            'success': True,
            'coupons': coupons_list
        })
    except Exception as e:
        logger.error(f"Error listing coupons: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/coupons', methods=['POST'])
@login_required
@admin_only
def create_coupon():
    """Create a new coupon"""
    try:
        data = request.json
        code = data.get('code', '').strip().upper()
        subscription_tier = data.get('subscription_tier', 'pro').strip()
        description = data.get('description', '').strip()
        max_uses = data.get('max_uses')
        expires_at_str = data.get('expires_at')
        
        if not code:
            return jsonify({'success': False, 'error': 'Coupon code is required'}), 400
        
        if subscription_tier not in ['pro', 'pro_plus']:
            return jsonify({'success': False, 'error': 'Invalid subscription tier'}), 400
        
        db = get_db()
        
        # Check if coupon already exists
        existing = db.query(Coupon).filter(Coupon.code == code).first()
        if existing:
            return jsonify({'success': False, 'error': 'Coupon code already exists'}), 400
        
        # Parse expiration date
        expires_at = None
        if expires_at_str:
            try:
                expires_at = datetime.fromisoformat(expires_at_str.replace('Z', '+00:00'))
            except:
                return jsonify({'success': False, 'error': 'Invalid expiration date format'}), 400
        
        # Create coupon
        coupon = Coupon(
            code=code,
            subscription_tier=subscription_tier,
            description=description,
            max_uses=max_uses if max_uses else None,
            expires_at=expires_at,
            is_active=True,
            created_by=session['user_id']
        )
        
        db.add(coupon)
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'Coupon created successfully',
            'coupon': {
                'id': coupon.id,
                'code': coupon.code,
                'subscription_tier': coupon.subscription_tier
            }
        })
    except Exception as e:
        logger.error(f"Error creating coupon: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/coupons/<int:coupon_id>', methods=['DELETE'])
@login_required
@admin_only
def delete_coupon(coupon_id):
    """Delete a coupon"""
    try:
        db = get_db()
        coupon = db.query(Coupon).filter(Coupon.id == coupon_id).first()
        
        if not coupon:
            return jsonify({'success': False, 'error': 'Coupon not found'}), 404
        
        db.delete(coupon)
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'Coupon deleted successfully'
        })
    except Exception as e:
        logger.error(f"Error deleting coupon: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== LESSON MANAGEMENT ====================

@bp.route('/lessons', methods=['GET'])
@login_required
@admin_only
def list_lessons():
    """List all lessons"""
    try:
        db = get_db()
        teacher_id = request.args.get('teacher_id', type=int)
        page = int(request.args.get('page', 1))
        per_page = int(request.args.get('per_page', 50))
        
        query = db.query(DBLesson)
        
        if teacher_id:
            query = query.filter(DBLesson.teacher_id == teacher_id)
        
        total = query.count()
        lessons = query.order_by(DBLesson.created_at.desc()).offset((page - 1) * per_page).limit(per_page).all()
        
        lessons_list = []
        for lesson in lessons:
            teacher = db.query(DBUser).filter(DBUser.id == lesson.teacher_id).first()
            lessons_list.append({
                'id': lesson.id,
                'title': lesson.title,
                'teacher_id': lesson.teacher_id,
                'teacher_name': teacher.username if teacher else 'Unknown',
                'created_at': lesson.created_at.isoformat() if lesson.created_at else None
            })
        
        return jsonify({
            'success': True,
            'lessons': lessons_list,
            'total': total,
            'page': page,
            'per_page': per_page
        })
    except Exception as e:
        logger.error(f"Error listing lessons: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/lessons/<int:lesson_id>', methods=['DELETE'])
@login_required
@admin_only
def delete_lesson(lesson_id):
    """Delete a lesson"""
    try:
        db = get_db()
        lesson = db.query(DBLesson).filter(DBLesson.id == lesson_id).first()
        
        if not lesson:
            return jsonify({'success': False, 'error': 'Lesson not found'}), 404
        
        db.delete(lesson)
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'Lesson deleted successfully'
        })
    except Exception as e:
        logger.error(f"Error deleting lesson: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/lessons/create-as-teacher', methods=['POST'])
@login_required
@admin_only
def create_lesson_as_teacher():
    """Create a lesson using a teacher's account (admin can create lessons as any teacher)"""
    try:
        data = request.json
        teacher_id = data.get('teacher_id', type=int)
        
        if not teacher_id:
            return jsonify({'success': False, 'error': 'Teacher ID is required'}), 400
        
        db = get_db()
        teacher = db.query(DBUser).filter(
            DBUser.id == teacher_id,
            DBUser.role == 'teacher'
        ).first()
        
        if not teacher:
            return jsonify({'success': False, 'error': 'Teacher not found'}), 404
        
        # Temporarily set session to teacher's ID for lesson creation
        # This allows admin to create lessons as that teacher
        original_user_id = session.get('user_id')
        session['user_id'] = teacher_id
        
        try:
            # Use the lesson creation endpoint logic
            # You'll need to adapt this based on your lesson creation logic
            # For now, return a message indicating this feature needs implementation
            return jsonify({
                'success': True,
                'message': 'Lesson creation as teacher feature - redirect to lesson creation with teacher context',
                'teacher_id': teacher_id,
                'teacher_name': teacher.username
            })
        finally:
            # Restore original session
            session['user_id'] = original_user_id
            
    except Exception as e:
        logger.error(f"Error creating lesson as teacher: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== SYSTEM SETTINGS MANAGEMENT ====================

@bp.route('/settings/llm-provider', methods=['GET'])
@login_required
def get_llm_provider():
    """Get current LLM provider setting (accessible to all authenticated users for UI display)"""
    """Get current LLM provider setting"""
    try:
        db = get_db()
        setting = db.query(SystemSettings).filter(SystemSettings.key == 'llm_provider').first()
        
        if setting:
            return jsonify({
                'success': True,
                'provider': setting.value
            })
        else:
            # Default to OpenAI if not set
            return jsonify({
                'success': True,
                'provider': 'openai'
            })
    except Exception as e:
        logger.error(f"Error getting LLM provider: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/settings/llm-provider', methods=['POST'])
@login_required
@admin_only
def set_llm_provider():
    """Set LLM provider (openai or groq) - DEPRECATED: Use /settings/llm instead"""
    try:
        data = request.json
        provider = data.get('provider', '').strip().upper()
        
        if provider not in ['OPENAI', 'GROQ']:
            return jsonify({'success': False, 'error': 'Provider must be "OPENAI" or "GROQ"'}), 400
        
        db = get_db()
        setting = db.query(SystemSettings).filter(SystemSettings.key == 'active_provider').first()
        
        if setting:
            setting.value = provider
            setting.updated_at = datetime.utcnow()
            setting.updated_by = session['user_id']
        else:
            setting = SystemSettings(
                key='active_provider',
                value=provider,
                description='Active LLM Provider: OPENAI or GROQ',
                updated_by=session['user_id']
            )
            db.add(setting)
        
        db.commit()
        
        return jsonify({
            'success': True,
            'message': f'LLM provider set to {provider}',
            'provider': provider
        })
    except Exception as e:
        logger.error(f"Error setting LLM provider: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== LLM SETTINGS MANAGEMENT ====================

@bp.route('/settings/llm', methods=['GET'])
@login_required
@admin_only
def get_llm_settings():
    """Get all LLM settings (admin only)"""
    try:
        from app.utils.encryption import mask_api_key
        from app.utils.llm_models import get_groq_available_models, OPENAI_MODELS
        
        db = get_db()
        
        # Get all LLM-related settings
        settings = db.query(SystemSettings).filter(
            SystemSettings.key.in_([
                'active_provider',
                'groq_api_key',
                'openai_api_key',
                'groq_default_model',
                'openai_default_model',
                'groq_allow_user_model_selection',
                'openai_allow_user_model_selection',
                ANSWER_QUALITY_GATE_SETTING_KEY,
            ])
        ).all()
        
        # Convert to dict
        settings_dict = {s.key: s.value for s in settings}
        
        # Mask API keys
        result = {
            'active_provider': settings_dict.get('active_provider', 'OPENAI'),
            'groq_api_key_set': bool(settings_dict.get('groq_api_key')),
            'groq_api_key_masked': mask_api_key(settings_dict.get('groq_api_key', '')) if settings_dict.get('groq_api_key') else None,
            'openai_api_key_set': bool(settings_dict.get('openai_api_key')),
            'openai_api_key_masked': mask_api_key(settings_dict.get('openai_api_key', '')) if settings_dict.get('openai_api_key') else None,
            'groq_default_model': settings_dict.get('groq_default_model', 'openai/gpt-oss-120b'),
            'openai_default_model': settings_dict.get('openai_default_model', 'gpt-4o-mini'),
            'groq_allow_user_model_selection': settings_dict.get('groq_allow_user_model_selection', 'false').lower() == 'true',
            'openai_allow_user_model_selection': settings_dict.get('openai_allow_user_model_selection', 'false').lower() == 'true',
            'rag_answer_quality_gate_enabled': _answer_quality_gate_enabled(),
            'available_models': {
                'groq': get_groq_available_models(),
                'openai': OPENAI_MODELS
            }
        }
        
        return jsonify({
            'success': True,
            'settings': result
        })
    except Exception as e:
        logger.error(f"Error getting LLM settings: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/settings/llm', methods=['PUT'])
@login_required
@admin_only
def update_llm_settings():
    """Update LLM settings (admin only)"""
    try:
        from app.utils.encryption import encrypt_api_key
        
        data = request.json
        db = get_db()
        
        # Helper to update/create setting
        def set_setting(key, value, description=None):
            setting = db.query(SystemSettings).filter(SystemSettings.key == key).first()
            if setting:
                setting.value = value
                setting.updated_at = datetime.utcnow()
                setting.updated_by = session['user_id']
                if description:
                    setting.description = description
            else:
                setting = SystemSettings(
                    key=key,
                    value=value,
                    description=description or f'{key} setting',
                    updated_by=session['user_id']
                )
                db.add(setting)
        
        # Update active provider
        if 'active_provider' in data:
            provider = data['active_provider'].strip().upper()
            if provider not in ['OPENAI', 'GROQ']:
                return jsonify({'success': False, 'error': 'Provider must be "OPENAI" or "GROQ"'}), 400
            set_setting('active_provider', provider, 'Active LLM Provider: OPENAI or GROQ')
        
        # Update API keys (encrypt before storing)
        if 'groq_api_key' in data:
            api_key = data['groq_api_key'].strip()
            if api_key:
                encrypted = encrypt_api_key(api_key)
                set_setting('groq_api_key', encrypted, 'Encrypted Groq API Key')
        
        if 'openai_api_key' in data:
            api_key = data['openai_api_key'].strip()
            if api_key:
                encrypted = encrypt_api_key(api_key)
                set_setting('openai_api_key', encrypted, 'Encrypted OpenAI API Key')
        
        # Update default models
        if 'groq_default_model' in data:
            model = data['groq_default_model'].strip()
            set_setting('groq_default_model', model, 'Default Groq model')
        
        if 'openai_default_model' in data:
            model = data['openai_default_model'].strip()
            set_setting('openai_default_model', model, 'Default OpenAI model')
        
        # Update user model selection flags
        if 'groq_allow_user_model_selection' in data:
            allow = 'true' if data['groq_allow_user_model_selection'] else 'false'
            set_setting('groq_allow_user_model_selection', allow, 'Allow users to select Groq model')
        
        if 'openai_allow_user_model_selection' in data:
            allow = 'true' if data['openai_allow_user_model_selection'] else 'false'
            set_setting('openai_allow_user_model_selection', allow, 'Allow users to select OpenAI model')

        if 'rag_answer_quality_gate_enabled' in data:
            enabled = 'true' if data['rag_answer_quality_gate_enabled'] else 'false'
            set_setting(
                ANSWER_QUALITY_GATE_SETTING_KEY,
                enabled,
                'Run extra answer-quality check/rewrite after RAG chat turns',
            )
        
        db.commit()
        
        return jsonify({
            'success': True,
            'message': 'LLM settings updated successfully'
        })
    except Exception as e:
        logger.error(f"Error updating LLM settings: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== PLATFORM THEME (BRANDING) ====================

@bp.route('/settings/theme', methods=['GET'])
@login_required
@admin_only
def get_platform_theme_settings():
    """Get platform color theme and available presets (admin only)."""
    try:
        from app.services.theme_service import get_platform_theme, list_theme_presets
        return jsonify({
            'success': True,
            'theme': get_platform_theme(),
            'presets': list_theme_presets(),
        })
    except Exception as e:
        logger.error("Error getting platform theme: %s", e)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/settings/theme', methods=['PUT'])
@login_required
@admin_only
def update_platform_theme_settings():
    """Set platform-wide color theme for all users (admin only)."""
    try:
        from app.services.theme_service import set_platform_theme
        data = request.get_json(silent=True) or {}
        theme = set_platform_theme(
            preset=data.get('preset'),
            primary=data.get('primary'),
            updated_by=session.get('user_id'),
        )
        return jsonify({
            'success': True,
            'message': 'Platform theme updated successfully',
            'theme': theme,
        })
    except ValueError as e:
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        logger.error("Error updating platform theme: %s", e)
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== USER MODEL SELECTION ====================

@bp.route('/settings/user-model', methods=['GET'])
@login_required
def get_user_model():
    """Get user's selected model (if allowed)"""
    try:
        from app.utils.db import get_db
        from app.models.database_models import SystemSettings, UserSettings
        from app.utils.llm_models import get_groq_available_models, OPENAI_MODELS
        
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'success': False, 'error': 'Not authenticated'}), 401
        
        db = get_db()
        
        # Get active provider
        provider_setting = db.query(SystemSettings).filter(
            SystemSettings.key == 'active_provider'
        ).first()
        active_provider = (provider_setting.value.upper() if provider_setting else 'OPENAI')
        
        # Check if user selection is allowed
        allow_setting = db.query(SystemSettings).filter(
            SystemSettings.key == f'{active_provider.lower()}_allow_user_model_selection'
        ).first()
        
        allow_user_selection = (
            allow_setting and 
            allow_setting.value.lower() == 'true'
        )
        
        # Get user's selected model
        user_settings = db.query(UserSettings).filter(
            UserSettings.user_id == user_id
        ).first()
        
        selected_model = user_settings.selected_model if user_settings else None
        
        # Get available models for current provider
        if active_provider == 'GROQ':
            available_models = get_groq_available_models()
        else:
            available_models = OPENAI_MODELS
        
        return jsonify({
            'success': True,
            'allow_user_selection': allow_user_selection,
            'selected_model': selected_model,
            'active_provider': active_provider,
            'available_models': available_models
        })
    except Exception as e:
        logger.error(f"Error getting user model: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/settings/user-model', methods=['PUT'])
@login_required
def set_user_model():
    """Set user's selected model (if allowed)"""
    try:
        from app.utils.db import get_db
        from app.models.database_models import SystemSettings, UserSettings
        from app.utils.llm_models import is_valid_model_for_provider
        
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'success': False, 'error': 'Not authenticated'}), 401
        
        data = request.json
        model_id = data.get('model_id', '').strip()
        
        if not model_id:
            return jsonify({'success': False, 'error': 'model_id is required'}), 400
        
        db = get_db()
        
        # Get active provider
        provider_setting = db.query(SystemSettings).filter(
            SystemSettings.key == 'active_provider'
        ).first()
        active_provider = (provider_setting.value.upper() if provider_setting else 'OPENAI')
        
        # Check if user selection is allowed
        allow_setting = db.query(SystemSettings).filter(
            SystemSettings.key == f'{active_provider.lower()}_allow_user_model_selection'
        ).first()
        
        allow_user_selection = (
            allow_setting and 
            allow_setting.value.lower() == 'true'
        )
        
        if not allow_user_selection:
            return jsonify({
                'success': False, 
                'error': 'User model selection is not enabled for the current provider'
            }), 403
        
        # Validate model
        if not is_valid_model_for_provider(model_id, active_provider):
            return jsonify({
                'success': False,
                'error': f'Invalid model "{model_id}" for provider {active_provider}'
            }), 400
        
        # Update or create user settings
        user_settings = db.query(UserSettings).filter(
            UserSettings.user_id == user_id
        ).first()
        
        if user_settings:
            user_settings.selected_model = model_id
            user_settings.updated_at = datetime.utcnow()
        else:
            user_settings = UserSettings(
                user_id=user_id,
                selected_model=model_id
            )
            db.add(user_settings)
        
        db.commit()
        
        return jsonify({
            'success': True,
            'message': f'Model set to {model_id}',
            'selected_model': model_id
        })
    except Exception as e:
        logger.error(f"Error setting user model: {str(e)}")
        db.rollback()
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/load-testing', methods=['GET'])
@login_required
@admin_only
def load_testing_dashboard():
    """Load testing dashboard"""
    return render_template('admin/load_testing.html')


# ==================== STRESS TEST MODE TOGGLE ====================

STRESS_TEST_SETTING_KEY = 'stress_test_mode'


@bp.route('/stress-test-mode', methods=['GET'])
@login_required
@admin_only
def get_stress_test_mode():
    """Return the current stress test mode state."""
    try:
        db = get_db()
        row = db.query(SystemSettings).filter(SystemSettings.key == STRESS_TEST_SETTING_KEY).first()
        enabled = (row.value.lower() == 'true') if row else False
        return jsonify({'success': True, 'stress_test_mode': enabled})
    except Exception as e:
        logger.error(f"Error getting stress_test_mode: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/stress-test-mode', methods=['POST'])
@login_required
@admin_only
def set_stress_test_mode():
    """Enable or disable stress test mode (applies max_tokens caps to LLM calls)."""
    try:
        data = request.get_json() or {}
        enabled = bool(data.get('enabled', False))
        db = get_db()
        row = db.query(SystemSettings).filter(SystemSettings.key == STRESS_TEST_SETTING_KEY).first()
        if row:
            row.value = 'true' if enabled else 'false'
            row.updated_by = session.get('user_id')
        else:
            db.add(SystemSettings(
                key=STRESS_TEST_SETTING_KEY,
                value='true' if enabled else 'false',
                description='When enabled, applies max_tokens caps to LLM calls to reduce Groq token usage during stress tests.',
                updated_by=session.get('user_id'),
            ))
        db.commit()
        logger.info("Stress test mode set to %s by user %s", enabled, session.get('user_id'))
        return jsonify({'success': True, 'stress_test_mode': enabled})
    except Exception as e:
        logger.error(f"Error setting stress_test_mode: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


# ==================== LLM TELEMETRY ====================


@bp.route('/llm-telemetry', methods=['GET'])
@login_required
@admin_only
def llm_telemetry_page():
    """LLM usage, cost, and latency analytics."""
    return render_template('admin/llm_telemetry.html')


# ==================== PDF EXTRACTION INSPECTOR ====================


@bp.route('/pdf-extraction-inspector', methods=['GET'])
@login_required
@admin_only
def pdf_extraction_inspector_page():
    """Admin tool: upload a PDF and compare original vs extracted text."""
    return render_template('admin/pdf_extraction_inspector.html')


@bp.route('/pdf-extraction-inspector/extract', methods=['POST'])
@login_required
@admin_only
def pdf_extraction_inspector_extract():
    """
    Run the Lesson/Quiz ingest text-extraction pipeline on an uploaded PDF
    (loaders + hybrid + tables) without indexing into RAG.
    """
    from app.services.admin.pdf_extraction_inspector import (
        extract_pdf_text_like_ingest,
        store_inspector_pdf,
        wipe_user_inspector_files,
    )

    try:
        user_id = session.get('user_id')
        if not user_id:
            return jsonify({'success': False, 'error': 'Not authenticated'}), 401

        if 'file' not in request.files and 'pdf' not in request.files:
            return jsonify({'success': False, 'error': 'No PDF file uploaded. Use field name "file".'}), 400

        file = request.files.get('file') or request.files.get('pdf')
        if not file or not file.filename:
            return jsonify({'success': False, 'error': 'No file selected'}), 400

        filename = file.filename
        if not filename.lower().endswith('.pdf'):
            return jsonify({'success': False, 'error': 'Only PDF files are supported'}), 400

        max_mb = int(os.getenv('MAX_RAG_PDF_MB', '100'))
        file.seek(0, os.SEEK_END)
        size_bytes = file.tell()
        file.seek(0)
        size_mb = size_bytes / (1024 * 1024)
        if size_mb > max_mb:
            return jsonify({
                'success': False,
                'error': (
                    f'PDF is too large ({size_mb:.1f} MB). '
                    f'Maximum allowed size is {max_mb} MB.'
                ),
            }), 400

        file_bytes = file.read()
        if not file_bytes:
            return jsonify({'success': False, 'error': 'Uploaded file is empty'}), 400

        # Clear prior preview PDFs for this admin so temp files do not accumulate.
        wipe_user_inspector_files(user_id)

        result = extract_pdf_text_like_ingest(file_bytes, filename=filename)
        token = store_inspector_pdf(
            file_bytes=file_bytes,
            filename=result['filename'],
            user_id=user_id,
        )

        return jsonify({
            'success': True,
            'filename': result['filename'],
            'num_pages': result['num_pages'],
            'char_count': result['char_count'],
            'processing_time_seconds': result['processing_time_seconds'],
            'extraction_method': result['extraction_method'],
            'warnings': result['warnings'],
            'full_text': result['full_text'],
            'pages': result['pages'],
            'pdf_token': token,
            'pdf_url': f'/admin/pdf-extraction-inspector/pdf/{token}',
        })
    except ValueError as e:
        logger.warning('PDF extraction inspector failed (validation): %s', e)
        return jsonify({'success': False, 'error': str(e)}), 400
    except Exception as e:
        logger.error('PDF extraction inspector failed: %s', e, exc_info=True)
        return jsonify({'success': False, 'error': f'Extraction failed: {e}'}), 500


@bp.route('/pdf-extraction-inspector/pdf/<token>', methods=['GET'])
@login_required
@admin_only
def pdf_extraction_inspector_pdf(token):
    """Serve a temporarily stored inspector PDF for the left-panel viewer."""
    from app.services.admin.pdf_extraction_inspector import resolve_inspector_pdf

    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'success': False, 'error': 'Not authenticated'}), 401

    resolved = resolve_inspector_pdf(token, user_id)
    if not resolved:
        return jsonify({'success': False, 'error': 'PDF not found or expired. Re-upload the file.'}), 404

    path, filename = resolved
    response = send_file(
        path,
        mimetype='application/pdf',
        as_attachment=False,
        download_name=filename,
    )
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route('/llm-telemetry/api/summary', methods=['GET'])
@login_required
@admin_only
def llm_telemetry_api_summary():
    """Aggregated metrics for charts and cards."""
    try:
        db = get_db()
        days = max(1, min(90, int(request.args.get('days', 7))))
        traffic = (request.args.get('traffic_source') or 'production').strip().lower()
        workflow_filter = (request.args.get('workflow') or '').strip() or None
        provider_filter = (request.args.get('provider') or '').strip() or None

        since = datetime.utcnow() - timedelta(days=days)
        q = db.query(LLMUsageEvent).filter(LLMUsageEvent.created_at >= since)
        if traffic == 'production':
            q = q.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            q = q.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            q = q.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            q = q.filter(LLMUsageEvent.provider == provider_filter)

        total_requests = q.count()
        err_q = q.filter(LLMUsageEvent.success.is_(False))
        error_count = err_q.count()

        sum_cost = db.query(func.coalesce(func.sum(LLMUsageEvent.cost_usd), 0)).filter(
            LLMUsageEvent.created_at >= since,
        )
        sum_tokens = db.query(func.coalesce(func.sum(LLMUsageEvent.total_tokens), 0)).filter(
            LLMUsageEvent.created_at >= since,
        )
        if traffic == 'production':
            sum_cost = sum_cost.filter(LLMUsageEvent.traffic_source == 'production')
            sum_tokens = sum_tokens.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            sum_cost = sum_cost.filter(LLMUsageEvent.traffic_source == 'load_test')
            sum_tokens = sum_tokens.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            sum_cost = sum_cost.filter(LLMUsageEvent.workflow == workflow_filter)
            sum_tokens = sum_tokens.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            sum_cost = sum_cost.filter(LLMUsageEvent.provider == provider_filter)
            sum_tokens = sum_tokens.filter(LLMUsageEvent.provider == provider_filter)

        total_cost = float(sum_cost.scalar() or 0)
        total_token_sum = int(sum_tokens.scalar() or 0)

        by_workflow = (
            db.query(
                LLMUsageEvent.workflow,
                func.count(LLMUsageEvent.id),
                func.coalesce(func.sum(LLMUsageEvent.cost_usd), 0),
            )
            .filter(LLMUsageEvent.created_at >= since)
        )
        if traffic == 'production':
            by_workflow = by_workflow.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            by_workflow = by_workflow.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            by_workflow = by_workflow.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            by_workflow = by_workflow.filter(LLMUsageEvent.provider == provider_filter)
        by_workflow = (
            by_workflow.group_by(LLMUsageEvent.workflow)
            .order_by(desc(func.count(LLMUsageEvent.id)))
            .all()
        )

        by_provider_model = (
            db.query(
                LLMUsageEvent.provider,
                LLMUsageEvent.model,
                func.count(LLMUsageEvent.id),
                func.coalesce(func.sum(LLMUsageEvent.cost_usd), 0),
            )
            .filter(LLMUsageEvent.created_at >= since)
        )
        if traffic == 'production':
            by_provider_model = by_provider_model.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            by_provider_model = by_provider_model.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            by_provider_model = by_provider_model.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            by_provider_model = by_provider_model.filter(LLMUsageEvent.provider == provider_filter)
        by_provider_model = (
            by_provider_model.group_by(LLMUsageEvent.provider, LLMUsageEvent.model)
            .order_by(desc(func.count(LLMUsageEvent.id)))
            .limit(50)
            .all()
        )

        by_day = (
            db.query(
                cast(LLMUsageEvent.created_at, Date),
                func.count(LLMUsageEvent.id),
                func.coalesce(func.sum(LLMUsageEvent.cost_usd), 0),
            )
            .filter(LLMUsageEvent.created_at >= since)
        )
        if traffic == 'production':
            by_day = by_day.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            by_day = by_day.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            by_day = by_day.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            by_day = by_day.filter(LLMUsageEvent.provider == provider_filter)
        by_day = by_day.group_by(cast(LLMUsageEvent.created_at, Date)).order_by(cast(LLMUsageEvent.created_at, Date)).all()

        top_users = (
            db.query(
                LLMUsageEvent.user_id,
                func.count(LLMUsageEvent.id).label('n'),
                func.coalesce(func.sum(LLMUsageEvent.cost_usd), 0).label('c'),
            )
            .filter(LLMUsageEvent.created_at >= since)
            .filter(LLMUsageEvent.user_id.isnot(None))
        )
        if traffic == 'production':
            top_users = top_users.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            top_users = top_users.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            top_users = top_users.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            top_users = top_users.filter(LLMUsageEvent.provider == provider_filter)
        top_users = top_users.group_by(LLMUsageEvent.user_id).order_by(desc('n')).limit(15).all()

        latency_avg = db.query(func.avg(LLMUsageEvent.duration_ms)).filter(
            LLMUsageEvent.created_at >= since,
            LLMUsageEvent.success.is_(True),
        )
        if traffic == 'production':
            latency_avg = latency_avg.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            latency_avg = latency_avg.filter(LLMUsageEvent.traffic_source == 'load_test')
        if workflow_filter:
            latency_avg = latency_avg.filter(LLMUsageEvent.workflow == workflow_filter)
        if provider_filter:
            latency_avg = latency_avg.filter(LLMUsageEvent.provider == provider_filter)
        avg_ms = float(latency_avg.scalar() or 0)

        return jsonify({
            'success': True,
            'period_days': days,
            'traffic_source': traffic,
            'totals': {
                'requests': total_requests,
                'errors': error_count,
                'total_cost_usd': total_cost,
                'total_tokens': total_token_sum,
                'avg_latency_ms_success': avg_ms,
            },
            'by_workflow': [
                {'workflow': w, 'requests': int(n), 'cost_usd': float(c or 0)}
                for w, n, c in by_workflow
            ],
            'by_provider_model': [
                {'provider': p, 'model': m, 'requests': int(n), 'cost_usd': float(c or 0)}
                for p, m, n, c in by_provider_model
            ],
            'by_day': [
                {'day': str(d), 'requests': int(n), 'cost_usd': float(c or 0)}
                for d, n, c in by_day
            ],
            'top_users': [
                {'user_id': uid, 'requests': int(n), 'cost_usd': float(c or 0)}
                for uid, n, c in top_users
            ],
        })
    except Exception as e:
        logger.error(f"llm_telemetry_api_summary: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/llm-telemetry/api/pricing', methods=['GET', 'POST'])
@login_required
@admin_only
def llm_telemetry_api_pricing():
    """List or upsert per-model pricing (USD per 1M tokens)."""
    db = get_db()
    if request.method == 'GET':
        try:
            rows = db.query(LLMModelPricing).order_by(LLMModelPricing.provider, LLMModelPricing.model).all()
            return jsonify({
                'success': True,
                'pricing': [
                    {
                        'id': r.id,
                        'provider': r.provider,
                        'model': r.model,
                        'input_usd_per_million': float(r.input_usd_per_million or 0),
                        'output_usd_per_million': float(r.output_usd_per_million or 0),
                        'updated_at': r.updated_at.isoformat() if r.updated_at else None,
                    }
                    for r in rows
                ],
            })
        except Exception as e:
            logger.error(f"llm pricing get: {e}", exc_info=True)
            return jsonify({'success': False, 'error': str(e)}), 500

    data = request.get_json() or {}
    provider = (data.get('provider') or '').strip().lower()
    model = (data.get('model') or '').strip()
    try:
        inp = Decimal(str(data.get('input_usd_per_million', 0)))
        out = Decimal(str(data.get('output_usd_per_million', 0)))
    except Exception:
        return jsonify({'success': False, 'error': 'Invalid numeric pricing'}), 400
    if not provider or not model:
        return jsonify({'success': False, 'error': 'provider and model are required'}), 400
    try:
        row = (
            db.query(LLMModelPricing)
            .filter(LLMModelPricing.provider == provider, LLMModelPricing.model == model)
            .first()
        )
        if row:
            row.input_usd_per_million = inp
            row.output_usd_per_million = out
            row.updated_at = datetime.utcnow()
        else:
            row = LLMModelPricing(
                provider=provider,
                model=model,
                input_usd_per_million=inp,
                output_usd_per_million=out,
            )
            db.add(row)
        db.commit()
        return jsonify({'success': True, 'id': row.id})
    except Exception as e:
        db.rollback()
        logger.error(f"llm pricing post: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500


@bp.route('/llm-telemetry/api/export.csv', methods=['GET'])
@login_required
@admin_only
def llm_telemetry_export_csv():
    """Export raw events for the selected window (cap rows)."""
    import csv
    from io import StringIO

    try:
        db = get_db()
        days = max(1, min(90, int(request.args.get('days', 7))))
        traffic = (request.args.get('traffic_source') or 'production').strip().lower()
        since = datetime.utcnow() - timedelta(days=days)
        q = db.query(LLMUsageEvent).filter(LLMUsageEvent.created_at >= since).order_by(LLMUsageEvent.created_at.desc())
        if traffic == 'production':
            q = q.filter(LLMUsageEvent.traffic_source == 'production')
        elif traffic == 'load_test':
            q = q.filter(LLMUsageEvent.traffic_source == 'load_test')
        rows = q.limit(50000).all()

        buf = StringIO()
        w = csv.writer(buf)
        w.writerow([
            'created_at', 'user_id', 'user_role', 'traffic_source', 'workflow', 'provider', 'model',
            'input_tokens', 'output_tokens', 'total_tokens', 'cost_usd', 'duration_ms', 'success',
            'error_class', 'conversation_id', 'thread_id', 'celery_task_name',
        ])
        for r in rows:
            w.writerow([
                r.created_at.isoformat() if r.created_at else '',
                r.user_id or '',
                r.user_role or '',
                r.traffic_source or '',
                r.workflow or '',
                r.provider or '',
                r.model or '',
                r.input_tokens if r.input_tokens is not None else '',
                r.output_tokens if r.output_tokens is not None else '',
                r.total_tokens if r.total_tokens is not None else '',
                float(r.cost_usd) if r.cost_usd is not None else '',
                r.duration_ms,
                r.success,
                r.error_class or '',
                r.conversation_id or '',
                r.thread_id or '',
                r.celery_task_name or '',
            ])
        from flask import Response

        return Response(
            buf.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': 'attachment; filename=llm_usage_events.csv'},
        )
    except Exception as e:
        logger.error(f"llm export: {e}", exc_info=True)
        return jsonify({'success': False, 'error': str(e)}), 500

