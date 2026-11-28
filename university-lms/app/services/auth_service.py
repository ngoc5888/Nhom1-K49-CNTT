import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import abort, flash, jsonify, redirect, request, url_for
from werkzeug.security import generate_password_hash
from database import query_db, execute_db
from auth import get_current_user
from services.audit_service import log_audit


def _utc_now():
    return datetime.now(timezone.utc)


def _hash_token(raw_token):
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ==============================================================================
# Password Reset Tokens (One-Time, Expiring)
# ==============================================================================

def create_password_reset_token(user_id, ttl_minutes=30):
    """Generate a cryptographically random one-time reset token expiring in ttl_minutes."""
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    now_iso = _utc_now().isoformat()
    expires_iso = (_utc_now() + timedelta(minutes=ttl_minutes)).isoformat()

    # Invalidate previously unused tokens for this user
    execute_db(
        "UPDATE password_reset_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
        (now_iso, user_id),
    )
    execute_db(
        """
        INSERT INTO password_reset_tokens (user_id, token_hash, expires_at)
        VALUES (?, ?, ?)
        """,
        (user_id, token_hash, expires_iso),
    )
    return raw_token


def verify_password_reset_token(raw_token):
    """Return valid token row dict or None if missing, expired, or already used."""
    if not raw_token or len(raw_token) < 16:
        return None
    token_hash = _hash_token(raw_token)
    row = query_db(
        """
        SELECT prt.*, u.email, u.full_name, u.is_active
        FROM password_reset_tokens prt
        JOIN users u ON prt.user_id = u.id
        WHERE prt.token_hash = ?
        """,
        (token_hash,),
        one=True,
    )
    if not row or row["used_at"] is not None or not row["is_active"]:
        return None
    try:
        expires_at = datetime.fromisoformat(row["expires_at"])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
    except Exception:
        return None
    if _utc_now() > expires_at:
        return None
    return dict(row)


def consume_password_reset_token(raw_token, new_password):
    """Validate token and password, update user's password hash, and mark token used."""
    row = verify_password_reset_token(raw_token)
    if not row:
        return False, "Liên kết đặt lại mật khẩu không hợp lệ hoặc đã hết hạn."
    if not new_password or len(new_password) < 6:
        return False, "Mật khẩu mới phải có ít nhất 6 ký tự."

    now_iso = _utc_now().isoformat()
    new_hash = generate_password_hash(new_password)
    execute_db("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, row["user_id"]))
    execute_db("UPDATE password_reset_tokens SET used_at = ? WHERE id = ?", (now_iso, row["id"]))

    log_audit(
        user_id=row["user_id"],
        user_email=row["email"],
        user_role="",
        action="PASSWORD_RESET_COMPLETED",
        target_type="user",
        target_id=row["user_id"],
    )
    return True, "Đặt lại mật khẩu thành công! Bạn có thể đăng nhập bằng mật khẩu mới."


# ==============================================================================
# TOTP Two-Factor Authentication (RFC 6238, Pure Python)
# ==============================================================================

def generate_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at(secret, counter):
    padded = secret.upper() + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{code_int % 1000000:06d}"


def get_current_totp(secret, interval=30):
    return _totp_at(secret, int(time.time() // interval))


def verify_totp_code(secret, code, window=1, interval=30):
    clean = (code or "").strip().replace(" ", "")
    if not clean.isdigit() or len(clean) != 6 or not secret:
        return False
    current_counter = int(time.time() // interval)
    for offset in range(-window, window + 1):
        expected = _totp_at(secret, current_counter + offset)
        if hmac.compare_digest(expected, clean):
            return True
    return False


def get_totp_uri(secret, email, issuer="University LMS"):
    return f"otpauth://totp/{issuer}:{email}?secret={secret}&issuer={issuer}&digits=6&period=30"


def get_user_2fa(user_id):
    return query_db("SELECT * FROM user_2fa WHERE user_id = ?", (user_id,), one=True)


def save_user_2fa_secret(user_id, secret, enabled=0):
    execute_db(
        """
        INSERT INTO user_2fa (user_id, secret, is_enabled, enabled_at)
        VALUES (?, ?, ?, CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END)
        ON CONFLICT(user_id) DO UPDATE SET
            secret = excluded.secret,
            is_enabled = excluded.is_enabled,
            enabled_at = CASE WHEN excluded.is_enabled = 1 THEN CURRENT_TIMESTAMP ELSE NULL END
        """,
        (user_id, secret, enabled, enabled),
    )


def disable_user_2fa(user_id):
    execute_db("DELETE FROM user_2fa WHERE user_id = ?", (user_id,))


# ==============================================================================
# Resource Ownership & Data-Level Authorization Helpers
# ==============================================================================

def is_course_teacher(user_id, course_id):
    if not user_id or not course_id:
        return False
    row = query_db(
        "SELECT id FROM courses WHERE id = ? AND teacher_id = ?",
        (course_id, user_id),
        one=True,
    )
    return row is not None


def is_student_enrolled(student_id, course_id):
    if not student_id or not course_id:
        return False
    row = query_db(
        "SELECT id FROM enrollments WHERE course_id = ? AND student_id = ? AND status = 'active'",
        (course_id, student_id),
        one=True,
    )
    return row is not None


def _deny_access(message="Bạn không có quyền thao tác trên lớp học phần hoặc dữ liệu này."):
    if request.is_json or request.path.startswith("/api/"):
        return jsonify({"success": False, "message": message}), 403
    flash(message, "danger")
    abort(403)


def require_course_teacher(param_name="course_id"):
    """Decorator enforcing that current teacher owns the specified course_id (admin allowed)."""
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if not user:
                return redirect(url_for("auth_bp.login"))
            if user["role"] == "admin":
                return f(*args, **kwargs)
            course_id = kwargs.get(param_name) or request.form.get(param_name) or request.args.get(param_name)
            if not course_id and request.is_json:
                data = request.get_json(silent=True) or {}
                course_id = data.get(param_name)
            if not is_course_teacher(user["id"], course_id):
                return _deny_access("Bạn không được phân công giảng dạy lớp học phần này.")
            return f(*args, **kwargs)
        return wrapped
    return decorator


def require_enrollment(param_name="course_id"):
    """Decorator enforcing that current student is actively enrolled in course_id."""
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            user = get_current_user()
            if not user:
                return redirect(url_for("auth_bp.login"))
            if user["role"] == "admin":
                return f(*args, **kwargs)
            course_id = kwargs.get(param_name) or request.form.get(param_name) or request.args.get(param_name)
            if not is_student_enrolled(user["id"], course_id):
                return _deny_access("Bạn chưa đăng ký tham gia lớp học phần này.")
            return f(*args, **kwargs)
        return wrapped
    return decorator
