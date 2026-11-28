import json
import os
from datetime import datetime, timedelta
from docx import Document

from database import execute_db, query_db
from werkzeug.security import generate_password_hash
from services.ecosystem_service import verify_open_badges_30
from services.portfolio_competency_service import get_or_create_student_portfolio, seed_default_badges_if_empty
from services.predictive_service import evaluate_student_risk, get_intervention_accuracy_metrics
from services.rag_service import index_material_document, scrub_pii, search_relevant_chunks
from services.smart_assessment_service import create_assessment_matrix, create_bank_question, generate_exam_from_matrix
from tests.conftest import get_csrf_token, login_with_csrf


def _build_minimal_pdf_bytes(text_line="Backpropagation Neural Network Vector Guide"):
    """Build a valid minimal single-page uncompressed PDF containing readable ASCII text."""
    safe_txt = text_line.replace("(", "").replace(")", "")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe_txt}) Tj ET\n".encode("ascii")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        b"4 0 obj << /Length " + str(len(stream)).encode("ascii") + b" >> stream\n" + stream + b"endstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


# ==============================================================================
# P2 #7: RAG PDF & DOCX Extraction + Vector Embedding Search + PII Scrubbing
# ==============================================================================

def test_rag_pdf_docx_vector_search_and_pii_scrubbing(app):
    upload_dir = os.path.join(app.config["UPLOAD_FOLDER"], "materials")
    os.makedirs(upload_dir, exist_ok=True)
    pdf_rel = "materials/test_neural_net.pdf"
    docx_rel = "materials/test_web_arch.docx"

    with open(os.path.join(app.config["UPLOAD_FOLDER"], pdf_rel), "wb") as f:
        f.write(_build_minimal_pdf_bytes("Backpropagation Gradient Descent Transformer"))

    doc = Document()
    doc.add_paragraph("RESTful API Microservices Architecture Pattern")
    doc.save(os.path.join(app.config["UPLOAD_FOLDER"], docx_rel))

    with app.app_context():
        mat_pdf = execute_db(
            "INSERT INTO materials (course_id, title, description, file_path, file_type, uploaded_by) VALUES (1, 'Tai lieu AI', 'Deep Learning', ?, 'PDF', 2)",
            (pdf_rel,),
        )
        mat_docx = execute_db(
            "INSERT INTO materials (course_id, title, description, file_path, file_type, uploaded_by) VALUES (1, 'Tai lieu Web', 'Backend', ?, 'Word', 2)",
            (docx_rel,),
        )
        assert index_material_document(mat_pdf) >= 1
        assert index_material_document(mat_docx) >= 1

        chunk_row = query_db("SELECT embedding_json, content FROM ai_document_chunks WHERE material_id = ?", (mat_pdf,), one=True)
        vec = json.loads(chunk_row["embedding_json"])
        assert len(vec) == 128 and any(abs(x) > 0 for x in vec)
        assert "Backpropagation" in chunk_row["content"]

        hits = search_relevant_chunks(1, "Transformer Backpropagation", top_k=2)
        assert len(hits) >= 1 and hits[0]["material_id"] == mat_pdf

        hits_docx = search_relevant_chunks(1, "Microservices Architecture", top_k=2)
        assert len(hits_docx) >= 1 and hits_docx[0]["material_id"] == mat_docx

    scrubbed = scrub_pii("Lien he dovietanh@hpu2.edu.vn hoac 0987654321 ma K49CNTT01")
    assert "dovietanh@hpu2.edu.vn" not in scrubbed
    assert "0987654321" not in scrubbed
    assert "K49CNTT01" not in scrubbed


# ==============================================================================
# P2 #8: AI Draft Rubric Grading (Unpublished until Teacher Approval)
# ==============================================================================

