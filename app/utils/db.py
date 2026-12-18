import logging
from flask import current_app, g
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, scoped_session
from sqlalchemy.pool import StaticPool, QueuePool, NullPool
from typing import Dict, Any, Optional, List
import os

logger = logging.getLogger(__name__)

# Global engine and session factory (per-process)
_engine = None
_engine_pid = None
_session_factory = None


def reset_db_engine():
    """Dispose engine/session factory so next DB use recreates fresh connections."""
    global _engine, _session_factory, _engine_pid
    try:
        if _session_factory is not None:
            _session_factory.remove()
    except Exception as ex:
        logger.warning(f"Error removing scoped session during reset: {ex}")
    try:
        if _engine is not None:
            _engine.dispose()
    except Exception as ex:
        logger.warning(f"Error disposing database engine during reset: {ex}")
    _session_factory = None
    _engine = None
    _engine_pid = None

def get_engine():
    """Get or create SQLAlchemy engine.

    IMPORTANT: the engine is kept per-process so that forking servers
    (e.g. gunicorn or Celery workers) do not share the same DBAPI
    connections across processes, which can corrupt PostgreSQL sessions.

    Because each worker process now has its own independent engine and
    connection pool, DB usage is naturally isolated per worker. This made
    our earlier experiment of separating Celery ingestion into its own
    queue/worker (to reduce DB pressure) unnecessary, so that queue split
    was rolled back.
    """
    global _engine, _engine_pid

    current_pid = os.getpid()

    # If this is a new process compared to when the engine was created,
    # dispose the old engine so a fresh connection pool is created.
    if _engine is not None and _engine_pid is not None and _engine_pid != current_pid:
        try:
            _engine.dispose()
            logger.info("Disposed SQLAlchemy engine after fork (pid changed)")
        except Exception as ex:
            logger.warning(f"Error disposing engine after fork: {ex}")
        finally:
            _engine = None

    if _engine is None:
        db_url = current_app.config['SQLALCHEMY_DATABASE_URI']
        engine_options = current_app.config.get('SQLALCHEMY_ENGINE_OPTIONS', {}).copy()
        
        # SQLite-specific optimizations
        if db_url.startswith('sqlite'):
            # QueuePool-only options are invalid for StaticPool / NullPool.
            engine_options.pop('pool_size', None)
            engine_options.pop('max_overflow', None)

            # In-memory: single shared connection (StaticPool).
            # File DB: NullPool so each thread/request gets its own connection.
            # StaticPool + background ingest + HTTP progress polling was closing
            # the one shared sqlite3 connection mid-query ("Cannot operate on a
            # closed database") during diagnostic Upload & Generate Draft.
            if 'sqlite:///:memory:' in db_url:
                engine_options['poolclass'] = StaticPool
                engine_options['connect_args'] = {'check_same_thread': False}
            else:
                engine_options['poolclass'] = NullPool
                engine_options['connect_args'] = {
                    'check_same_thread': False,
                    'timeout': 20.0,
                }
        else:
            # MySQL/PostgreSQL - use QueuePool and enable pool_pre_ping
            engine_options.setdefault('poolclass', QueuePool)
            engine_options.setdefault('pool_pre_ping', True)
        
        _engine = create_engine(db_url, **engine_options)
        _engine_pid = current_pid
        
        # Add SQLite-specific event listeners
        if db_url.startswith('sqlite'):
            @event.listens_for(_engine, "connect")
            def set_sqlite_pragma(dbapi_conn, connection_record):
                """Set SQLite pragmas for better concurrency."""
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.execute("PRAGMA journal_mode = WAL")
                cursor.execute("PRAGMA busy_timeout = 30000")
                cursor.close()
        
        logger.info(f"Database engine created for: {db_url.split('@')[-1] if '@' in db_url else db_url} (pid={current_pid})")
    
    return _engine

def get_session_factory():
    """Get or create session factory."""
    global _session_factory
    if _session_factory is None:
        engine = get_engine()
        _session_factory = scoped_session(sessionmaker(bind=engine, autocommit=False, autoflush=False))
    return _session_factory

def get_db():
    """Get database session (replaces old get_db function)."""
    if 'db' not in g:
        factory = get_session_factory()
        g.db = factory()
    return g.db

