# # app/__init__.py
# from flask import Flask
# from datetime import timedelta
# import os
# from app.utils.db import init_db
# from flask_mail import Mail
# from app.config import Config

# mail = Mail()

# def create_app():
#     # Create Flask app with correct template folder
#     base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#     template_dir = os.path.join(base_dir, 'templates')
#     static_dir = os.path.join(base_dir, 'app', 'static')
    
#     app = Flask(__name__, 
#                 template_folder=template_dir,
#                 static_folder=static_dir)
    
#     # Load configuration
#     app.config.from_object(Config)
    
#     # Configure session
#     app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=1)
#     app.config['SESSION_COOKIE_SECURE'] = True
#     app.config['SESSION_COOKIE_HTTPONLY'] = True 
#     app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    
#     # Initialize Flask-Mail
#     mail.init_app(app)
    
#     # Ensure template folder exists
#     if not os.path.exists(app.template_folder):
#         os.makedirs(app.template_folder)
#         print(f"Created template folder at: {app.template_folder}")
#     else:
#         print(f"Template folder exists at: {app.template_folder}")
    
#     # Initialize database
#     with app.app_context():
#         init_db(app)
    
#     # Register blueprints (import here to avoid circular imports)
#     from app.routes.auth import bp as auth_bp
#     from app.routes.chat import bp as chat_bp
#     from app.routes.api_key import bp as api_key_bp
#     from app.routes.files import bp as file_bp
#     from app.routes.chatbot_routes import bp as chatbot_bp  # Changed to match pattern
#     from app.routes.survey import bp as survey_bp  # Separate import

#     # Register blueprints with appropriate prefixes
#     app.register_blueprint(auth_bp, url_prefix='/auth')  # Only register once
#     app.register_blueprint(chat_bp)
#     app.register_blueprint(api_key_bp)
#     app.register_blueprint(file_bp)
#     app.register_blueprint(chatbot_bp, url_prefix='/api')
#     app.register_blueprint(survey_bp, url_prefix='/api')
    
#     print(f"Flask app template folder: {app.template_folder}")
    
#     return app














# # app/__init__.py
# from flask import Flask
# from flask_cors import CORS  
# from datetime import timedelta
# import os
# from app.utils.db import init_db
# from flask_mail import Mail
# from app.config import Config

# mail = Mail()

# def create_app():
#     # Create Flask app with correct template folder
#     base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#     template_dir = os.path.join(base_dir, 'templates')
#     static_dir = os.path.join(base_dir, 'app', 'static')
    
#     app = Flask(__name__, 
#                 template_folder=template_dir,
#                 static_folder=static_dir)
    
#     # Configure CORS - Add this right after Flask app creation
#     CORS(app,
#          resources={
#              r"/api/*": {
#                  "origins": "*",
#                  "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
#                  "allow_headers": ["Content-Type", "Authorization"]
#              },
#              r"/auth/*": {
#                  "origins": "*",
#                  "supports_credentials": True
#              }
#          },
#          supports_credentials=True)
    
#     # Load configuration
#     app.config.from_object(Config)
    
#     # Configure session
#     app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=1)
#     app.config['SESSION_COOKIE_SECURE'] = True
#     app.config['SESSION_COOKIE_HTTPONLY'] = True 
#     app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    
#     # Initialize Flask-Mail
#     mail.init_app(app)
    
#     # Ensure template folder exists
#     if not os.path.exists(app.template_folder):
#         os.makedirs(app.template_folder)
#         print(f"Created template folder at: {app.template_folder}")
#     else:
#         print(f"Template folder exists at: {app.template_folder}")
    
#     # Initialize database
#     with app.app_context():
#         init_db(app)
    
#     # Register blueprints (import here to avoid circular imports)
#     from app.routes.auth import bp as auth_bp
#     from app.routes.chat import bp as chat_bp
#     from app.routes.api_key import bp as api_key_bp
#     from app.routes.files import bp as file_bp
#     from app.routes.chatbot_routes import bp as chatbot_bp
#     from app.routes.survey import bp as survey_bp

