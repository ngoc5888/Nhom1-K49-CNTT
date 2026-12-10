from database import query_db
from tests.conftest import get_csrf_token, login_with_csrf


def _login_admin(client):
    res = login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False)
    assert res.status_code == 302


def test_admin_user_crud_validation_and_self_protection(app, client):
    _login_admin(client)
    assert client.get("/admin/dashboard").status_code == 200
    assert client.get("/admin/users?role=student&status=1&search=student").status_code == 200

    csrf_t = get_csrf_token(client, "/admin/users")

    # 1. Duplicate email rejected (no new user inserted)
    res_dup = client.post(
        "/admin/user/create",
        data={
            "full_name": "Duplicate User",
            "email": "student@example.com",
            "role": "student",
            "password": "password123",
            "confirm_password": "password123",
            "is_active": "1",
            "csrf_token": csrf_t,
        },
        follow_redirects=True,
    )
    assert res_dup.status_code == 200
    assert "đã tồn tại" in res_dup.get_data(as_text=True).lower()

    # 2. Password mismatch rejected
    res_mismatch = client.post(
        "/admin/user/create",
        data={
            "full_name": "Mismatch User",
            "email": "mismatch.qa@example.com",
            "role": "student",
            "password": "password123",
            "confirm_password": "otherpassword",
            "is_active": "1",
            "csrf_token": csrf_t,
        },
        follow_redirects=True,
    )
    assert res_mismatch.status_code == 200
    with app.app_context():
        assert query_db("SELECT id FROM users WHERE email = 'mismatch.qa@example.com'", one=True) is None

    # 3. Create valid student
    res_create = client.post(
        "/admin/user/create",
        data={
            "full_name": "QA Test Student",
            "email": "qa.student@example.com",
            "phone": "0912345678",
            "role": "student",
            "password": "QaPassword123",
            "confirm_password": "QaPassword123",
            "is_active": "1",
            "csrf_token": csrf_t,
        },
        follow_redirects=False,
    )
    assert res_create.status_code == 302
    with app.app_context():
        created = query_db("SELECT * FROM users WHERE email = 'qa.student@example.com'", one=True)
        assert created is not None
        assert created["full_name"] == "QA Test Student"
        stu_id = created["id"]
        admin_u = query_db("SELECT id FROM users WHERE email = 'admin@example.com'", one=True)
        admin_id = admin_u["id"]

    # 4. User JSON endpoint (200 for existing, 404 for unknown)
    res_json = client.get(f"/admin/user/{stu_id}/json")
    assert res_json.status_code == 200
    assert res_json.get_json()["email"] == "qa.student@example.com"
    assert client.get("/admin/user/999999/json").status_code == 404

    # 5. Edit user & change password
    res_edit = client.post(
        f"/admin/user/{stu_id}/edit",
        data={
            "full_name": "QA Updated Student",
            "email": "qa.student@example.com",
            "phone": "0999888777",
            "role": "student",
            "is_active": "1",
            "new_password": "UpdatedPass456",
            "confirm_password": "UpdatedPass456",
            "csrf_token": csrf_t,
        },
        follow_redirects=False,
    )
    assert res_edit.status_code == 302
    with app.app_context():
        updated = query_db("SELECT full_name, phone FROM users WHERE id = ?", (stu_id,), one=True)
        assert updated["full_name"] == "QA Updated Student"
        assert updated["phone"] == "0999888777"

    # 6. Toggle status (lock -> unlock)
    assert client.post(f"/admin/user/{stu_id}/toggle-status", data={"csrf_token": csrf_t}, follow_redirects=False).status_code == 302
    with app.app_context():
        assert query_db("SELECT is_active FROM users WHERE id = ?", (stu_id,), one=True)["is_active"] == 0
    assert client.post(f"/admin/user/{stu_id}/toggle-status", data={"csrf_token": csrf_t}, follow_redirects=False).status_code == 302
    with app.app_context():
        assert query_db("SELECT is_active FROM users WHERE id = ?", (stu_id,), one=True)["is_active"] == 1

    # 7. Admin cannot lock or delete self
    client.post(f"/admin/user/{admin_id}/toggle-status", data={"csrf_token": csrf_t})
    client.post(f"/admin/user/{admin_id}/delete", data={"csrf_token": csrf_t})
    with app.app_context():
        still_admin = query_db("SELECT is_active FROM users WHERE id = ?", (admin_id,), one=True)
        assert still_admin is not None and still_admin["is_active"] == 1

    # 8. Delete student removes record cleanly
    assert client.post(f"/admin/user/{stu_id}/delete", data={"csrf_token": csrf_t}, follow_redirects=False).status_code == 302
    with app.app_context():
        assert query_db("SELECT id FROM users WHERE id = ?", (stu_id,), one=True) is None

    # 9. Deleting a teacher who owns active courses soft-locks instead of deleting
    with app.app_context():
        t_row = query_db("SELECT id FROM users WHERE email = 'teacher@example.com'", one=True)
        t_id = t_row["id"]
    assert client.post(f"/admin/user/{t_id}/delete", data={"csrf_token": csrf_t}, follow_redirects=False).status_code == 302
    with app.app_context():
        t_after = query_db("SELECT is_active FROM users WHERE id = ?", (t_id,), one=True)
        assert t_after is not None and t_after["is_active"] == 0


