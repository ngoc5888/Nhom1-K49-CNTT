import sys
import os

app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, app_dir)
sys.path.insert(0, os.path.join(app_dir, "app"))

from test_helpers import create_isolated_test_app, csrf_login

app, _tmp_db = create_isolated_test_app()
client = app.test_client()

print("=" * 60)
print("TESTING K49 CNTT STUDENT LOGIN FLOW VIA FLASK TEST CLIENT")
print("=" * 60)

test_cases = [
    ("Login via Email", "dovietanh@hpu2.edu.vn", "123456"),
    ("Login via Student Code", "K49CNTT01", "123456"),
    ("Login via Student Code STT 27", "K49CNTT27", "123456"),
    ("Login via Email STT 27", "phamquyet@hpu2.edu.vn", "123456"),
    ("Login via Student Code STT 34", "K49CNTT34", "123456"),
    ("Login via Email STT 34", "lexuanmanh@hpu2.edu.vn", "123456"),
    ("Login via Email STT 32 (Visouda Vy)", "visoudavy@hpu2.edu.vn", "123456"),
]

all_passed = True
for name, identity, pwd in test_cases:
    resp = csrf_login(client, identity, pwd, follow_redirects=True)
    if resp.status_code == 200 and (b"dashboard" in resp.data.lower() or b"student" in resp.data.lower()):
        print(f"[PASS] {name} ({identity}) -> Login successful, redirected to Student Portal!")
    else:
        print(f"[FAIL] {name} ({identity}) -> Status: {resp.status_code}")
        all_passed = False
    client.get("/logout", follow_redirects=True)

with client:
    csrf_login(client, "dovietanh@hpu2.edu.vn", "123456", follow_redirects=True)
    content = client.get("/student/dashboard").data.decode("utf-8", errors="ignore")
    has_name = "Đỗ Việt Anh" in content
    has_class = "K49 CNTT" in content
    classes_html = client.get("/student/classes").data.decode("utf-8", errors="ignore")
    has_web = "Lập trình Web" in classes_html
    has_db = "Cơ sở dữ liệu" in classes_html

assert all_passed and has_name and has_class and has_web and has_db
print("ALL STUDENT LOGIN AND PORTAL TESTS: SUCCESS")