def close_db(e=None):
    """Close database session. On commit failure, rolls back and invalidates
    the connection so the pool discards it (avoids reusing broken connections).

    Always remove() the scoped_session registry for this thread so the next
    get_db() does not reuse a closed Session (critical for background jobs).
    """
    db = g.pop('db', None)
    if db is not None:
        try:
            db.commit()
        except Exception as ex:
            logger.error(f"Error committing database session: {ex}")
            try:
                db.rollback()
            except Exception as rollback_ex:
                logger.error(f"Error during rollback: {rollback_ex}")
            # Invalidate the connection so the pool discards it
            try:
                conn = db.connection()
                conn.invalidate()
            except Exception:
                pass
        finally:
            try:
                db.close()
            except Exception:
                pass
    # Drop thread-local scoped session even if g.db was never set
    try:
        factory = _session_factory
        if factory is not None:
            factory.remove()
    except Exception as ex:
        logger.warning(f"Error removing scoped session: {ex}")


def update_token_usage(user_id: int, tokens_used: int) -> None:
    """Update the token usage for a user."""
    from app.models.database_models import UserTokenUsage
    from sqlalchemy import func, and_
    from datetime import date
    
    try:
        db = get_db()
        
        # Try to update existing record for today
        today = date.today()
        token_usage = db.query(UserTokenUsage).filter(
            and_(
                UserTokenUsage.user_id == user_id,
                UserTokenUsage.date == today
            )
        ).first()
        
        if token_usage:
            token_usage.tokens_used += tokens_used
            token_usage.last_updated = func.now()
        else:
            # Insert a new record
            token_usage = UserTokenUsage(
                user_id=user_id,
                date=today,
                tokens_used=tokens_used
            )
            db.add(token_usage)
        
        db.commit()
    except Exception as e:
        logger.error(f"Error updating token usage: {str(e)}")
        db.rollback()
        raise


# token usage functions 
def get_token_usage(user_id: int) -> Dict[str, Any]:
    """Get current token usage for a user."""
    from app.models.database_models import UserTokenUsage
    from sqlalchemy import func, and_, desc
    from datetime import date, timedelta
    
    try:
        db = get_db()
        today = date.today()
        
        # Get today's usage
        token_usage = db.query(UserTokenUsage).filter(
            and_(
                UserTokenUsage.user_id == user_id,
                UserTokenUsage.date == today
            )
        ).first()
        
        # Get historical usage (last 7 days)
        seven_days_ago = today - timedelta(days=7)
        history = db.query(UserTokenUsage).filter(
            and_(
                UserTokenUsage.user_id == user_id,
                UserTokenUsage.date >= seven_days_ago
            )
        ).order_by(desc(UserTokenUsage.date)).all()
        
        return {
            'today': {
                'tokens_used': token_usage.tokens_used if token_usage else 0,
                'last_updated': token_usage.last_updated.isoformat() if token_usage and token_usage.last_updated else None
            },
            'history': [
                {
                    'date': record.date.isoformat() if hasattr(record.date, 'isoformat') else str(record.date),
                    'tokens_used': record.tokens_used
                }
                for record in history
            ]
        }
    except Exception as e:
        logger.error(f"Error getting token usage: {str(e)}")
        raise

def record_token_reset(user_id: int, tokens_used: int, limit_reached: bool = False) -> None:
    """Record when a user's token counter is reset."""
    from app.models.database_models import TokenResetHistory
    
    try:
        db = get_db()
        reset_record = TokenResetHistory(
            user_id=user_id,
            tokens_used=tokens_used,
            was_limit_reached=limit_reached
        )
        db.add(reset_record)
        db.commit()
    except Exception as e:
        logger.error(f"Error recording token reset: {str(e)}")
        db.rollback()
        raise
# ----- >


