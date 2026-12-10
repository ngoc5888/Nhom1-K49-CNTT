from database import execute_db, query_db
from tests.conftest import get_csrf_token, login_with_csrf


def test_api_v1_auth_and_courses_rbac(app, client):
    # Unauthenticated calls return 401
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/courses").status_code == 401
    assert client.get("/api/v1/activities/recent").status_code == 401
    assert client.get("/api/v1/admin/audit-logs").status_code == 401

    # Student authenticated
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302
    me_res = client.get("/api/v1/auth/me")
    assert me_res.status_code == 200
    me_payload = me_res.get_json()
    assert me_payload["success"] is True
    assert me_payload["data"]["email"] == "student@example.com"
    assert me_payload["data"]["role"] == "student"

    # Student courses pagination & search
    courses_res = client.get("/api/v1/courses?page=1&per_page=5")
    assert courses_res.status_code == 200
    c_payload = courses_res.get_json()
    assert c_payload["success"] is True
    assert c_payload["meta"]["per_page"] == 5
    assert len(c_payload["data"]) >= 1

    # Enrolled course materials allowed (200), non-enrolled course forbidden (403)
    enrolled_cid = c_payload["data"][0]["id"]
    assert client.get(f"/api/v1/courses/{enrolled_cid}/materials").status_code == 200

    with app.app_context():
        stu = query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)
        other_course = query_db(
            "SELECT id FROM courses WHERE id NOT IN (SELECT course_id FROM enrollments WHERE student_id = ?) LIMIT 1",
            (stu["id"],),
            one=True,
        )
    if other_course:
        assert client.get(f"/api/v1/courses/{other_course['id']}/materials").status_code == 403

    # Recent activities works; admin-only APIs forbidden (403)
    assert client.get("/api/v1/activities/recent?limit=10").status_code == 200
    assert client.get("/api/v1/admin/audit-logs").status_code == 403
    assert client.get("/api/v1/admin/system-config").status_code == 403

    # Locked account is rejected on API endpoints (session invalidated -> 401/403)
    with app.app_context():
        execute_db("UPDATE users SET is_active = 0 WHERE email = 'student@example.com'")
    assert client.get("/api/v1/auth/me").status_code in (401, 403)


def test_api_v1_teacher_and_admin_endpoints(app, client):
    # Teacher sees own courses and gets 403 on another teacher's course materials
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    t_courses = client.get("/api/v1/courses?page=1&per_page=10").get_json()
    assert t_courses["success"] is True and len(t_courses["data"]) >= 1
    own_cid = t_courses["data"][0]["id"]
    assert client.get(f"/api/v1/courses/{own_cid}/materials").status_code == 200

    with app.app_context():
        other_course = query_db(
            "SELECT id FROM courses WHERE teacher_id != (SELECT id FROM users WHERE email = 'teacher@example.com') LIMIT 1",
            one=True,
        )
    if other_course:
        assert client.get(f"/api/v1/courses/{other_course['id']}/materials").status_code == 403
    assert client.get("/api/v1/admin/audit-logs").status_code == 403

    # Admin accesses all courses, audit logs, and system config (GET & POST)
    client.get("/logout")
    assert login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False).status_code == 302
    assert client.get("/api/v1/courses?search=a").status_code == 200

    logs_res = client.get("/api/v1/admin/audit-logs?page=1&per_page=10")
    assert logs_res.status_code == 200
    assert logs_res.get_json()["success"] is True

    cfg_get = client.get("/api/v1/admin/system-config")
    assert cfg_get.status_code == 200
    assert cfg_get.get_json()["success"] is True

    csrf_a = get_csrf_token(client, "/admin/dashboard")
    cfg_empty = client.post("/api/v1/admin/system-config", json={}, headers={"X-CSRFToken": csrf_a})
    assert cfg_empty.status_code == 400

    cfg_post = client.post(
        "/api/v1/admin/system-config",
        json={"qa_test_flag": "enabled"},
        headers={"X-CSRFToken": csrf_a},
    )
    assert cfg_post.status_code == 200
    assert "qa_test_flag" in cfg_post.get_json()["data"]["updated"]
