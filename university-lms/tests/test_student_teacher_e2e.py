import re
from database import query_db
from tests.conftest import get_csrf_token, login_with_csrf


def test_student_calendar_ics_and_discussion_forum_flow(app, client):
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302

    # Core student pages render 200
    for path in (
        "/student/dashboard",
        "/student/classes",
        "/student/materials",
        "/student/assignments",
        "/student/exams",
        "/student/academic-results",
        "/student/learning-path",
        "/student/smart-study",
        "/student/coding-assessments",
        "/student/competencies",
        "/student/portfolio",
        "/student/badges",
        "/notifications",
        "/profile",
        "/calendar",
    ):
        res = client.get(path)
        assert res.status_code == 200, f"Expected 200 for {path}, got {res.status_code}"

    # Calendar API create, list, ICS export, and delete
    csrf_cal = get_csrf_token(client, "/calendar")
    create_ev = client.post(
        "/api/calendar/events",
        json={
            "title": "On tap QA Pytest",
            "start_time": "2026-12-20 09:00",
            "end_time": "2026-12-20 11:00",
            "description": "Chuan bi kiem thu",
            "event_type": "personal",
        },
        headers={"X-CSRFToken": csrf_cal},
    )
    assert create_ev.status_code == 200
    ev_payload = create_ev.get_json()
    assert ev_payload["success"] is True
    ev_id = ev_payload["event_id"]

    list_ev = client.get("/api/calendar/events")
    assert list_ev.status_code == 200
    assert list_ev.get_json()["success"] is True

    ics_res = client.get("/calendar/export.ics")
    assert ics_res.status_code == 200
    assert "BEGIN:VCALENDAR" in ics_res.get_data(as_text=True)

    del_ev = client.delete(f"/api/calendar/events/{ev_id}", headers={"X-CSRFToken": csrf_cal})
    assert del_ev.status_code == 200
    assert del_ev.get_json()["success"] is True

    # Discussion forum: create topic, comment, upvote, student cannot pin (403)
    assert client.get("/courses/1/discussions").status_code == 200
    csrf_f = get_csrf_token(client, "/courses/1/discussions")
    res_topic = client.post(
        "/courses/1/discussions/create",
        data={"title": "Hoi ve kiem thu Flask", "content": "Lam sao co lap SQLite khi chay pytest?", "tags": "pytest,qa", "csrf_token": csrf_f},
        follow_redirects=False,
    )
    assert res_topic.status_code == 302
    loc = res_topic.headers.get("Location", "")
    m = re.search(r"/discussions/(\d+)", loc)
    assert m is not None, f"Unexpected redirect location: {loc}"
    topic_id = int(m.group(1))

    assert client.get(f"/discussions/{topic_id}").status_code == 200
    csrf_d = get_csrf_token(client, f"/discussions/{topic_id}")
    res_cmt = client.post(
        f"/discussions/{topic_id}/comment",
        data={"content": "Dung fixture tmp_path cua pytest la chuan nhat.", "csrf_token": csrf_d},
        follow_redirects=False,
    )
    assert res_cmt.status_code == 302

    res_up = client.post(f"/discussions/{topic_id}/upvote", headers={"X-CSRFToken": csrf_d})
    assert res_up.status_code == 200 and res_up.get_json()["success"] is True

    # Student cannot pin topic -> 403
    res_pin_stu = client.post(f"/discussions/{topic_id}/pin", headers={"X-CSRFToken": csrf_d})
    assert res_pin_stu.status_code == 403

    # Teacher CAN pin topic -> 200
    client.get("/logout")
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    csrf_t = get_csrf_token(client, f"/discussions/{topic_id}")
    res_pin_t = client.post(f"/discussions/{topic_id}/pin", headers={"X-CSRFToken": csrf_t})
    assert res_pin_t.status_code == 200 and res_pin_t.get_json()["success"] is True


def test_teacher_core_pages_and_exam_question_workflow(app, client):
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302

    for path in (
        "/teacher/dashboard",
        "/teacher/classes",
        "/teacher/materials",
        "/teacher/assignments",
        "/teacher/exams",
        "/teacher/grades",
        "/teacher/notifications",
        "/teacher/analytics",
        "/teacher/ai-assistant",
        "/teacher/adaptive-learning",
        "/teacher/question-bank",
        "/teacher/assessment-matrices",
        "/teacher/competencies",
    ):
        res = client.get(path)
        assert res.status_code == 200, f"Expected 200 for {path}, got {res.status_code}"

    # Create an exam in owned course 1 and add a multiple-choice question
    csrf_ex = get_csrf_token(client, "/teacher/exams")
    res_ex = client.post(
        "/teacher/exam/create",
        data={"course_id": "1", "title": "Bai kiem tra QA tu dong", "duration_minutes": "30", "csrf_token": csrf_ex},
        follow_redirects=False,
    )
    assert res_ex.status_code == 302
    with app.app_context():
        exam = query_db("SELECT id FROM exams WHERE title = 'Bai kiem tra QA tu dong'", one=True)
        assert exam is not None
        exam_id = exam["id"]

    assert client.get(f"/teacher/exam/{exam_id}/questions").status_code == 200
    csrf_q = get_csrf_token(client, f"/teacher/exam/{exam_id}/questions")
    res_q = client.post(
        f"/teacher/exam/{exam_id}/question/add",
        data={
            "question_text": "Pytest fixture tmp_path dung de lam gi?",
            "opt_a": "Tao thu muc tam co lap cho moi test",
            "opt_b": "Xoa database san xuat",
            "opt_c": "Khoi dong server Nginx",
            "opt_d": "Bien dich Tailwind CSS",
            "correct_option": "0",
            "points": "2.0",
            "csrf_token": csrf_q,
        },
        follow_redirects=False,
    )
    assert res_q.status_code == 302
    with app.app_context():
        q_cnt = query_db("SELECT COUNT(*) as c FROM questions WHERE exam_id = ?", (exam_id,), one=True)["c"]
        assert q_cnt == 1
