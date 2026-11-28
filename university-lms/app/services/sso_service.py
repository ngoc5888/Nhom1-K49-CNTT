import os
import secrets
from urllib.parse import urlencode
from database import execute_db, query_db

DEFAULT_ALLOWED_SSO_DOMAINS = ("hpu2.edu.vn", "lms.university.edu.vn")


def get_allowed_sso_domains():
    """Return lowercase allowed school email domains for SSO authentication."""
    raw = os.environ.get("SSO_ALLOWED_DOMAINS", "").strip()
    if raw:
        domains = tuple(d.strip().lower().lstrip("@") for d in raw.split(",") if d.strip())
        if domains:
            return domains
    return DEFAULT_ALLOWED_SSO_DOMAINS


def is_allowed_sso_email(email):
    """Ensure authenticated SSO account strictly belongs to an authorized school domain."""
    if not email or "@" not in email:
        return False
    domain = email.rsplit("@", 1)[-1].strip().lower()
    return domain in get_allowed_sso_domains()


def get_sso_provider_config(provider):
    """Retrieve OAuth2/OIDC configuration for 'google' or 'microsoft'."""
    p = (provider or "").strip().lower()
    if p == "google":
        client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        client_secret = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
        return {
            "provider": "google",
            "label": "Google Workspace (HPU2)",
            "configured": bool(client_id and client_secret),
            "client_id": client_id,
            "client_secret": client_secret,
            "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_url": "https://oauth2.googleapis.com/token",
            "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
            "scope": "openid email profile",
        }
    if p == "microsoft":
        client_id = os.environ.get("MICROSOFT_CLIENT_ID", "").strip()
        client_secret = os.environ.get("MICROSOFT_CLIENT_SECRET", "").strip()
        tenant = os.environ.get("MICROSOFT_TENANT_ID", "common").strip()
        return {
            "provider": "microsoft",
            "label": "Microsoft 365 (Office trường)",
            "configured": bool(client_id and client_secret),
            "client_id": client_id,
            "client_secret": client_secret,
            "authorize_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
            "token_url": f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            "userinfo_url": "https://graph.microsoft.com/oidc/userinfo",
            "scope": "openid email profile",
        }
    return None


def build_sso_authorization_url(provider, redirect_uri, state=None, nonce=None):
    """Construct an OAuth2/OIDC authorization redirect URL using Authlib."""
    cfg = get_sso_provider_config(provider)
    if not cfg:
        return None, None, "Nhà cung cấp SSO không hợp lệ."
    if not cfg["configured"]:
        return None, None, f"Chưa cấu hình Client ID / Client Secret cho {cfg['label']} trong biến môi trường."

    state = state or secrets.token_urlsafe(24)
    nonce = nonce or secrets.token_urlsafe(24)

    from authlib.integrations.requests_client import OAuth2Session

    session = OAuth2Session(
        cfg["client_id"],
        cfg["client_secret"],
        scope=cfg["scope"],
        redirect_uri=redirect_uri,
    )
    extra = {"nonce": nonce}
    if provider == "google":
        domains = get_allowed_sso_domains()
        if domains:
            extra["hd"] = domains[0]
    auth_url, real_state = session.create_authorization_url(cfg["authorize_url"], state=state, **extra)
    return auth_url, {"state": real_state, "nonce": nonce}, None


def exchange_sso_code_for_userinfo(provider, code, redirect_uri):
    """Exchange authorization code with OIDC provider for verified user claims."""
    cfg = get_sso_provider_config(provider)
    if not cfg or not cfg["configured"]:
        return None, "SSO chưa được cấu hình trên máy chủ."

    from authlib.integrations.requests_client import OAuth2Session

    client = OAuth2Session(
        cfg["client_id"],
        cfg["client_secret"],
        redirect_uri=redirect_uri,
    )
    token = client.fetch_token(cfg["token_url"], code=code)
    resp = client.get(cfg["userinfo_url"])
    if resp.status_code != 200:
        return None, "Không thể lấy thông tin tài khoản từ nhà cung cấp SSO."
    profile = resp.json()
    if "email" not in profile and "preferred_username" in profile:
        profile["email"] = profile["preferred_username"]
    profile.setdefault("email_verified", True if token else False)
    return profile, None


def authenticate_sso_claims(provider, claims):
    """
    Validate school domain and map role strictly from academic directory (`users` table).
    Returns (user_row_dict_or_none, status_code, error_message).
    """
    email = (claims.get("email") or "").strip().lower()
    subject = str(claims.get("sub") or claims.get("oid") or "").strip()

    if not email:
        return None, 400, "Phản hồi SSO không cung cấp địa chỉ email hợp lệ."

    if not is_allowed_sso_email(email):
        allowed = ", ".join(get_allowed_sso_domains())
        return None, 403, f"Từ chối đăng nhập: tài khoản '{email}' không thuộc tên miền trường học được phép ({allowed})."

    user = query_db("SELECT * FROM users WHERE lower(email) = ?", (email,), one=True)
    if not user:
        return None, 403, "Tài khoản email trường hợp lệ nhưng chưa có trong danh sách phân quyền của Phòng Đào tạo."

    if not user["is_active"]:
        return None, 403, "Tài khoản của bạn đã bị khóa bởi Quản trị viên."

    if subject:
        execute_db(
            "UPDATE users SET sso_provider = ?, sso_subject = ? WHERE id = ?",
            (provider, subject, user["id"]),
        )
    return dict(user), 200, None


def format_saml_or_oidc_status():
    """Return summary of SSO capabilities for login screen."""
    return {
        "allowed_domains": get_allowed_sso_domains(),
        "google": get_sso_provider_config("google")["configured"],
        "microsoft": get_sso_provider_config("microsoft")["configured"],
        "query_hint": urlencode({"provider": "google"}),
    }
