import os
import re
import sys
import pytest

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))
ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for p in (ROOT_DIR, APP_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from app import create_app
from seed import seed_database


@pytest.fixture()
def app(tmp_path):
    """Create a fresh Flask app backed by an isolated temporary SQLite DB and temp upload folder."""
    db_path = str(tmp_path / "test_lms.db")
    upload_dir = str(tmp_path / "uploads")
    seed_database(db_path=db_path)

    flask_app = create_app({
        "TESTING": True,
        "DATABASE": db_path,
        "UPLOAD_FOLDER": upload_dir,
        "SECRET_KEY": "test-only-random-secret-key-at-least-32-chars-long-99",
        "WTF_CSRF_ENABLED": True,
        "RATELIMIT_ENABLED": True,
        "LOGIN_RATE_LIMIT": "100 per minute",
    })
    yield flask_app


@pytest.fixture()
def client(app):
    return app.test_client()


def get_csrf_token(client, page="/login"):
    res = client.get(page)
    html = res.get_data(as_text=True)
    m = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
    if m:
        return m.group(1)
    m2 = re.search(r'name=["\']csrf_token["\']\s+value=["\']([^"\']+)["\']', html)
    return m2.group(1) if m2 else ""


def login_with_csrf(client, email, password, follow_redirects=True):
    token = get_csrf_token(client, "/login")
    return client.post(
        "/login",
        data={"email": email, "password": password, "csrf_token": token},
        follow_redirects=follow_redirects,
    )