def init_db(app):
    """Initialize the database schema using SQLAlchemy."""
    from app.models.database_models import (
        Base, User, Lesson, Conversation, ChatHistory, SurveyResponse,
        UserPrompt, UserDocument, UserTokenUsage, TokenResetHistory,
        LessonFAQ, LessonChatHistory, EmailVerificationToken, PasswordResetToken,
        RAGChunk, RAGThread, RAGPrompt, Coupon, CouponRedemption, GlobalPrompt,
        SystemSettings, UserSettings
    )
    from app.load_testing.models import (
        TestUserSet, TestUser, TestDocumentSet, TestDocument, LoadTestResult, LoadTestLog
    )
    from app.models import lms_models  # noqa: F401 — register LMS tables on Base.metadata
    from app.models import scenario_models  # noqa: F401 — Scenario-Based Assessment tables
    from sqlalchemy import inspect
    import time
    
    try:
        with app.app_context():
            engine = get_engine()
            
            # Create all tables
            Base.metadata.create_all(bind=engine)
            logger.info("Database tables created/verified successfully")
            from app.migrations.student_reporting import run_migration as migrate_student_reporting
            migrate_student_reporting(engine)
            try:
                from app.migrations.subtopic_taxonomy import run_migration as migrate_subtopic_taxonomy

                migrate_subtopic_taxonomy(engine)
            except Exception as e:  # noqa: BLE001 - never block startup on an additive migration
                logger.warning("subtopic taxonomy migration warning: %s", e)
            try:
                from app.migrations.four_parameter_matching import run_migration as migrate_four_parameter

                migrate_four_parameter(engine)
            except Exception as e:  # noqa: BLE001 - never block startup on an additive migration
                logger.warning("four-parameter matching migration warning: %s", e)
            try:
                from app.migrations.ai_guided_practice import run_migration as migrate_ai_guided_practice

                migrate_ai_guided_practice(engine)
            except Exception as e:  # noqa: BLE001 - never block startup on an additive migration
                logger.warning("AI guided practice migration warning: %s", e)
            from app.services.tutor_usage_service import initialize_tracking
            initialize_tracking(engine)
            
            # Migration: Update existing lessons to have lesson_id if missing
            try:
                db = get_db()
                from app.models.database_models import Lesson, User
                
                # Check if lessons table exists and has data
                inspector = inspect(engine)
                if 'lessons' in inspector.get_table_names():
                    # Get lessons without lesson_id
                    existing_lessons = db.query(Lesson).filter(
                        (Lesson.lesson_id == None) | (Lesson.lesson_id == '')
                    ).all()
                    
                    for lesson in existing_lessons:
                        if not lesson.lesson_id:
                            # Generate lesson_id like L000001
                            lesson.lesson_id = f"L{lesson.id:06d}"
                        
                        if not lesson.original_content and lesson.content:
                            lesson.original_content = lesson.content
                        
                        if not lesson.version_number:
                            lesson.version_number = 1
                        
                        if not lesson.status:
                            lesson.status = 'finalized'
                    
                    db.commit()
                    logger.info(f"Migrated {len(existing_lessons)} existing lessons")
            except Exception as e:
                logger.warning(f"Migration warning: {str(e)}")
                db.rollback()
            
            # Migration: Ensure load_test_user_sets has set_prompt column
            try:
                db = get_db()
                inspector = inspect(engine)
                if 'load_test_user_sets' in inspector.get_table_names():
                    columns = [col['name'] for col in inspector.get_columns('load_test_user_sets')]
                    if 'set_prompt' not in columns:
                        logger.info("Adding set_prompt column to load_test_user_sets table...")
                        # Works for SQLite and Postgres/MySQL; TEXT is portable here
                        db.execute(text("ALTER TABLE load_test_user_sets ADD COLUMN set_prompt TEXT"))
                        db.commit()
                        logger.info("set_prompt column added successfully")
            except Exception as e:
                logger.warning(f"Load testing migration warning: {str(e)}")
                db.rollback()
            
            # Migration: Add subscription fields + full_name to existing users.
            # IMPORTANT: add full_name via raw SQL BEFORE any User ORM queries —
            # the mapped model SELECTs full_name, so ORM-first order left login
            # broken on deploy (UndefinedColumn) and skipped this ALTER entirely.
            try:
                db = get_db()
                inspector = inspect(engine)
                if 'users' in inspector.get_table_names():
                    columns = [col['name'] for col in inspector.get_columns('users')]

                    # Add mapped columns before any User ORM query (including login).
                    if 'school_name' not in columns:
                        db.execute(text("ALTER TABLE users ADD COLUMN school_name VARCHAR(255)"))
                        db.commit()
                        logger.info("school_name column added successfully")

                    if 'full_name' not in columns:
                        logger.info("Adding full_name column to users table...")
                        db.execute(text("ALTER TABLE users ADD COLUMN full_name VARCHAR(255)"))
                        db.commit()
                        logger.info("full_name column added successfully")
                        columns = [col['name'] for col in inspector.get_columns('users')]

                    # Same rule as full_name: the mapped model SELECTs is_active, so add it
                    # via raw SQL before any User ORM query.
                    if 'is_active' not in columns:
                        logger.info("Adding is_active column to users table...")
                        db.execute(text("ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT TRUE"))
                        db.commit()
                        logger.info("is_active column added successfully")

                    if 'approval_status' not in columns:
                        logger.info("Adding approval_status column to users table...")
                        db.execute(text("ALTER TABLE users ADD COLUMN approval_status VARCHAR(20) NOT NULL DEFAULT 'approved'"))
                        db.commit()
                        logger.info("approval_status column added successfully")

                    db.execute(text(
                        "UPDATE users SET full_name = username "
                        "WHERE full_name IS NULL OR TRIM(full_name) = ''"
                    ))
                    db.commit()

                    if 'subscription_tier' not in columns:
                        logger.info("Adding subscription columns to users table...")
                        # For SQLite
                        if 'sqlite' in str(engine.url):
                            db.execute(text("ALTER TABLE users ADD COLUMN subscription_tier VARCHAR(50) DEFAULT 'free'"))
                            db.execute(text("ALTER TABLE users ADD COLUMN stripe_customer_id VARCHAR(255)"))
                            db.execute(text("ALTER TABLE users ADD COLUMN stripe_subscription_id VARCHAR(255)"))
                            db.execute(text("ALTER TABLE users ADD COLUMN subscription_status VARCHAR(50)"))
                        else:
                            # For MySQL/PostgreSQL - use ALTER TABLE
                            db.execute(text("ALTER TABLE users ADD COLUMN subscription_tier VARCHAR(50) DEFAULT 'free'"))
                            db.execute(text("ALTER TABLE users ADD COLUMN stripe_customer_id VARCHAR(255)"))
                            db.execute(text("ALTER TABLE users ADD COLUMN stripe_subscription_id VARCHAR(255)"))
                            db.execute(text("ALTER TABLE users ADD COLUMN subscription_status VARCHAR(50)"))
                        
                        # Update existing users to have free tier
                        db.execute(text("UPDATE users SET subscription_tier = 'free' WHERE subscription_tier IS NULL"))
                        db.commit()
                        logger.info("Subscription columns added successfully")
                    else:
                        # Ensure existing users have subscription_tier set
                        existing_users = db.query(User).filter(
                            (User.subscription_tier == None) | (User.subscription_tier == '')
                        ).all()
                        for user in existing_users:
                            user.subscription_tier = 'free'
                        db.commit()
                        if existing_users:
                            logger.info(f"Updated {len(existing_users)} users with default subscription tier")
            except Exception as e:
                logger.warning(f"Subscription migration warning: {str(e)}")
                db.rollback()

            # Migration: learning_path_items.label (P-401)
            try:
                db = get_db()
                inspector = inspect(engine)
                if "learning_path_items" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("learning_path_items")]
                    if "label" not in columns:
                        logger.info("Adding label column to learning_path_items...")
                        db.execute(text("ALTER TABLE learning_path_items ADD COLUMN label VARCHAR(512)"))
                        db.commit()
                        logger.info("learning_path_items.label column added")
            except Exception as e:
                logger.warning("learning_path_items migration warning: %s", e)
                db.rollback()

            # Migration: quiz_pdf_sources target PDF columns (diagnostic learning content)
            try:
                db = get_db()
                inspector = inspect(engine)
                if "quiz_pdf_sources" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("quiz_pdf_sources")]
                    if "target_rag_thread_id" not in columns:
                        logger.info("Adding target PDF columns to quiz_pdf_sources...")
                        db.execute(text("ALTER TABLE quiz_pdf_sources ADD COLUMN target_rag_thread_id VARCHAR(255)"))
                        db.execute(text("ALTER TABLE quiz_pdf_sources ADD COLUMN target_original_filename VARCHAR(512)"))
                        db.commit()
                        logger.info("quiz_pdf_sources target PDF columns added")
            except Exception as e:
                logger.warning("quiz_pdf_sources target PDF migration warning: %s", e)
                db.rollback()

            # Migration: diagnostic multi-target PDFs, question timer, attempt expiry
            try:
                db = get_db()
                inspector = inspect(engine)
                if "questions" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("questions")]
                    if "time_limit_seconds" not in columns:
                        logger.info("Adding time_limit_seconds to questions...")
                        db.execute(text("ALTER TABLE questions ADD COLUMN time_limit_seconds INTEGER"))
                        db.commit()
                if "assessment_attempts" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("assessment_attempts")]
                    if "expires_at" not in columns:
                        logger.info("Adding expires_at to assessment_attempts...")
                        db.execute(text("ALTER TABLE assessment_attempts ADD COLUMN expires_at TIMESTAMP"))
                        db.commit()
                    if "timed_out" not in columns:
                        logger.info("Adding timed_out to assessment_attempts...")
                        db.execute(text("ALTER TABLE assessment_attempts ADD COLUMN timed_out BOOLEAN NOT NULL DEFAULT FALSE"))
                        db.commit()
            except Exception as e:
                logger.warning("diagnostic timer migration warning: %s", e)
                db.rollback()

            # Migration 012: question metadata shared by diagnostic and target banks.
            from app.services.lms.question_metadata_migration import migrate_question_metadata
            migrate_question_metadata(engine)

            # Migration: reset-OTP attempt counter, attempt heartbeat (offline time credit)
            try:
                db = get_db()
                inspector = inspect(engine)
                if "password_reset_tokens" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("password_reset_tokens")]
                    if "attempts" not in columns:
                        logger.info("Adding attempts to password_reset_tokens...")
                        db.execute(text("ALTER TABLE password_reset_tokens ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"))
                        db.commit()
                if "assessment_attempts" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("assessment_attempts")]
                    if "last_seen_at" not in columns:
                        logger.info("Adding last_seen_at/offline_credit_seconds to assessment_attempts...")
                        db.execute(text("ALTER TABLE assessment_attempts ADD COLUMN last_seen_at TIMESTAMP"))
                        db.execute(text("ALTER TABLE assessment_attempts ADD COLUMN offline_credit_seconds INTEGER NOT NULL DEFAULT 0"))
                        db.commit()
                    # Retake / shuffled diagnostic question set — ORM column added later
                    if "question_ids_json" not in columns:
                        logger.info("Adding question_ids_json to assessment_attempts...")
                        db.execute(text("ALTER TABLE assessment_attempts ADD COLUMN question_ids_json TEXT"))
                        db.commit()
                        logger.info("assessment_attempts.question_ids_json column added successfully")
            except Exception as e:
                logger.warning("otp attempts / attempt heartbeat migration warning: %s", e)
                db.rollback()

            # Migration: replaced diagnostics stay available to students who never took them
            try:
                db = get_db()
                inspector = inspect(engine)
                if "assessments" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("assessments")]
                    if "superseded_at" not in columns:
                        logger.info("Adding superseded_at to assessments...")
                        db.execute(text("ALTER TABLE assessments ADD COLUMN superseded_at TIMESTAMP"))
                        db.commit()
                    # grade_level was added to the ORM later; create_all does not ALTER existing tables
                    if "grade_level" not in columns:
                        logger.info("Adding grade_level to assessments...")
                        db.execute(text("ALTER TABLE assessments ADD COLUMN grade_level VARCHAR(100)"))
                        db.execute(text("CREATE INDEX IF NOT EXISTS ix_assessments_grade_level ON assessments (grade_level)"))
                        db.commit()
                        logger.info("assessments.grade_level column added successfully")
                    if "requires_review" not in columns:
                        logger.info("Adding requires_review to assessments...")
                        db.execute(text("ALTER TABLE assessments ADD COLUMN requires_review BOOLEAN NOT NULL DEFAULT FALSE"))
                        db.commit()
            except Exception as e:
                logger.warning("assessments superseded_at/grade_level migration warning: %s", e)
                db.rollback()

            # Migration: scheduled lesson release time (separate from due_date)
            try:
                db = get_db()
                inspector = inspect(engine)
                if "lesson_assignments" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("lesson_assignments")]
                    if "publish_at" not in columns:
                        logger.info("Adding publish_at to lesson_assignments...")
                        db.execute(text("ALTER TABLE lesson_assignments ADD COLUMN publish_at TIMESTAMP"))
                        db.commit()
            except Exception as e:
                logger.warning("lesson_assignments publish_at migration warning: %s", e)
                db.rollback()

            # Migration: scheduled quiz release time (quiz parity with lesson scheduling)
            try:
                db = get_db()
                inspector = inspect(engine)
                if "assignments" in inspector.get_table_names():
                    columns = [col["name"] for col in inspector.get_columns("assignments")]
                    if "publish_at" not in columns:
                        logger.info("Adding publish_at to assignments...")
                        db.execute(text("ALTER TABLE assignments ADD COLUMN publish_at TIMESTAMP"))
                        db.commit()
            except Exception as e:
                logger.warning("assignments publish_at migration warning: %s", e)
                db.rollback()
            
            # Migration: Add ingest failure-tracking columns to rag_threads
            try:
                db = get_db()
                inspector = inspect(engine)
                if 'rag_threads' in inspector.get_table_names():
                    columns = [col['name'] for col in inspector.get_columns('rag_threads')]
                    if 'ingest_status' not in columns:
                        logger.info("Adding ingest_status/ingest_error/ingest_deadline_at columns to rag_threads table...")
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN ingest_status VARCHAR(20)"))
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN ingest_error TEXT"))
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN ingest_deadline_at TIMESTAMP"))
                        db.execute(text("UPDATE rag_threads SET ingest_status = 'success' WHERE has_document = TRUE"))
                        db.commit()
                        logger.info("rag_threads ingest-tracking columns added successfully")
            except Exception as e:
                logger.warning(f"rag_threads ingest-tracking migration warning: {str(e)}")
                db.rollback()

            # Migration: Add general-knowledge consent state machine columns to rag_threads
            # (Phase 4 - see PHASE4_DESIGN.md section 2). RouterDecisionEvent needs no migration
            # here: it's a brand-new table, so Base.metadata.create_all() above already created
            # it - only new columns on an EXISTING table need this guarded ALTER TABLE pattern.
            try:
                db = get_db()
                inspector = inspect(engine)
                if 'rag_threads' in inspector.get_table_names():
                    columns = [col['name'] for col in inspector.get_columns('rag_threads')]
                    if 'gk_consent_state' not in columns:
                        logger.info("Adding gk_consent_state/gk_consent_question/gk_consent_updated_at columns to rag_threads table...")
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN gk_consent_state VARCHAR(16) DEFAULT 'none'"))
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN gk_consent_question TEXT"))
                        db.execute(text("ALTER TABLE rag_threads ADD COLUMN gk_consent_updated_at TIMESTAMP"))
                        db.execute(text("UPDATE rag_threads SET gk_consent_state = 'none' WHERE gk_consent_state IS NULL"))
                        db.commit()
                        logger.info("rag_threads gk_consent columns added successfully")
            except Exception as e:
                logger.warning(f"rag_threads gk_consent migration warning: {str(e)}")
                db.rollback()

            # Migration: global admin RAG prompts become the Mathematics subject prompts
            # (idempotent copy; the global rows stay as a rollback mirror of Mathematics).
            try:
                db = get_db()
                from app.utils.subject_prompts import migrate_global_prompts_to_math
                migrate_global_prompts_to_math(db)
            except Exception as e:
                logger.warning("subject prompts migration warning: %s", e)
                db.rollback()

            # Migration: per-question dwell time (quiz/diagnostic + guided practice)
            try:
                db = get_db()
                inspector = inspect(engine)
                tables_cols = {
                    "attempt_answers": "time_spent_seconds",
                    "lms_guided_practice_attempts": "time_spent_seconds",
                    "practice_attempts": "time_spent_seconds",
                }
                for table_name, col_name in tables_cols.items():
                    if table_name not in inspector.get_table_names():
                        continue
                    columns = [col["name"] for col in inspector.get_columns(table_name)]
                    if col_name not in columns:
                        logger.info("Adding %s to %s...", col_name, table_name)
                        db.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_name} INTEGER"))
                        db.commit()
            except Exception as e:
                logger.warning("per-question time_spent_seconds migration warning: %s", e)
                db.rollback()

            # Run RAG migration (add new columns, create rag_chunks table)
            try:
                import sys
                proj_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                if proj_root not in sys.path:
                    sys.path.insert(0, proj_root)
                from migrations.rag_milvus_migration import run_migration
                run_migration(engine)
            except Exception as mig_e:
                logger.warning("RAG migration warning: %s", mig_e)

            # RAG vector store startup health check (production: fail if Milvus unreachable)
            try:
                env = os.getenv("ENV", "local").lower()
                use_chroma = os.getenv("USE_CHROMA_LOCAL", "false").lower() in ("true", "1")
                if env != "local" and not use_chroma:
                    from app.utils.rag_vectorstore import ensure_collection
                    ensure_collection()
                    logger.info("RAG vector store (Milvus) health check passed")
                elif env == "local" or use_chroma:
                    from app.utils.rag_vectorstore import ensure_collection
                    ensure_collection()
                    logger.info("RAG vector store (Chroma) health check passed")
            except Exception as vs_e:
                env = os.getenv("ENV", "local").lower()
                if env in ("staging", "production"):
                    logger.error("RAG vector store unavailable in production: %s", vs_e)
                    raise SystemExit(f"Startup failed: Milvus unreachable: {vs_e}")
                logger.warning("RAG vector store health check: %s", vs_e)

            logger.info("Database initialized successfully")

    except Exception as e:
        logger.error(f"Database initialization error: {str(e)}")
        raise

