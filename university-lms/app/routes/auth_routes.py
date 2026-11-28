import logging
import secrets
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash
from database import execute_db, get_setting, query_db
from auth import get_current_user, login_user, logout_user
from extensions import limiter
from forms import ForgotPasswordForm, LoginForm, ResetPasswordForm
from services.activity_service import track_activity
from services.audit_service import log_audit
from services.auth_service import (
    consume_password_reset_token,
    create_password_reset_token,
    get_user_2fa,
    verify_password_reset_token,
    verify_totp_code,
)
from services.email_service import send_password_reset_email
from services.sso_service import (
    authenticate_sso_claims,
    build_sso_authorization_url,
    exchange_sso_code_for_userinfo,
    format_saml_or_oidc_status,
)

auth_bp = Blueprint("auth_bp", __name__)
logger = logging.getLogger(__name__)


def _begin_authenticated_login(user, identifier):
    """Apply maintenance/system-lock/2FA checks identically for password and school SSO logins."""
    if user["role"] != "admin":
        if get_setting("system_lock", "0") == "1":
            flash(
                "HỆ THỐNG HIỆN ĐANG BỊ KHÓA. Hệ thống hiện đang tạm thời bị khóa theo quyết định của Quản trị viên.",
                "danger",
            )
            return redirect(url_for("common_bp.system_locked"))
        if get_setting("maintenance_mode", "0") == "1":
            flash(
                "HỆ THỐNG ĐANG BẢO TRÌ. Hệ thống LMS hiện đang được bảo trì để nâng cấp. Vui lòng quay lại sau.",
                "warning",
            )
            return redirect(url_for("common_bp.maintenance"))

    two_fa = get_user_2fa(user["id"])
    if two_fa and two_fa["is_enabled"]:
        session.clear()
        session["pending_2fa_user_id"] = user["id"]
        next_url = request.args.get("next")
        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            session["pending_2fa_next"] = next_url
        return redirect(url_for("auth_bp.verify_2fa"))

    return _complete_login_session(user, identifier)


def _redirect_for_role(role):
    if role == "admin":
        return redirect(url_for("admin_bp.dashboard"))
    if role == "teacher":
        return redirect(url_for("teacher_bp.dashboard"))
    return redirect(url_for("student_bp.dashboard"))