def test_admin_education_broadcasts_and_reporting_pages(app, client):
    _login_admin(client)
    assert client.get("/admin/education").status_code == 200
    csrf_e = get_csrf_token(client, "/admin/education")

    # Create department -> major -> subject
    assert client.post(
        "/admin/department/create",
        data={"code": "QA-DEPT", "name": "Khoa Kiem Thu", "description": "QA Department", "csrf_token": csrf_e},
        follow_redirects=False,
    ).status_code == 302
    with app.app_context():
        dept = query_db("SELECT id FROM departments WHERE code = 'QA-DEPT'", one=True)
        assert dept is not None
        dept_id = dept["id"]

    assert client.post(
        "/admin/major/create",
        data={"department_id": str(dept_id), "code": "QA-MAJ", "name": "Nganh QA", "csrf_token": csrf_e},
        follow_redirects=False,
    ).status_code == 302
    with app.app_context():
        assert query_db("SELECT id FROM majors WHERE code = 'QA-MAJ'", one=True) is not None

    assert client.post(
        "/admin/subject/create",
        data={"department_id": str(dept_id), "code": "QA101", "name": "Kiem thu phan mem", "credits": "3", "description": "Testing", "csrf_token": csrf_e},
        follow_redirects=False,
    ).status_code == 302
    with app.app_context():
        assert query_db("SELECT id FROM subjects WHERE code = 'QA101'", one=True) is not None

    # Broadcast notification & delete it
    assert client.get("/admin/notifications").status_code == 200
    csrf_n = get_csrf_token(client, "/admin/notifications")
    assert client.post(
        "/admin/notifications",
        data={"title": "Thong bao QA", "content": "Noi dung kiem thu he thong", "target_type": "student", "csrf_token": csrf_n},
        follow_redirects=False,
    ).status_code == 302
    with app.app_context():
        ann = query_db("SELECT id FROM announcements WHERE title = 'Thong bao QA'", one=True)
        assert ann is not None
        ann_id = ann["id"]
    assert client.post(f"/admin/notification/{ann_id}/delete", data={"csrf_token": csrf_n}, follow_redirects=False).status_code == 302
    with app.app_context():
        assert query_db("SELECT id FROM announcements WHERE id = ?", (ann_id,), one=True) is None

    # Reporting, analytics, AI usage, competencies & badges views render 200
    for path in (
        "/admin/reports",
        "/admin/analytics",
        "/admin/analytics/export",
        "/admin/ai-usage",
        "/admin/competencies",
        "/admin/badges",
    ):
        res = client.get(path)
        assert res.status_code == 200, f"Expected 200 for {path}, got {res.status_code}"
