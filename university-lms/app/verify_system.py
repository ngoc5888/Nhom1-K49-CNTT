import sys
import os

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import query_db, get_setting, set_setting
from test_helpers import create_isolated_test_app, csrf_login, csrf_post

app, _tmp_db = create_isolated_test_app()
client = app.test_client()


def db_query(query, args=(), one=False):
    with app.app_context():
        return query_db(query, args, one=one)


def db_setting(key, default=None):
    with app.app_context():
        return get_setting(key, default)


def db_set(key, val):
    with app.app_context():
        return set_setting(key, val)


print("==================================================")
print("RUNNING COMPREHENSIVE SYSTEM VERIFICATION")
print("==================================================")

print("\n[TEST 1] Database Entities Check:")
depts = db_query("SELECT COUNT(*) as c FROM departments", one=True)["c"]
majors = db_query("SELECT COUNT(*) as c FROM majors", one=True)["c"]
subjects = db_query("SELECT COUNT(*) as c FROM subjects", one=True)["c"]
classes = db_query("SELECT COUNT(*) as c FROM student_classes", one=True)["c"]
teachers = db_query("SELECT COUNT(*) as c FROM teachers", one=True)["c"]
students = db_query("SELECT COUNT(*) as c FROM students", one=True)["c"]
years = db_query("SELECT COUNT(*) as c FROM academic_years", one=True)["c"]
semesters = db_query("SELECT COUNT(*) as c FROM semesters", one=True)["c"]
admin_u = db_query("SELECT * FROM users WHERE email = 'admin@example.com'", one=True)
teacher_u = db_query("SELECT * FROM users WHERE email = 'teacher@example.com'", one=True)
student_u = db_query("SELECT * FROM users WHERE email = 'student@example.com'", one=True)

print(f"Khoa: {depts}/10 - {'PASS' if depts == 10 else 'FAIL'}")
print(f"Ngành: {majors}/10 - {'PASS' if majors == 10 else 'FAIL'}")
print(f"Môn học: {subjects}/20 - {'PASS' if subjects == 20 else 'FAIL'}")
print(f"Lớp sinh hoạt: {classes} (>= 40) - {'PASS' if classes >= 40 else 'FAIL'}")
print(f"Giảng viên: {teachers}/20 - {'PASS' if teachers == 20 else 'FAIL'}")
print(f"Sinh viên: {students} (>= 50) - {'PASS' if students >= 50 else 'FAIL'}")
print(f"Năm học: {years}/8 - {'PASS' if years == 8 else 'FAIL'}")
print(f"Học kỳ: {semesters}/16 - {'PASS' if semesters == 16 else 'FAIL'}")

assert depts == 10 and majors == 10 and subjects == 20 and classes >= 40 and teachers == 20 and students >= 50 and years == 8 and semesters == 16

print("\n[TEST 2] Default Accounts Check:")
print(f"admin@example.com: {'EXISTS' if admin_u else 'MISSING'}")
print(f"teacher@example.com: {'EXISTS' if teacher_u else 'MISSING'}")
print(f"student@example.com: {'EXISTS' if student_u else 'MISSING'}")
assert admin_u and teacher_u and student_u

db_set("maintenance_mode", "0")
db_set("system_lock", "0")

print("\n[TEST 3] Admin Dashboard & Reports:")
client.get("/logout")
res = csrf_login(client, "admin@example.com", "admin123")
assert res.status_code == 200
assert "Admin Dashboard" in res.data.decode("utf-8")
print("Admin Login & Dashboard: PASS")

res = client.get("/admin/reports")
assert res.status_code == 200
html = res.data.decode("utf-8")
assert "chart1" in html and "chart7" in html
assert "Báo Cáo & Thống Kê" in html
print("Admin Reports (7 Charts present): PASS")

res = client.get("/admin/reports?department_id=1&semester=Học+kỳ+1")
assert res.status_code == 200
print("Admin Reports Multi-filter: PASS")

res = client.get("/admin/reports?export=csv")
assert res.status_code == 200 and res.mimetype == "text/csv"
print("Admin Reports CSV Export: PASS")