def _complete_login_session(user, login_identifier):
    ip_addr = request.remote_addr or "127.0.0.1"
    user_agent_str = request.headers.get("User-Agent", "")[:250]

    execute_db(
        "INSERT INTO login_history (user_id, email, status, ip_address, user_agent) VALUES (?, ?, 'SUCCESS', ?, ?)",
        (user["id"], user["email"], ip_addr, user_agent_str),
    )
    track_activity(user["id"], event_type="LOGIN", metadata={"role": user["role"]})
    log_audit(
        user_id=user["id"],
        user_email=user["email"],
        user_role=user["role"],
        action="LOGIN_SUCCESS",
        target_type="session",
    )

    next_url = session.pop("pending_2fa_next", None) or request.args.get("next")
    login_user(user)
    flash(f"Đăng nhập thành công! Xin chào {user['full_name']}.", "success")

    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return redirect(next_url)
    return _redirect_for_role(user["role"])


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit(lambda: current_app.config.get("LOGIN_RATE_LIMIT", "25 per minute"), methods=["POST"])
def login():
    current_user = get_current_user()
    if current_user:
        if current_user["role"] != "admin":
            if get_setting("system_lock", "0") == "1":
                return redirect(url_for("common_bp.system_locked"))
            if get_setting("maintenance_mode", "0") == "1":
                return redirect(url_for("common_bp.maintenance"))
        return _redirect_for_role(current_user["role"])

    if request.method == "POST":
        form = LoginForm(request.form)
        identifier = (form.email.data or "").strip()
        password = (form.password.data or "").strip()

        if not form.validate():
            flash("Vui lòng điền đầy đủ Email / Mã SV và Mật khẩu.", "danger")
            return render_template("auth/login.html", email=identifier), 400

        user = query_db(
            """
            SELECT u.* FROM users u
            LEFT JOIN students st ON u.id = st.user_id
            WHERE u.email = ? OR st.student_code = ?
            """,
            (identifier, identifier),
            one=True,
        )
        password_ok = bool(user and check_password_hash(user["password_hash"], password))

        ip_addr = request.remote_addr or "127.0.0.1"
        user_agent_str = request.headers.get("User-Agent", "")[:250]

        if password_ok:
            if not user["is_active"]:
                execute_db(
                    "INSERT INTO login_history (user_id, email, status, ip_address, user_agent) VALUES (?, ?, 'LOCKED', ?, ?)",
                    (user["id"], user["email"], ip_addr, user_agent_str),
                )
                log_audit(
                    user_id=user["id"],
                    user_email=user["email"],
                    user_role=user["role"],
                    action="LOGIN_BLOCKED_LOCKED",
                    target_type="user",
                    target_id=user["id"],
                )
                flash("Tài khoản của bạn đã bị khóa. Vui lòng liên hệ Admin.", "danger")
                return render_template("auth/login.html", email=identifier, sso_status=format_saml_or_oidc_status()), 403

            return _begin_authenticated_login(user, identifier)
        else:
            execute_db(
                "INSERT INTO login_history (user_id, email, status, ip_address, user_agent) VALUES (?, ?, 'FAILED', ?, ?)",
                (user["id"] if user else None, "redacted", ip_addr, user_agent_str),
            )
            log_audit(
                user_id=user["id"] if user else None,
                user_email=user["email"] if user else "",
                user_role=user["role"] if user else "unknown",
                action="LOGIN_FAILED",
                target_type="session",
            )
            logger.info("Failed login attempt from IP %s", ip_addr)
            flash("Email / Mã SV hoặc Mật khẩu không chính xác.", "danger")
            return render_template("auth/login.html", email=identifier, sso_status=format_saml_or_oidc_status()), 401

    return render_template("auth/login.html", sso_status=format_saml_or_oidc_status())


@auth_bp.route("/auth/sso/<provider>")
@limiter.limit("15 per minute")
def sso_login(provider):
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    redirect_uri = url_for("auth_bp.sso_callback", provider=provider, _external=True)
    auth_url, state_bundle, err = build_sso_authorization_url(provider, redirect_uri, state=state, nonce=nonce)
    if err or not auth_url:
        flash(err or "Không thể khởi tạo đăng nhập SSO.", "warning")
        return redirect(url_for("auth_bp.login"))
    session["sso_state"] = state_bundle["state"]
    session["sso_nonce"] = state_bundle["nonce"]
    session["sso_provider"] = provider
    return redirect(auth_url)


@auth_bp.route("/auth/sso/<provider>/callback")
@limiter.limit("15 per minute")
def sso_callback(provider):
    expected_state = session.pop("sso_state", None)
    session.pop("sso_nonce", None)
    session.pop("sso_provider", None)
    incoming_state = request.args.get("state", "")
    code = request.args.get("code", "")

    if not expected_state or not incoming_state or not secrets.compare_digest(expected_state, incoming_state):
        flash("Phiên xác thực SSO không hợp lệ hoặc đã hết hạn (state mismatch).", "danger")
        return render_template("auth/login.html", sso_status=format_saml_or_oidc_status()), 400
    if not code:
        flash("Nhà cung cấp SSO không trả về mã xác thực hợp lệ.", "danger")
        return render_template("auth/login.html", sso_status=format_saml_or_oidc_status()), 400

    redirect_uri = url_for("auth_bp.sso_callback", provider=provider, _external=True)
    claims, err = exchange_sso_code_for_userinfo(provider, code, redirect_uri)
    if err or not claims:
        flash(err or "Lỗi trao đổi thông tin SSO.", "danger")
        return render_template("auth/login.html", sso_status=format_saml_or_oidc_status()), 403

    user, status_code, auth_err = authenticate_sso_claims(provider, claims)
    if auth_err or not user:
        log_audit(
            user_email=claims.get("email", ""),
            user_role="unknown",
            action="SSO_LOGIN_REJECTED",
            target_type="session",
            details={"provider": provider, "reason": auth_err},
        )
        flash(auth_err or "Đăng nhập SSO bị từ chối.", "danger")
        return render_template("auth/login.html", sso_status=format_saml_or_oidc_status()), status_code

    return _begin_authenticated_login(user, user["email"])


