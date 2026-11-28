import os
import secrets
from flask import Flask, jsonify, redirect, request, url_for
from flask_wtf.csrf import CSRFError
from database import close_db, query_db, init_db
from auth import get_current_user
from extensions import csrf, limiter


_DISALLOWED_PLACEHOLDERS = {
    "",
    "lms-university-secret-key-2026-secure",
    "CHANGE_ME_GENERATE_RANDOM_HEX_KEY",
    "dev",
    "secret",
}


def _resolve_secret_key(app, test_config=None):
    if test_config and test_config.get("SECRET_KEY"):
        return test_config["SECRET_KEY"]

    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key and env_key not in _DISALLOWED_PLACEHOLDERS and len(env_key) >= 16:
        return env_key

    if app.config.get("TESTING"):
        return secrets.token_hex(32)

    os.makedirs(app.instance_path, exist_ok=True)
    key_file = os.path.join(app.instance_path, ".secret_key")
    if os.path.exists(key_file):
        try:
            with open(key_file, "r", encoding="utf-8") as f:
                saved = f.read().strip()
            if saved and len(saved) >= 32:
                return saved
        except OSError:
            pass

    generated = secrets.token_hex(32)
    try:
        with open(key_file, "w", encoding="utf-8") as f:
            f.write(generated)
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return generated


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)

    # Load environment variables from .env if present
    env_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    if os.path.exists(env_file):
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip())
        except Exception:
            pass

    if test_config:
        app.config.update(test_config)

    app.config["SECRET_KEY"] = _resolve_secret_key(app, test_config=test_config)
    app.config.setdefault(
        "UPLOAD_FOLDER",
        os.path.join(os.path.dirname(app.root_path), "uploads"),
    )
    app.config.setdefault(
        "MAX_CONTENT_LENGTH",
        int(os.environ.get("MAX_UPLOAD_SIZE_MB", 16)) * 1024 * 1024,
    )
    app.config.setdefault("WTF_CSRF_ENABLED", True)
    app.config.setdefault("WTF_CSRF_TIME_LIMIT", 7200)
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("SESSION_COOKIE_SECURE", os.environ.get("SESSION_COOKIE_SECURE", "0") == "1")
    app.config.setdefault("RATELIMIT_ENABLED", True)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    # Initialize extensions
    csrf.init_app(app)
    limiter.init_app(app)

    # Initialize DB schema & run pending migrations
    init_db(app.config.get("DATABASE"))

    # Register blueprints
    from routes.auth_routes import auth_bp
    from routes.student_routes import student_bp
    from routes.teacher_routes import teacher_bp
    from routes.admin_routes import admin_bp
    from routes.common_routes import common_bp
    from routes.api_routes import api_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(common_bp)
    app.register_blueprint(api_bp)

    @app.teardown_appcontext
    def teardown_db(exception):
        close_db(exception)

    @app.template_filter("safe_str")
    def safe_str(val):
        if val is None:
            return ""
        return str(val)

    @app.after_request
    def apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        msg = "Phiên làm việc hoặc CSRF token không hợp lệ. Vui lòng tải lại trang."
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"success": False, "message": msg}), 400
        return msg, 400

    @app.errorhandler(413)
    def handle_file_too_large(error):
        msg = "Dung lượng tệp vượt quá giới hạn cho phép (tối đa 16 MB)."
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"success": False, "message": msg}), 413
        return msg, 413

    @app.errorhandler(429)
    def handle_rate_limit(error):
        msg = "Bạn đã gửi quá nhiều yêu cầu trong thời gian ngắn. Vui lòng thử lại sau."
        if request.is_json or request.path.startswith("/api/"):
            return jsonify({"success": False, "message": msg}), 429
        return msg, 429

    @app.before_request
    def check_system_status():
        from database import get_setting

        # Allow static files
        if request.path.startswith("/static"):
            return None

        exempt_endpoints = {
            "common_bp.maintenance",
            "common_bp.system_locked",
            "common_bp.pwa_service_worker",
            "common_bp.lti_jwks",
            "common_bp.verify_badge_page",
            "common_bp.interop_export_open_badges_30",
            "common_bp.interop_verify_open_badges_30",
            "auth_bp.login",
            "auth_bp.logout",
            "auth_bp.sso_login",
            "auth_bp.sso_callback",
            "auth_bp.verify_2fa",
            "auth_bp.forgot_password",
            "auth_bp.reset_password",
            "api_bp.health",
        }
        if request.endpoint in exempt_endpoints:
            return None

        user = get_current_user()
        if user and user["role"] == "admin":
            return None

        if get_setting("system_lock", "0") == "1":
            return redirect(url_for("common_bp.system_locked"))

        if get_setting("maintenance_mode", "0") == "1":
            return redirect(url_for("common_bp.maintenance"))

        return None

    @app.context_processor
    def inject_user_context():
        user = get_current_user()
        unread_count = 0
        if user:
            res = query_db(
                "SELECT COUNT(*) as count FROM notifications WHERE user_id = ? AND is_read = 0",
                (user["id"],),
                one=True,
            )
            if res:
                unread_count = res["count"]
        return dict(current_user=user, unread_notifications_count=unread_count)

    @app.route("/")
    def index():
        user = get_current_user()
        if user:
            if user["role"] == "admin":
                return redirect(url_for("admin_bp.dashboard"))
            elif user["role"] == "teacher":
                return redirect(url_for("teacher_bp.dashboard"))
            else:
                return redirect(url_for("student_bp.dashboard"))
        return redirect(url_for("auth_bp.login"))

    @app.cli.command("process-email-queue")
    def process_email_queue_cmd():
        """Scan upcoming assignment deadlines and dispatch queued notification emails."""
        from services.email_service import enqueue_upcoming_deadline_reminders, process_email_queue

        queued = enqueue_upcoming_deadline_reminders(hours_ahead=48)
        stats = process_email_queue(limit=100)
        print(f"Deadlines queued={queued}, processed={stats['processed']}, sent={stats['sent']}, failed={stats['failed']}")

    @app.cli.command("backup-db")
    def backup_db_cmd():
        """Create a verified backup snapshot and retain latest 14 backups."""
        from backup_recovery import backup_database, prune_old_backups

        path = backup_database()
        removed = prune_old_backups(retain=14)
        print(f"Backup created={path}, pruned={removed}")

    return app