print("\n[TEST 4] Admin Broadcast Notifications:")
assert client.get("/admin/notifications").status_code == 200
res = csrf_post(client, "/admin/notifications", data={
    "target_type": "all",
    "title": "Thông báo khai giảng năm học mới",
    "content": "Toàn trường chuẩn bị tham gia lễ khai giảng trực tuyến lúc 8h sáng thứ Hai.",
}, follow_redirects=True, csrf_page="/admin/notifications")
assert res.status_code == 200 and "Đã phát thông báo thành công" in res.data.decode("utf-8")
print("Admin Broadcast Notification Sent: PASS")

print("\n[TEST 5] Teacher Class Notifications:")
client.get("/logout")
res = csrf_login(client, "teacher@example.com", "teacher123")
assert res.status_code == 200
print("Teacher Login: PASS")

course = db_query("SELECT id, name FROM courses WHERE teacher_id = ?", (teacher_u["id"],), one=True)
assert course is not None
assert client.get("/teacher/notifications").status_code == 200
res = csrf_post(client, "/teacher/notifications", data={
    "course_id": course["id"],
    "title": "Nhắc nộp bài tập lớn tuần này",
    "content": "Các em nhớ nộp bài tập lớn trước 23h59 Chủ nhật.",
}, follow_redirects=True, csrf_page="/teacher/notifications")
assert res.status_code == 200 and "Đã gửi thông báo" in res.data.decode("utf-8")
print(f"Teacher Notification for course '{course['name']}': PASS")

print("\n[TEST 6] Student Notifications Inbox:")
client.get("/logout")
assert csrf_login(client, "student@example.com", "student123").status_code == 200
print("Student Login: PASS")
res = client.get("/notifications")
assert res.status_code == 200
s_html = res.data.decode("utf-8")
assert "Thông báo khai giảng" in s_html or "Nhắc nộp bài" in s_html
print("Student received notifications: PASS")

print("\n[TEST 7] Maintenance Mode:")
client.get("/logout")
csrf_login(client, "admin@example.com", "admin123")
res = csrf_post(client, "/admin/system/toggle-maintenance", follow_redirects=True, csrf_page="/admin/dashboard")
assert res.status_code == 200 and db_setting("maintenance_mode") == "1"
print("Maintenance Mode turned ON: PASS")

assert client.get("/admin/dashboard").status_code == 200
print("Admin NOT blocked during maintenance: PASS")

client.get("/logout")
res = csrf_login(client, "student@example.com", "student123")
assert "/maintenance" in res.request.path or "HỆ THỐNG ĐANG BẢO TRÌ" in res.data.decode("utf-8")
print("Student BLOCKED by Maintenance Mode: PASS")

res = csrf_login(client, "teacher@example.com", "teacher123")
assert "/maintenance" in res.request.path or "HỆ THỐNG ĐANG BẢO TRÌ" in res.data.decode("utf-8")
print("Teacher BLOCKED by Maintenance Mode: PASS")

assert csrf_login(client, "admin@example.com", "admin123").status_code == 200
res = csrf_post(client, "/admin/system/toggle-maintenance", follow_redirects=True, csrf_page="/admin/dashboard")
assert res.status_code == 200 and db_setting("maintenance_mode") == "0"
print("Maintenance Mode turned OFF: PASS")

print("\n[TEST 8] System Lock:")
res = csrf_post(client, "/admin/system/toggle-lock", follow_redirects=True, csrf_page="/admin/dashboard")
assert res.status_code == 200 and db_setting("system_lock") == "1"
print("System Lock turned ON: PASS")

assert client.get("/admin/dashboard").status_code == 200
print("Admin NOT blocked during system lock: PASS")

client.get("/logout")
res = csrf_login(client, "student@example.com", "student123")
assert "/system-locked" in res.request.path or "HỆ THỐNG HIỆN ĐANG BỊ KHÓA" in res.data.decode("utf-8")
print("Student BLOCKED by System Lock: PASS")

res = csrf_login(client, "teacher@example.com", "teacher123")
assert "/system-locked" in res.request.path or "HỆ THỐNG HIỆN ĐANG BỊ KHÓA" in res.data.decode("utf-8")
print("Teacher BLOCKED by System Lock: PASS")

assert csrf_login(client, "admin@example.com", "admin123").status_code == 200
res = csrf_post(client, "/admin/system/toggle-lock", follow_redirects=True, csrf_page="/admin/dashboard")
assert res.status_code == 200 and db_setting("system_lock") == "0"
print("System Lock turned OFF: PASS")

client.get("/logout")
print("\n==================================================")
print("ALL SYSTEM VERIFICATION TESTS PASSED 100%!")
print("==================================================")