@auth_bp.route("/2fa/verify", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def verify_2fa():
    pending_uid = session.get("pending_2fa_user_id")
    if not pending_uid:
        return redirect(url_for("auth_bp.login"))

    user = query_db("SELECT * FROM users WHERE id = ? AND is_active = 1", (pending_uid,), one=True)
    two_fa = get_user_2fa(pending_uid) if user else None
    if not user or not two_fa or not two_fa["is_enabled"]:
        session.pop("pending_2fa_user_id", None)
        return redirect(url_for("auth_bp.login"))

    if request.method == "POST":
        code = request.form.get("totp_code", "").strip()
        if verify_totp_code(two_fa["secret"], code):
            session.pop("pending_2fa_user_id", None)
            return _complete_login_session(user, user["email"])
        log_audit(
            user_id=user["id"],
            user_email=user["email"],
            user_role=user["role"],
            action="2FA_FAILED",
            target_type="session",
        )
        flash("Mã xác thực 2FA (TOTP) không chính xác hoặc đã hết hạn.", "danger")
        return render_template("auth/verify_2fa.html"), 401

    return render_template("auth/verify_2fa.html")


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    flash("Chức năng đăng ký tài khoản công khai đã đóng. Vui lòng liên hệ Quản trị viên để được cấp tài khoản.", "info")
    return redirect(url_for("auth_bp.login"))


@auth_bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def forgot_password():
    if request.method == "POST":
        form = ForgotPasswordForm(request.form)
        email_input = (request.form.get("email") or "").strip()
        if not email_input or not form.validate():
            flash("Vui lòng nhập một địa chỉ email hợp lệ.", "danger")
            return render_template("auth/forgot_password.html"), 400

        user = query_db(
            "SELECT id, email, full_name, role, is_active FROM users WHERE email = ?",
            (email_input,),
            one=True,
        )
        if user and user["is_active"]:
            raw_token = create_password_reset_token(user["id"], ttl_minutes=30)
            reset_url = url_for("auth_bp.reset_password", token=raw_token, _external=True)
            send_password_reset_email(user["email"], user["full_name"], reset_url, expire_minutes=30)
            log_audit(
                user_id=user["id"],
                user_email=user["email"],
                user_role=user["role"],
                action="PASSWORD_RESET_REQUESTED",
                target_type="user",
                target_id=user["id"],
            )

        # Always return uniform neutral message regardless of whether email exists (prevents account enumeration)
        flash(
            "Nếu địa chỉ email tồn tại trong hệ thống, liên kết đặt lại mật khẩu dùng một lần (hiệu lực 30 phút) đã được gửi tới hộp thư của bạn.",
            "info",
        )
    return render_template("auth/forgot_password.html")


@auth_bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def reset_password(token):
    token_row = verify_password_reset_token(token)
    if not token_row:
        flash("Liên kết đặt lại mật khẩu không hợp lệ, đã sử dụng hoặc đã hết hạn.", "danger")
        return redirect(url_for("auth_bp.forgot_password"))

    if request.method == "POST":
        form = ResetPasswordForm(request.form)
        new_password = (form.new_password.data or "").strip()
        confirm_password = (form.confirm_password.data or "").strip()
        if not form.validate():
            flash("Mật khẩu mới phải có từ 6 đến 128 ký tự.", "danger")
            return render_template("auth/reset_password.html", token=token), 400
        if new_password != confirm_password:
            flash("Mật khẩu xác nhận không trùng khớp.", "danger")
            return render_template("auth/reset_password.html", token=token), 400

        ok, msg = consume_password_reset_token(token, new_password)
        if ok:
            flash(msg, "success")
            return redirect(url_for("auth_bp.login"))
        flash(msg, "danger")
        return redirect(url_for("auth_bp.forgot_password"))

    return render_template("auth/reset_password.html", token=token)


@auth_bp.route("/logout")
def logout():
    logout_user()
    flash("Bạn đã đăng xuất khỏi hệ thống thành công.", "info")
    return redirect(url_for("auth_bp.login"))
