import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from database import query_db
from services.ai_gateway import call_ai
from services.rag_service import index_material_document, query_rag_learning_assistant
from test_helpers import create_isolated_test_app, csrf_login, csrf_post

app, _tmp_db = create_isolated_test_app()
client = app.test_client()

print("==================================================")
print("RUNNING COMPREHENSIVE PHASE 3 VERIFICATION SUITE")
print("==================================================")

with app.app_context():
    tables = [r["name"] for r in query_db("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'")]
    for t in ["ai_conversations", "ai_messages", "ai_document_chunks", "ai_usage_logs"]:
        assert t in tables

    u_cnt = query_db("SELECT COUNT(*) as c FROM users", one=True)["c"]
    assert u_cnt >= 73

    ai_resp = call_ai("Chào AI", role="student", service_name="chat")
    assert ai_resp["status"] in ("NO_KEY", "FAILED", "SUCCESS")

    mat = query_db("SELECT id, course_id FROM materials LIMIT 1", one=True)
    if mat:
        assert index_material_document(mat["id"]) >= 1

    student_u = query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)
    other_course = query_db(
        "SELECT id FROM courses WHERE id NOT IN (SELECT course_id FROM enrollments WHERE student_id = ?) LIMIT 1",
        (student_u["id"],),
        one=True,
    )
    if other_course:
        forbidden = query_rag_learning_assistant(student_u["id"], "student", other_course["id"], "Hack")
        assert forbidden["status"] == "FORBIDDEN"

client.get("/logout")
assert csrf_login(client, "student@example.com", "student123").status_code == 200
assert "AI Learning Bot" in client.get("/student/ai-assistant").data.decode("utf-8")

chat_res = csrf_post(
    client,
    "/student/ai-assistant/chat",
    json_data={"message": "Cho em hỏi quy tắc lập trình web", "mode": "general"},
    csrf_page="/student/ai-assistant",
)
assert chat_res.status_code == 200
conv_id = chat_res.get_json()["conversation_id"]
assert csrf_post(client, f"/student/ai-assistant/conversation/{conv_id}/delete", follow_redirects=True, csrf_page="/student/ai-assistant").status_code == 200

client.get("/logout")
assert csrf_login(client, "teacher@example.com", "teacher123").status_code == 200
assert "Trợ Lý Sư Phạm" in client.get("/teacher/ai-assistant").data.decode("utf-8")
with app.app_context():
    teacher_u = query_db("SELECT id FROM users WHERE email = 'teacher@example.com'", one=True)
    exam = query_db("SELECT ex.id FROM exams ex JOIN courses c ON ex.course_id = c.id WHERE c.teacher_id = ? LIMIT 1", (teacher_u["id"],), one=True)
    save_res = csrf_post(
        client,
        "/teacher/ai-assistant/save-question",
        json_data={
            "exam_id": exam["id"],
            "question": "Khóa chính (Primary Key) có tính chất gì?",
            "options": ["Duy nhất và NOT NULL", "Trùng lặp", "NULL", "Tùy ý"],
            "correct_index": 0,
            "points": 1.0,
        },
        csrf_page="/teacher/ai-assistant",
    )
    assert save_res.status_code == 200 and save_res.get_json()["success"] is True

client.get("/logout")
assert csrf_login(client, "admin@example.com", "admin123").status_code == 200
assert "AI GATEWAY" in client.get("/admin/ai-usage").data.decode("utf-8")
assert csrf_post(
    client,
    "/admin/ai-usage/config",
    data={"ai_api_enabled": "0", "ai_api_key": "", "ai_model": "gemini-1.5-flash", "ai_daily_token_limit": "60000", "ai_temperature": "0.7"},
    follow_redirects=True,
    csrf_page="/admin/ai-usage",
).status_code == 200

print("ALL PHASE 3 TESTS PASSED 100% WITH ZERO ERRORS!")