def test_ai_rubric_draft_requires_teacher_approval(app, client):
    with app.app_context():
        assign_id = execute_db(
            "INSERT INTO assignments (course_id, title, description, due_date, max_points, created_by) VALUES (1, 'Lab AI Draft', 'Test', '2026-12-30 23:59:00', 10, 2)"
        )
        rubric_id = execute_db(
            "INSERT INTO rubrics (assignment_id, title, description, created_by) VALUES (?, 'Rubric Lab Draft', 'Chuan', 2)",
            (assign_id,),
        )
        execute_db(
            "INSERT INTO rubric_criteria (rubric_id, criterion_name, weight_pct, max_points) VALUES (?, 'Tinh dung dan', 100, 10)",
            (rubric_id,),
        )
        student = query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)
        sub_id = execute_db(
            "INSERT INTO submissions (assignment_id, student_id, notes) VALUES (?, ?, 'Bai lam hoan chinh co kiem thu day du')",
            (assign_id, student["id"]),
        )
        other_teacher = query_db("SELECT email FROM users WHERE role = 'teacher' AND id != 2 LIMIT 1", one=True)

    # Another teacher cannot generate draft for Course 1's submission
    assert login_with_csrf(client, other_teacher["email"], "teacher123", follow_redirects=False).status_code == 302
    res_other = client.post(
        "/teacher/rubric-drafts/generate",
        json={"rubric_id": rubric_id, "submission_id": sub_id},
        headers={"X-CSRFToken": get_csrf_token(client, "/teacher/dashboard")},
    )
    assert res_other.status_code == 403

    # Owner teacher generates draft -> submission score MUST remain None!
    client.get("/logout")
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    csrf_t = get_csrf_token(client, "/teacher/assignments")
    gen = client.post(
        "/teacher/rubric-drafts/generate",
        json={"rubric_id": rubric_id, "submission_id": sub_id},
        headers={"X-CSRFToken": csrf_t},
    )
    assert gen.status_code == 200
    payload = gen.get_json()
    assert payload["success"] is True and payload["status"] == "draft"
    draft_id = payload["draft_id"]

    with app.app_context():
        sub_before = query_db("SELECT score FROM submissions WHERE id = ?", (sub_id,), one=True)
        assert sub_before["score"] is None

    # Teacher approves draft -> score published + grade_audit recorded
    app_res = client.post(
        f"/teacher/rubric-drafts/{draft_id}/approve",
        json={},
        headers={"X-CSRFToken": csrf_t},
    )
    assert app_res.status_code == 200 and app_res.get_json()["success"] is True

    with app.app_context():
        sub_after = query_db("SELECT score FROM submissions WHERE id = ?", (sub_id,), one=True)
        assert sub_after["score"] is not None and sub_after["score"] > 0
        audit = query_db(
            "SELECT * FROM grade_audit WHERE action = 'AI_RUBRIC_APPROVED' AND student_id = (SELECT student_id FROM submissions WHERE id = ?)",
            (sub_id,),
            one=True,
        )
        assert audit is not None


# ==============================================================================
# P2 #9 & #10: 40-Question Matrix & 3-Tier Risk + Advisor Accuracy Tracking
# ==============================================================================

def test_forty_question_matrix_and_warning_accuracy(app, client):
    with app.app_context():
        for ch in range(1, 5):
            for _ in range(4):
                create_bank_question(course_id=1, question_text=f"C{ch} Easy", options=["A", "B", "C", "D"], correct_answers=[0], chapter_num=ch, difficulty="EASY", points=0.25, created_by=2)
            for _ in range(3):
                create_bank_question(course_id=1, question_text=f"C{ch} Med", options=["A", "B", "C", "D"], correct_answers=[0], chapter_num=ch, difficulty="MEDIUM", points=0.25, created_by=2)
            for _ in range(3):
                create_bank_question(course_id=1, question_text=f"C{ch} Hard", options=["A", "B", "C", "D"], correct_answers=[0], chapter_num=ch, difficulty="HARD", points=0.25, created_by=2)
        mat_res = create_assessment_matrix(
            course_id=1,
            title="De chuan 40 cau",
            description="Ma tran kiem thu 40 cau",
            items=[
                {"chapter_num": ch, "easy_count": 4, "medium_count": 3, "hard_count": 3, "points_per_question": 0.25}
                for ch in range(1, 5)
            ],
            created_by=2,
        )
        exam_res = generate_exam_from_matrix(mat_res["matrix_id"], "Ky thi 40 cau", duration_minutes=60, created_by=2)
        assert exam_res["success"] is True
        q_cnt = query_db("SELECT COUNT(*) as c FROM questions WHERE exam_id = ?", (exam_res["exam_id"],), one=True)["c"]
        assert q_cnt == 40

        risk = evaluate_student_risk(student_id=query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)["id"], course_id=1)
        assert risk["tier_label"].startswith("Mức ")
        assert 0.0 <= risk["ml_risk_score"] <= 100.0

    # Advisor resolves alert with accuracy rating
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    with app.app_context():
        teacher_u = query_db("SELECT id FROM users WHERE email = 'teacher@example.com'", one=True)
        t_course = query_db("SELECT id FROM courses WHERE teacher_id = ? LIMIT 1", (teacher_u["id"],), one=True)
    csrf_t = get_csrf_token(client, f"/teacher/analytics?course_id={t_course['id']}")
    with app.app_context():
        inter = query_db("SELECT id, course_id FROM student_interventions WHERE course_id = ? LIMIT 1", (t_course["id"],), one=True)
    res = client.post(
        f"/teacher/analytics/interventions/{inter['id']}/update",
        data={"status": "resolved", "notes": "Da ho tro", "outcome_accurate": "1", "course_id": inter["course_id"], "csrf_token": csrf_t},
        follow_redirects=False,
    )
    assert res.status_code == 302
    with app.app_context():
        acc = get_intervention_accuracy_metrics(course_id=inter["course_id"])
        assert acc["evaluated_count"] >= 1 and acc["accuracy_pct"] == 100.0


