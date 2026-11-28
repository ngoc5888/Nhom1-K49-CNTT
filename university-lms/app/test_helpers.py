import os
import re
import shutil
import tempfile
from __init__ import create_app
from database import DB_PATH


def create_isolated_test_app():
    """Clone real lms.db into a temporary sandbox folder so verification scripts never mutate lms.db."""
    tmp_dir = tempfile.mkdtemp(prefix="lms_verify_")
    tmp_db = os.path.join(tmp_dir, "lms_test.db")
    if os.path.exists(DB_PATH):
        shutil.copy2(DB_PATH, tmp_db)
    upload_dir = os.path.join(tmp_dir, "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    app = create_app({
        "TESTING": True,
        "DATABASE": tmp_db,
        "UPLOAD_FOLDER": upload_dir,
        "LOGIN_RATE_LIMIT": "200 per minute",
    })
    return app, tmp_db


def extract_csrf_token(client, path="/login"):
    """Fetch an HTML page and extract CSRF token from meta tag or hidden input."""
    res = client.get(path)
    html = res.get_data(as_text=True)
    m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m2 = re.search(r'name=["\']csrf_token["\']\s+value=["\']([^"\']+)["\']', html)
    return m2.group(1) if m2 else ""


def csrf_post(client, url, data=None, json_data=None, follow_redirects=False, csrf_page="/login"):
    """Send a POST request including a valid CSRF token retrieved from the client session."""
    token = extract_csrf_token(client, csrf_page)
    if json_data is not None:
        return client.post(
            url,
            json=json_data,
            headers={"X-CSRFToken": token},
            follow_redirects=follow_redirects,
        )
    payload = dict(data or {})
    payload.setdefault("csrf_token", token)
    return client.post(url, data=payload, follow_redirects=follow_redirects)


def csrf_login(client, email, password, follow_redirects=True):
    return csrf_post(
        client,
        "/login",
        data={"email": email, "password": password},
        follow_redirects=follow_redirects,
        csrf_page="/login",
    )
