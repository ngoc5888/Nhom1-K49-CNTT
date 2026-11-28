import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import query_db
from backup_recovery import backup_database, restore_database, verify_db_integrity
from test_helpers import create_isolated_test_app, csrf_login, csrf_post

app, _tmp_db = create_isolated_test_app()
client = app.test_client()

print("==================================================")
print("RUNNING COMPREHENSIVE PHASE 1 VERIFICATION SUITE")
print("==================================================")

print("\n[TEST 1] Database Tables & Migration Check:")
with app.app_context():
    tables = [r["name"] for r in query_db("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'")]
    print(f"Total Tables in DB: {len(tables)}")
    assert "audit_logs" in tables
    assert "learning_activities" in tables
    assert "login_history" in tables

    u_cnt = query_db("SELECT COUNT(*) as c FROM users", one=True)["c"]
    c_cnt = query_db("SELECT COUNT(*) as c FROM courses", one=True)["c"]
    e_cnt = query_db("SELECT COUNT(*) as c FROM enrollments", one=True)["c"]
    g_cnt = query_db("SELECT COUNT(*) as c FROM grades", one=True)["c"]
    assert u_cnt >= 73 and c_cnt == 42 and e_cnt >= 405 and g_cnt == 248
    print(f"  -> Old data preserved (Users: {u_cnt}, Courses: {c_cnt}, Enrollments: {e_cnt}, Grades: {g_cnt}): PASS")

print("\n[TEST 2] Authentication & Login History Tracking:")
client.get("/logout")
res = csrf_login(client, "student@example.com", "wrongpassword")
assert res.status_code == 401
with app.app_context():
    failed_log = query_db("SELECT * FROM login_history WHERE status = 'FAILED' ORDER BY id DESC LIMIT 1", one=True)
    assert failed_log is not None

res = csrf_login(client, "student@example.com", "student123")
assert res.status_code == 200
with app.app_context():
    succ_log = query_db("SELECT * FROM login_history WHERE email = 'student@example.com' AND status = 'SUCCESS' ORDER BY id DESC LIMIT 1", one=True)
    assert succ_log is not None
    print("  -> Login history tracking verified: PASS")

print("\n[TEST 3] Learning Activity Tracking:")
assert client.get("/student/class/1").status_code == 200
with app.app_context():
    student_u = query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)
    act = query_db("SELECT * FROM learning_activities WHERE user_id = ? AND event_type = 'VIEW_COURSE' ORDER BY id DESC LIMIT 1", (student_u["id"],), one=True)
    assert act is not None
    print("  -> Student course view activity recorded: PASS")

print("\n[TEST 4] Standardized API (/api/v1) & Security:")
assert client.get("/api/v1/system/health").get_json()["data"]["status"] == "UP"
assert client.get("/api/v1/auth/me").get_json()["data"]["role"] == "student"
assert client.get("/api/v1/courses?page=1&per_page=5").get_json()["meta"]["per_page"] == 5
assert client.get("/api/v1/admin/audit-logs").status_code == 403
print("  -> API & RBAC checks verified: PASS")

print("\n[TEST 5] Admin API & System Config Audit Logging:")
client.get("/logout")
assert csrf_login(client, "admin@example.com", "admin123").status_code == 200
assert len(client.get("/api/v1/admin/audit-logs?per_page=10").get_json()["data"]) > 0
assert "ai_model" in client.get("/api/v1/admin/system-config").get_json()["data"]

res = csrf_post(client, "/api/v1/admin/system-config", json_data={"ai_model": "gemini-1.5-flash", "feature_analytics_enabled": "1"}, csrf_page="/admin/dashboard")
assert res.status_code == 200
with app.app_context():
    assert query_db("SELECT * FROM audit_logs WHERE action = 'CHANGE_SYSTEM_SETTING' ORDER BY id DESC LIMIT 1", one=True) is not None
    print("  -> Admin API & Audit Logging: PASS")

print("\n[TEST 6] Backup & Recovery Verification:")
backup_file = backup_database(dest_dir=os.path.dirname(_tmp_db))
assert os.path.exists(backup_file)
ok, _ = verify_db_integrity(backup_file)
assert ok is True
sandbox_path = os.path.join(os.path.dirname(backup_file), "sandbox_restore_test.db")
restore_database(backup_file, sandbox_path)
assert verify_db_integrity(sandbox_path)[0] is True
if os.path.exists(sandbox_path):
    os.remove(sandbox_path)
print("  -> Backup & Restore sandbox integrity verified: PASS")

print("\n[TEST 7] Regression Test on Core Application Routes:")
client.get("/logout")
for route in ["/login", "/maintenance", "/system-locked", "/forgot-password"]:
    assert client.get(route).status_code == 200

csrf_login(client, "admin@example.com", "admin123")
for route in ["/admin/dashboard", "/admin/users", "/admin/education", "/admin/reports", "/admin/notifications"]:
    assert client.get(route).status_code == 200

client.get("/logout")
csrf_login(client, "teacher@example.com", "teacher123")
for route in ["/teacher/dashboard", "/teacher/classes", "/teacher/materials", "/teacher/assignments", "/teacher/exams", "/teacher/grades"]:
    assert client.get(route).status_code == 200

client.get("/logout")
csrf_login(client, "student@example.com", "student123")
for route in ["/student/dashboard", "/student/classes", "/student/materials", "/student/assignments", "/student/exams", "/student/academic-results"]:
    assert client.get(route).status_code == 200

print("\nALL PHASE 1 TESTS PASSED 100% WITH ZERO ERRORS!")
