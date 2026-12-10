import pytest

from tests.conftest import get_csrf_token, login_with_csrf


@pytest.mark.parametrize(
    "path",
    [
        "/admin/dashboard",
        "/admin/users",
        "/admin/education",
        "/admin/reports",
        "/admin/analytics",
        "/teacher/dashboard",
        "/teacher/classes",
        "/teacher/assignments",
        "/teacher/exams",
        "/teacher/grades",
        "/student/dashboard",
        "/student/classes",
        "/student/exams",
        "/student/academic-results",
        "/calendar",
        "/profile",
        "/notifications",
    ],
)
def test_anonymous_users_redirected_to_login(client, path):
    res = client.get(path, follow_redirects=False)
    assert res.status_code == 302
    assert "/login" in res.headers.get("Location", "")


@pytest.mark.parametrize(
    "path",
    [
        "/admin/dashboard",
        "/admin/users",
        "/admin/education",
        "/admin/reports",
        "/admin/analytics",
        "/teacher/dashboard",
        "/teacher/classes",
        "/teacher/grades",
    ],
)
def test_student_blocked_from_admin_and_teacher_routes(client, path):
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302
    res = client.get(path, follow_redirects=False)
    assert res.status_code in (302, 403)
    if res.status_code == 302:
        assert "/admin/" not in res.headers.get("Location", "")
        assert "/teacher/" not in res.headers.get("Location", "")


@pytest.mark.parametrize(
    "path",
    [
        "/admin/dashboard",
        "/admin/users",
        "/admin/education",
        "/admin/reports",
        "/student/dashboard",
        "/student/classes",
    ],
)
def test_teacher_blocked_from_admin_and_student_routes(client, path):
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    res = client.get(path, follow_redirects=False)
    assert res.status_code in (302, 403)
    if res.status_code == 302:
        assert "/admin/" not in res.headers.get("Location", "")
        assert "/student/" not in res.headers.get("Location", "")


def test_maintenance_mode_blocks_non_admin_but_allows_admin(app, client):
    # Admin turns ON maintenance mode
    assert login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False).status_code == 302
    csrf_a = get_csrf_token(client, "/admin/dashboard")
    res_toggle = client.post("/admin/system/toggle-maintenance", data={"csrf_token": csrf_a}, follow_redirects=False)
    assert res_toggle.status_code == 302

    # Admin still accesses dashboard normally
    assert client.get("/admin/dashboard").status_code == 200

    # Student is redirected to /maintenance
    client.get("/logout")
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302
    stu_res = client.get("/student/dashboard", follow_redirects=False)
    assert stu_res.status_code == 302
    assert "/maintenance" in stu_res.headers.get("Location", "")
    assert client.get("/maintenance").status_code == 200

    # Admin turns OFF maintenance mode
    client.get("/logout")
    assert login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False).status_code == 302
    csrf_a2 = get_csrf_token(client, "/admin/dashboard")
    assert client.post("/admin/system/toggle-maintenance", data={"csrf_token": csrf_a2}, follow_redirects=False).status_code == 302


def test_system_lock_blocks_non_admin_but_allows_admin(app, client):
    assert login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False).status_code == 302
    csrf_a = get_csrf_token(client, "/admin/dashboard")
    assert client.post("/admin/system/toggle-lock", data={"csrf_token": csrf_a}, follow_redirects=False).status_code == 302

    # Admin still accesses dashboard
    assert client.get("/admin/dashboard").status_code == 200

    # Teacher is redirected to /system-locked
    client.get("/logout")
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    t_res = client.get("/teacher/dashboard", follow_redirects=False)
    assert t_res.status_code == 302
    assert "/system-locked" in t_res.headers.get("Location", "")
    assert client.get("/system-locked").status_code == 200