#     # Register blueprints with appropriate prefixes
#     app.register_blueprint(auth_bp, url_prefix='/auth')
#     app.register_blueprint(chat_bp)
#     app.register_blueprint(api_key_bp)
#     app.register_blueprint(file_bp)
#     app.register_blueprint(chatbot_bp, url_prefix='/api')
#     app.register_blueprint(survey_bp, url_prefix='/api')
    
#     print(f"Flask app template folder: {app.template_folder}")
    
#     return app









# app/__init__.py
from flask import Flask, request, redirect, session
from flask_cors import CORS
from datetime import timedelta
import logging
import os

logger = logging.getLogger(__name__)

# Disable tqdm threading and tokenizer parallelism to prevent "cannot start new thread" errors
# This must be set BEFORE any imports that use these libraries
os.environ['TQDM_DISABLE'] = '1'
os.environ['TOKENIZERS_PARALLELISM'] = 'false'

from app.utils.db import init_db, close_db
from flask_mail import Mail
from app.config import Config
from app.celery_app import init_celery



mail = Mail()

def create_app():
    # Create Flask app with correct template folder
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_dir = os.path.join(base_dir, 'templates')
    static_dir = os.path.join(base_dir, 'static')
    
    app = Flask(__name__, 
                template_folder=template_dir,
                static_folder=static_dir)
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)


    
    # Configure CORS - FIXED VERSION
    CORS(app,
         resources={
             r"/api/*": {
                 "origins": ["http://localhost:3000", "http://localhost:8080", "http://127.0.0.1:3000", "http://127.0.0.1:8080"],  # Specify your frontend URLs
                 "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                 "allow_headers": ["Content-Type", "Authorization", "X-Requested-With"],
                 "supports_credentials": True,  # This was missing!
                 "expose_headers": ["Content-Type", "Authorization"]
             },
             r"/auth/*": {
                 "origins": ["http://localhost:3000", "http://localhost:8080", "http://127.0.0.1:3000", "http://127.0.0.1:8080"],
                 "supports_credentials": True,
                 "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
                 "allow_headers": ["Content-Type", "Authorization", "X-Requested-With"]
             }
         },
         supports_credentials=True)
    
    # Load configuration
    app.config.from_object(Config)
    
    # Set max content length for file uploads (200MB; matches nginx client_max_body_size)
    app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024
    
    # Configure session - UPDATED for CORS
    app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=24)
    # Use secure cookies in non-local environments so sessions are never sent
    # over plain HTTP in staging/production. Local dev continues to work on http.
    is_local_env = str(app.config.get('ENV', 'local')).lower() == 'local'
    app.config['SESSION_COOKIE_SECURE'] = not is_local_env
    app.config['SESSION_COOKIE_HTTPONLY'] = True 
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    
    # Initialize Flask-Mail
    mail.init_app(app)
    
    # Ensure template folder exists
    if not os.path.exists(app.template_folder):
        os.makedirs(app.template_folder)
        print(f"Created template folder at: {app.template_folder}")
    else:
        print(f"Template folder exists at: {app.template_folder}")
    
    # Register database cleanup function
    app.teardown_appcontext(close_db)

    # ------------------------------------------------------------------
    # Generic DB-session recovery on uncaught exceptions
    # ------------------------------------------------------------------
    # Without this, a mid-request DB error (e.g. a bad query) can leave the
    # per-request/thread-local SQLAlchemy session in a failed transaction
    # state (psycopg2.errors.InFailedSqlTransaction). Any subsequent query
    # on that same session -- whether later in the same request or in the
    # next request handled by the same worker thread (scoped_session is
    # thread-local) -- then fails too, even though it is otherwise
    # unrelated. close_db() already rolls back on commit failure at
    # teardown, but that does not help an exception that propagates before
    # reaching teardown, nor does it catch the case where application code
    # itself already swallowed a DB error without rolling back. Rolling
    # back here, for any uncaught exception, guarantees the session is
    # never left aborted for the next query to inherit.
    @app.errorhandler(Exception)
    def _rollback_db_on_uncaught_exception(e):
        from werkzeug.exceptions import HTTPException

        if isinstance(e, HTTPException):
            # Must *return* HTTPException (404/403/etc.), not re-raise.
            # Re-raising from an Exception handler makes Flask emit 500 —
            # which broke removed routes like /api/lms/students/me/progress/by-topic.
            return e

        try:
            from flask import g
            db = g.get('db', None)
            if db is not None:
                db.rollback()
        except Exception:
            logger.error("Failed to roll back DB session after uncaught exception", exc_info=True)

        # Preserve existing behavior (debug traceback / generic 500) by
        # re-raising after the rollback side effect.
        raise e
    
    # Initialize database and (optionally) heavy startup components.
    # For local verification scripts we can skip expensive startup work.
    skip_extra_startup = str(os.getenv("SKIP_EXTRA_STARTUP", "false")).lower() in ("1", "true", "yes")
    skip_db_init = str(os.getenv("SKIP_DB_INIT", "false")).lower() in ("1", "true", "yes")
    with app.app_context():
        if not skip_db_init:
            init_db(app)
        # Always ensure default admin exists (lightweight; required for local SQLite login)
        from app.utils.admin_init import create_default_admin
        create_default_admin()
        if not skip_extra_startup:
            # Initialize Lesson Q&A LangGraph (Postgres checkpointer setup + compile).
            # This MUST run once on startup so that:
            #   - PostgresSaver.setup() creates checkpoint tables, and
            #   - the compiled graph is ready for use in request handlers.
            try:
                from app.services.lesson.lesson_qa_graph import init_lesson_qa_graph
                init_lesson_qa_graph()
            except Exception as e:
                # Fail loudly in logs; app startup should surface this in staging.
                import traceback
                print("Failed to initialize Lesson Q&A LangGraph:", e)
                traceback.print_exc()
            # Gunicorn creates the Flask app independently in every worker. Loading the
            # existing cross-encoder here removes the first-query cold start without
            # changing its model, inputs, scores, or ranking behavior.
            try:
                from app.utils.rag_vectorstore import preload_cross_encoder
                if not preload_cross_encoder():
                    logger.warning("RAG cross-encoder was not preloaded; lazy loading remains available")
            except Exception:
                logger.warning("RAG cross-encoder startup preload failed", exc_info=True)
    
    # Register blueprints (import here to avoid circular imports)
    from app.routes.auth import bp as auth_bp
    from app.routes.chat import bp as chat_bp
    from app.routes.api_key import bp as api_key_bp
    from app.routes.files import bp as file_bp
    from app.routes.chatbot_routes import bp as chatbot_bp
    from app.routes.survey import bp as survey_bp
    from app.routes.lesson_routes import bp as lesson_bp
    from app.routes.rag_routes import bp as rag_bp
    from app.routes.subscription import bp as subscription_bp
    from app.routes.admin_routes import bp as admin_bp
    from app.routes.student_reporting_routes import bp as student_reporting_bp
    from app.routes.load_test_routes import bp as load_test_bp

    # Register blueprints with appropriate prefixes
    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(chat_bp)
    app.register_blueprint(api_key_bp, url_prefix='/api-key')
    app.register_blueprint(file_bp)
    app.register_blueprint(chatbot_bp, url_prefix='/api')
    app.register_blueprint(survey_bp, url_prefix='/api')
    app.register_blueprint(lesson_bp, url_prefix='/api/lessons')
    app.register_blueprint(rag_bp, url_prefix='/api/rag')
    app.register_blueprint(subscription_bp, url_prefix='/subscription')
    app.register_blueprint(admin_bp)
    app.register_blueprint(student_reporting_bp)
    from app.routes.tutor_usage_routes import bp as tutor_usage_bp
    app.register_blueprint(tutor_usage_bp)
    app.register_blueprint(load_test_bp, url_prefix='/api/load-test')
    from app.routes.consultant_routes import bp as consultant_bp
    app.register_blueprint(consultant_bp, url_prefix='/api/consultant')
    from app.routes.lms_routes import bp as lms_bp
    app.register_blueprint(lms_bp, url_prefix='/api/lms')
    from app.routes.scenario_routes import bp as scenario_bp
    app.register_blueprint(scenario_bp, url_prefix='/api/lms/scenario')
    from app.routes.teacher_insights_routes import bp as teacher_insights_bp
    app.register_blueprint(teacher_insights_bp)

    # Serve teacher dashboard static assets (css, js, assets from teacherfrontend)
    from flask import send_from_directory
    teacherfrontend_dir = os.path.join(base_dir, 'teacherfrontend')
    @app.route('/teacher-static/<path:filename>')
    def teacher_static(filename):
        return send_from_directory(teacherfrontend_dir, filename)

    # Register RBAC template helpers
    from app.rbac.template_helpers import TEMPLATE_HELPERS
    for name, func in TEMPLATE_HELPERS.items():
        app.jinja_env.globals[name] = func

    @app.context_processor
    def inject_platform_theme():
        try:
            from app.services.theme_service import theme_to_css_block
            return {"platform_theme_css": theme_to_css_block()}
        except Exception:
            return {"platform_theme_css": ""}

    @app.route("/api/platform-theme")
    def platform_theme_api():
        from app.services.theme_service import get_platform_theme, list_theme_presets
        from flask import jsonify
        return jsonify({
            "success": True,
            "theme": get_platform_theme(),
            "presets": list_theme_presets(),
        })

    # ------------------------------------------------------------------
    # Canonical HTTPS enforcement
    # ------------------------------------------------------------------
    @app.before_request
    def _llm_telemetry_request_context():
        try:
            from app.utils.llm_gateway import init_flask_request_llm_telemetry

            init_flask_request_llm_telemetry()
        except Exception:
            pass

    @app.teardown_request
    def _llm_telemetry_request_teardown(exc):
        try:
            from app.utils.llm_gateway import teardown_flask_request_llm_telemetry

            teardown_flask_request_llm_telemetry(exc)
        except Exception:
            pass

    @app.before_request
    def _drop_deactivated_sessions():
        """Log out a deleted or deactivated account on its next request.

        Many routes check ``'user_id' in session`` inline instead of using a
        login_required decorator, so the check has to run app-wide.
        """
        if 'user_id' in session and not (request.path or '').startswith('/static/'):
            from app.utils.auth import sync_session_user

            sync_session_user()

    @app.before_request
    def _enforce_https_in_proxy_setups():
        """
        Enforce HTTPS for staging/production when requests accidentally arrive
        over HTTP.

        We rely on X-Forwarded-Proto when running behind nginx or another
        reverse proxy. For local development (ENV=local) this guard is a no-op.
        """
        env = str(app.config.get('ENV', 'local')).lower()
        if env == 'local':
            return None

        # Prefer proxy header when present, otherwise fall back to Flask scheme
        proto = request.headers.get('X-Forwarded-Proto', request.scheme or 'http').lower()
        if proto == 'http':
            # Upgrade to HTTPS while preserving host + path + query.
            url = request.url.replace('http://', 'https://', 1)
            # 308 keeps method/body for non-GET/HEAD.
            return redirect(url, code=308)

    print(f"Flask app template folder: {app.template_folder}")
    
    # Initialize Celery only when PDF ingestion uses Celery (production).
    # When USE_CELERY_FOR_INGESTION is False (e.g. local dev), no Redis/Celery worker is needed.
    if app.config.get('USE_CELERY_FOR_INGESTION', False):
        init_celery(app)
    else:
        print("Celery disabled for ingestion (USE_CELERY_FOR_INGESTION=false). PDF ingestion will run in-process.")

    return app