# ==============================================================================
# P2 #11: Email Notification Queue + Deadline Dispatcher
# ==============================================================================

def test_email_queue_assignment_grade_and_deadline_dispatcher(app, client):
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    csrf_t = get_csrf_token(client, "/teacher/assignments")
    soon_due = (datetime.now() + timedelta(hours=12)).strftime("%Y-%m-%d %H:%M:%S")
    res = client.post(
        "/teacher/assignment/create",
        data={"course_id": 1, "title": "Bai tap deadline 12h", "due_date": soon_due, "max_points": 10, "csrf_token": csrf_t},
        follow_redirects=False,
    )
    assert res.status_code == 302

    with app.app_context():
        queued_assign = query_db("SELECT COUNT(*) as c FROM email_queue WHERE category = 'new_assignment' AND status = 'pending'", one=True)["c"]
        assert queued_assign >= 1

    # Admin runs background email queue & deadline reminder scanner
    client.get("/logout")
    assert login_with_csrf(client, "admin@example.com", "admin123", follow_redirects=False).status_code == 302
    csrf_a = get_csrf_token(client, "/admin/dashboard")
    run_res = client.post("/admin/email-queue/run", headers={"X-CSRFToken": csrf_a})
    assert run_res.status_code == 200
    stats = run_res.get_json()
    assert stats["queued_deadlines"] >= 1
    assert stats["sent"] >= 2
    assert len(app.extensions.get("mail_outbox", [])) >= 2


# ==============================================================================
# P2 #12: School SSO OAuth2/OIDC Domain & Academic Directory Enforcement
# ==============================================================================

def test_school_sso_domain_enforcement_and_login(app, client, monkeypatch):
    # State mismatch blocked
    res_bad_state = client.get("/auth/sso/google/callback?state=invalid&code=abc")
    assert res_bad_state.status_code == 400

    def _run_callback(email):
        with client.session_transaction() as sess:
            sess["sso_state"] = "valid-sso-state"
            sess["sso_nonce"] = "valid-nonce"
        monkeypatch.setattr(
            "routes.auth_routes.exchange_sso_code_for_userinfo",
            lambda provider, code, uri: ({"email": email, "sub": f"sub-{email}"}, None),
        )
        return client.get("/auth/sso/google/callback?state=valid-sso-state&code=authcode", follow_redirects=False)

    # Personal Gmail account outside school domain is rejected
    res_gmail = _run_callback("outsider@gmail.com")
    assert res_gmail.status_code == 403

    # School domain but not registered in academic roster is rejected
    res_unknown = _run_callback("not.registered@hpu2.edu.vn")
    assert res_unknown.status_code == 403

    # Registered school account (@hpu2.edu.vn) succeeds & receives mapped student role
    with app.app_context():
        execute_db(
            "INSERT INTO users (email, password_hash, full_name, role, is_active) VALUES (?, ?, ?, 'student', 1)",
            ("dovietanh@hpu2.edu.vn", generate_password_hash("sso-placeholder"), "Do Viet Anh"),
        )
    res_ok = _run_callback("dovietanh@hpu2.edu.vn")
    assert res_ok.status_code == 302
    assert "/student/dashboard" in res_ok.headers.get("Location", "")


# ==============================================================================
# P3 #13 & #14: LTI 1.3 Launch + JWKS & Open Badges 3.0 Verifiable Credential
# ==============================================================================

