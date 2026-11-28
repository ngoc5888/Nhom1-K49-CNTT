import base64
from datetime import datetime, timedelta, timezone
import os
import secrets
from flask import current_app, has_app_context
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from database import execute_db, query_db

LTI_KEY_ID = "university-lms-lti-key-1"


def _int_to_base64url(val):
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def get_or_create_rsa_keypair():
    """
    Return (private_pem, public_pem, jwk_dict) for RS256 LTI 1.3 & Open Badges 3.0 signing.
    Stores keypair inside `instance/lti_rsa_key.pem` outside TESTING or in-memory during tests.
    """
    if has_app_context() and "lti_rsa_keypair" in current_app.extensions:
        return current_app.extensions["lti_rsa_keypair"]

    priv_obj = None
    pem_path = None
    if has_app_context() and not current_app.config.get("TESTING"):
        os.makedirs(current_app.instance_path, exist_ok=True)
        pem_path = os.path.join(current_app.instance_path, "lti_rsa_key.pem")
        if os.path.isfile(pem_path):
            with open(pem_path, "rb") as f:
                priv_obj = serialization.load_pem_private_key(f.read(), password=None)

    if priv_obj is None:
        priv_obj = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if pem_path:
            priv_bytes = priv_obj.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            with open(pem_path, "wb") as f:
                f.write(priv_bytes)

    private_pem = priv_obj.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_obj = priv_obj.public_key()
    public_pem = pub_obj.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")

    nums = pub_obj.public_numbers()
    jwk = {
        "kty": "RSA",
        "alg": "RS256",
        "use": "sig",
        "kid": LTI_KEY_ID,
        "n": _int_to_base64url(nums.n),
        "e": _int_to_base64url(nums.e),
    }

    pair = (private_pem, public_pem, jwk)
    if has_app_context():
        current_app.extensions["lti_rsa_keypair"] = pair
    return pair


def get_jwks_document():
    """Return standard OIDC/LTI 1.3 JWKS JSON payload."""
    _, _, jwk = get_or_create_rsa_keypair()
    return {"keys": [jwk]}


def ensure_sample_lti_tool(course_id, created_by, base_url="http://localhost:5000"):
    """Register a sample built-in LTI 1.3 External Lab Tool for a course if none exists."""
    existing = query_db("SELECT * FROM lti_tools WHERE course_id = ? ORDER BY id ASC", (course_id,))
    if existing:
        return [dict(r) for r in existing]

    execute_db(
        """
        INSERT INTO lti_tools (course_id, name, client_id, deployment_id, oidc_auth_url, target_link_uri, jwks_url, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            course_id,
            "Phòng Thí Nghiệm Tương Tác LTI 1.3 (Sample Tool)",
            f"lms-lti-client-c{course_id}",
            f"deploy-course-{course_id}",
            f"{base_url}/lti/sample-tool/launch",
            f"{base_url}/lti/sample-tool/launch",
            f"{base_url}/.well-known/jwks.json",
            created_by,
        ),
    )
    return [dict(r) for r in query_db("SELECT * FROM lti_tools WHERE course_id = ? ORDER BY id ASC", (course_id,))]


def register_lti_tool(course_id, name, client_id, deployment_id, oidc_auth_url, target_link_uri, jwks_url, created_by):
    """Register an external LTI 1.3 tool provider for a course."""
    tid = execute_db(
        """
        INSERT INTO lti_tools (course_id, name, client_id, deployment_id, oidc_auth_url, target_link_uri, jwks_url, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (course_id, name.strip(), client_id.strip(), deployment_id.strip(), oidc_auth_url.strip(), target_link_uri.strip(), jwks_url.strip(), created_by),
    )
    return {"success": True, "tool_id": tid, "message": f"Đã đăng ký công cụ LTI 1.3 '{name}' thành công!"}


def create_lti_launch_token(user, course, tool, base_url="http://localhost:5000"):
    """Issue a signed RS256 LTI 1.3 ResourceLinkRequest JWT `id_token` with one-time nonce."""
    private_pem, _, _ = get_or_create_rsa_keypair()
    now = datetime.now(timezone.utc)
    nonce = secrets.token_urlsafe(24)
    execute_db("INSERT INTO lti_nonces (nonce) VALUES (?)", (nonce,))

    lti_roles = [
        "http://purl.imsglobal.org/vocab/lis/v2/membership#Instructor"
        if user["role"] in ("teacher", "admin")
        else "http://purl.imsglobal.org/vocab/lis/v2/membership#Learner"
    ]
    payload = {
        "iss": base_url.rstrip("/"),
        "sub": str(user["id"]),
        "aud": tool["client_id"],
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=5)).timestamp()),
        "nonce": nonce,
        "name": user["full_name"],
        "email": user["email"],
        "https://purl.imsglobal.org/spec/lti/claim/message_type": "LtiResourceLinkRequest",
        "https://purl.imsglobal.org/spec/lti/claim/version": "1.3.0",
        "https://purl.imsglobal.org/spec/lti/claim/deployment_id": tool["deployment_id"],
        "https://purl.imsglobal.org/spec/lti/claim/target_link_uri": tool["target_link_uri"],
        "https://purl.imsglobal.org/spec/lti/claim/roles": lti_roles,
        "https://purl.imsglobal.org/spec/lti/claim/context": {
            "id": str(course["id"]),
            "label": course["code"],
            "title": course["name"],
        },
        "https://purl.imsglobal.org/spec/lti/claim/resource_link": {
            "id": f"tool-{tool['id']}-course-{course['id']}",
            "title": tool["name"],
        },
    }
    return jwt.encode(payload, private_pem, algorithm="RS256", headers={"kid": LTI_KEY_ID})


def verify_lti_launch_token(id_token, expected_aud=None):
    """Verify RS256 LTI 1.3 `id_token`, version, audience, and consume one-time nonce."""
    _, public_pem, _ = get_or_create_rsa_keypair()
    options = {"verify_aud": bool(expected_aud)}
    claims = jwt.decode(
        id_token,
        public_pem,
        algorithms=["RS256"],
        audience=expected_aud,
        options=options,
    )
    if claims.get("https://purl.imsglobal.org/spec/lti/claim/version") != "1.3.0":
        raise ValueError("Phiên bản LTI không hợp lệ (yêu cầu 1.3.0).")

    nonce = claims.get("nonce")
    row = query_db("SELECT nonce FROM lti_nonces WHERE nonce = ?", (nonce,), one=True)
    if not row:
        raise ValueError("Nonce LTI không hợp lệ hoặc đã được sử dụng (chống replay).")
    execute_db("DELETE FROM lti_nonces WHERE nonce = ?", (nonce,))
    return claims
