import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import query_db
from services.predictive_service import scan_and_sync_course_risks, get_at_risk_students
from test_helpers import create_isolated_test_app, csrf_login, csrf_post

app, _tmp_db = create_isolated_test_app()
client = app.test_client()

print("==================================================")
print("RUNNING COMPREHENSIVE PHASE 2 VERIFICATION SUITE")
print("==================================================")

with app.app_context():
    tables = [r["name"] for r in query_db("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'")]
    assert "student_interventions" in tables
    u_cnt = query_db("SELECT COUNT(*) as c FROM users", one=True)["c"]
    c_cnt = query_db("SELECT COUNT(*) as c FROM courses", one=True)["c"]
    e_cnt = query_db("SELECT COUNT(*) as c FROM enrollments", one=True)["c"]
    g_cnt = query_db("SELECT COUNT(*) as c FROM grades", one=True)["c"]
    assert u_cnt >= 73 and c_cnt == 42 and e_cnt >= 405 and g_cnt == 248

    course = query_db("SELECT id FROM courses LIMIT 1", one=True)
    scan_and_sync_course_risks(course["id"])
    at_risk = get_at_risk_students(course_id=course["id"])
    assert isinstance(at_risk, list)

client.get("/logout")
assert csrf_login(client, "admin@example.com", "admin123").status_code == 200
assert "Learning Analytics & Dự báo Học tập" in client.get("/admin/analytics").data.decode("utf-8")
csv_res = client.get("/admin/analytics/export")
assert csv_res.status_code == 200 and "BÁO CÁO PHÂN TÍCH HỌC TẬP THÔNG MINH" in csv_res.data.decode("utf-8")

client.get("/logout")
assert csrf_login(client, "teacher@example.com", "teacher123").status_code == 200
assert "Phân Tích Kết Quả & Can Thiệp Học Vụ" in client.get("/teacher/analytics").data.decode("utf-8")

with app.app_context():
    teacher_u = query_db("SELECT id FROM users WHERE email = 'teacher@example.com'", one=True)
    t_course = query_db("SELECT id FROM courses WHERE teacher_id = ?", (teacher_u["id"],), one=True)
    intervention = query_db("SELECT id FROM student_interventions WHERE course_id = ?", (t_course["id"],), one=True)
    if intervention:
        res = csrf_post(
            client,
            f"/teacher/analytics/interventions/{intervention['id']}/update",
            data={"status": "in_progress", "notes": "Đã gửi email nhắc nhở ôn tập", "course_id": t_course["id"]},
            follow_redirects=True,
            csrf_page="/teacher/analytics",
        )
        assert res.status_code == 200

client.get("/logout")
assert csrf_login(client, "student@example.com", "student123").status_code == 200
assert "/student/dashboard" in client.get("/admin/analytics", follow_redirects=True).request.path
assert "/student/dashboard" in client.get("/teacher/analytics", follow_redirects=True).request.path

print("ALL PHASE 2 TESTS PASSED 100% WITH ZERO ERRORS!")