def test_lti_13_launch_replay_protection_and_open_badges_30(app, client):
    # JWKS endpoint
    jwks = client.get("/.well-known/jwks.json").get_json()
    assert jwks["keys"][0]["alg"] == "RS256" and jwks["keys"][0]["kty"] == "RSA"

    # Enrolled student launches LTI 1.3 tool
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302
    page = client.get("/courses/1/lti")
    assert page.status_code == 200
    csrf_t = get_csrf_token(client, "/courses/1/lti")
    with app.app_context():
        tool = query_db("SELECT id FROM lti_tools WHERE course_id = 1 LIMIT 1", one=True)
    launch_res = client.post(f"/courses/1/lti/launch/{tool['id']}", data={"csrf_token": csrf_t})
    assert launch_res.status_code == 200
    html = launch_res.get_data(as_text=True)
    import re
    m = re.search(r'name="id_token"\s+value="([^"]+)"', html)
    assert m is not None
    id_token = m.group(1)

    tool_resp = client.post("/lti/sample-tool/launch", data={"id_token": id_token})
    assert tool_resp.status_code == 200
    assert "LTI 1.3 RS256 THÀNH CÔNG" in tool_resp.get_data(as_text=True)

    # Replaying same LTI token rejected (one-time nonce consumed)
    replay = client.post("/lti/sample-tool/launch", data={"id_token": id_token})
    assert replay.status_code == 403

    # Open Badges 3.0 & verifiable cryptographic proof
    with app.app_context():
        seed_default_badges_if_empty()
        stu = query_db("SELECT id FROM users WHERE email = 'student@example.com'", one=True)
        get_or_create_student_portfolio(stu["id"])
        badge = query_db("SELECT id FROM digital_badges LIMIT 1", one=True)
        sb_id = execute_db(
            "INSERT INTO student_badges (badge_id, student_id, course_id, evidence_text) VALUES (?, ?, 1, 'Pass 9.5')",
            (badge["id"], stu["id"]),
        )
    ob3 = client.get(f"/api/v1/interop/badges/{sb_id}/ob3.json").get_json()
    assert "OpenBadgeCredential" in ob3["type"]
    verify_json = client.get(f"/api/v1/interop/badges/{sb_id}/verify").get_json()
    assert verify_json["valid"] is True

    # Tampered recipient invalidates proof
    ob3["credentialSubject"]["id"] = "mailto:attacker@evil.org"
    assert verify_open_badges_30(ob3)["valid"] is False

    # Portable portfolio JSON export
    exp = client.get(f"/portfolio/{stu['id']}/export")
    assert exp.status_code == 200
    exp_data = exp.get_json()
    assert len(exp_data["verifiable_badges_ob3"]) >= 1


# ==============================================================================
# P3 #15: Interactive H5P/Video Progress & Live Jitsi Attendance
# ==============================================================================

def test_interactive_progress_and_live_attendance(app, client):
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    csrf_t = get_csrf_token(client, "/teacher/courses/1/engagement")
    res_sess = client.post(
        "/teacher/courses/1/live-sessions/create",
        data={"title": "Buoi 1 Jitsi", "provider": "jitsi", "scheduled_at": "2026-12-05 08:00", "csrf_token": csrf_t},
        follow_redirects=False,
    )
    assert res_sess.status_code == 302

    client.get("/logout")
    assert login_with_csrf(client, "student@example.com", "student123", follow_redirects=False).status_code == 302
    with app.app_context():
        mat = query_db("SELECT id FROM materials WHERE course_id = 1 LIMIT 1", one=True)
        sess = query_db("SELECT id FROM live_sessions WHERE course_id = 1 LIMIT 1", one=True)
    csrf_s = get_csrf_token(client, f"/student/materials/{mat['id']}/viewer")

    prog_res = client.post(
        f"/student/materials/{mat['id']}/progress",
        json={"progress_pct": 100, "video_position_sec": 300, "h5p_score": 9.5, "h5p_max_score": 10},
        headers={"X-CSRFToken": csrf_s},
    )
    assert prog_res.status_code == 200 and prog_res.get_json()["completed"] == 1

    att_res = client.post(
        f"/student/live-sessions/{sess['id']}/join",
        json={"duration_seconds": 120},
        headers={"X-CSRFToken": csrf_s},
    )
    assert att_res.status_code == 200 and att_res.get_json()["attendance"]["status"] == "present"

    # Teacher engagement dashboard shows report
    client.get("/logout")
    assert login_with_csrf(client, "teacher@example.com", "teacher123", follow_redirects=False).status_code == 302
    eng = client.get("/teacher/courses/1/engagement")
    assert eng.status_code == 200
    assert "Buoi 1 Jitsi" in eng.get_data(as_text=True)


# ==============================================================================
# P3 #16: Local Tailwind CSS (No CDN), PWA Manifest/SW, WCAG Baseline, Docker Files
# ==============================================================================

def test_local_tailwind_pwa_wcag_and_deployment_artifacts(app, client):
    login_html = client.get("/login").get_data(as_text=True)
    assert "cdn.tailwindcss.com" not in login_html
    assert "/static/css/tailwind.min.css" in login_html
    assert 'lang="vi"' in login_html
    assert "#main-content" in login_html
    assert "/static/manifest.json" in login_html

    assert client.get("/static/css/tailwind.min.css").status_code == 200
    assert client.get("/static/manifest.json").status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers.get("Service-Worker-Allowed") == "/"

    root = os.path.dirname(app.root_path)
    for rel in ("Dockerfile", "docker-compose.yml", os.path.join("nginx", "nginx.conf"), "tailwind.config.js"):
        assert os.path.isfile(os.path.join(root, rel)), f"Missing deployment file: {rel}"
