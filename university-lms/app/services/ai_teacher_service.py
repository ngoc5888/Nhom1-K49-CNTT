import json
from database import execute_db, query_db
from services.ai_gateway import call_ai
from services.grade_service import record_grade_audit
from services.rag_service import _resolve_material_file_path, extract_text_from_file, scrub_pii
from services.smart_assessment_service import get_rubric_for_assignment, grade_with_rubric


def generate_quiz_questions(topic, num_questions=3, difficulty="Trung bình", course_name=""):
    """
    Generate multiple-choice quiz questions using AI Gateway.
    Returns parsed list of questions: [{question, options, correct_index, explanation}]
    """
    system_instruction = (
        "Bạn là Chuyên gia Khảo thí và Đo lường Giáo dục Đại học. "
        "Nhiệm vụ của bạn là soạn các câu hỏi trắc nghiệm chất lượng cao. "
        "Định dạng phản hồi BẮT BUỘC là một JSON Array hợp lệ, không chứa văn bản thừa bên ngoài: "
        '[{"question": "Nội dung câu hỏi...", "options": ["Đáp án A", "Đáp án B", "Đáp án C", "Đáp án D"], '
        '"correct_index": 0, "explanation": "Giải thích tại sao đáp án này đúng..."}]'
    )

    prompt = (
        f"Hãy tạo {num_questions} câu hỏi trắc nghiệm 4 lựa chọn (A, B, C, D) "
        f"cho môn học '{course_name}', chủ đề: '{topic}'. "
        f"Mức độ khó: {difficulty}. "
        "Mỗi câu hỏi phải có 1 đáp án đúng duy nhất, các phương án nhiễu hợp lý và giải thích chi tiết."
    )

    ai_res = call_ai(
        prompt=prompt,
        system_instruction=system_instruction,
        role="teacher",
        service_name="quiz_gen",
    )

    if not ai_res["success"]:
        return {
            "success": False,
            "status": ai_res["status"],
            "message": ai_res["content"],
            "questions": [],
        }

    raw_text = ai_res["content"].strip()
    if raw_text.startswith("```"):
        raw_text = raw_text.split("```")[1]
        if raw_text.startswith("json"):
            raw_text = raw_text[4:]
        raw_text = raw_text.strip()

    try:
        parsed_questions = json.loads(raw_text)
        return {
            "success": True,
            "status": "SUCCESS",
            "message": f"Đã tạo thành công {len(parsed_questions)} câu hỏi trắc nghiệm.",
            "questions": parsed_questions,
        }
    except Exception:
        return {
            "success": False,
            "status": "PARSE_ERROR",
            "message": f"Không thể phân tích định dạng JSON từ phản hồi AI: {raw_text[:200]}",
            "questions": [],
        }


def generate_lecture_outline(topic, course_name=""):
    """Generate a lecture outline / syllabus structure."""
    system_instruction = (
        "Bạn là Trợ lý Sư phạm Đại học. Hãy soạn dàn ý bài giảng chi tiết, "
        "có mục tiêu, nội dung chính, bài tập và tài liệu tham khảo."
    )
    prompt = f"Soạn đề cương bài giảng chi tiết cho môn '{course_name}', bài học: '{topic}'."
    return call_ai(prompt=prompt, system_instruction=system_instruction, role="teacher", service_name="outline_gen")


def save_generated_question_to_exam(exam_id, question_text, options, correct_index, points=1.0):
    """Save an AI generated question directly to the database questions table for an exam."""
    return execute_db(
        """
        INSERT INTO questions (exam_id, question_text, question_type, options_json, correct_answers_json, points)
        VALUES (?, ?, 'single', ?, ?, ?)
        """,
        (exam_id, question_text, json.dumps(options, ensure_ascii=False), json.dumps([correct_index]), points),
    )


def generate_ai_rubric_draft(rubric_id, submission_id, teacher_id):
    """
    Generate an AI draft rubric grading proposal for a student submission.
    CRITICAL INTEGRITY GUARANTEE: Proposals remain strictly in `ai_rubric_drafts` with status='draft'
    and NEVER modify `submissions.score` or `rubric_evaluations` until explicitly approved by the teacher.
    """
    sub = query_db(
        """
        SELECT s.*, a.title as assignment_title, a.course_id, c.teacher_id
        FROM submissions s
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE s.id = ?
        """,
        (submission_id,),
        one=True,
    )
    if not sub:
        return {"success": False, "status_code": 404, "message": "Bài nộp không tồn tại."}
    if sub["teacher_id"] != teacher_id:
        return {"success": False, "status_code": 403, "message": "Bạn không phụ trách lớp học phần này."}

    rubric = get_rubric_for_assignment(sub["assignment_id"])
    if not rubric or rubric["id"] != int(rubric_id):
        return {"success": False, "status_code": 400, "message": "Rubric không thuộc bài tập của bài nộp này."}

    criteria = rubric.get("criteria") or []
    if not criteria:
        return {"success": False, "status_code": 400, "message": "Rubric chưa có tiêu chí chấm điểm."}

    file_excerpt = ""
    if sub["file_path"]:
        real_path = _resolve_material_file_path(sub["file_path"])
        if real_path:
            file_excerpt = extract_text_from_file(real_path)[:1500]
    submission_context = scrub_pii(
        f"Ghi chú nộp bài: {sub['notes'] or '(không có)'}\n"
        f"Trích đoạn tệp bài làm: {file_excerpt or '(chưa đọc được nội dung tệp)'}"
    )

    crit_desc = "\n".join(
        f"- criterion_id={c['id']} | {c['criterion_name']} (tối đa {c['max_points']} điểm, trọng số {c['weight_pct']}%)"
        for c in criteria
    )
    system_instruction = (
        "Bạn là trợ lý chấm bài theo Rubric. Hãy đánh giá nháp từng tiêu chí và trả về ĐÚNG JSON object: "
        '{"overall_comment": "...", "evaluations": [{"criterion_id": 1, "awarded_points": 8.0, "feedback": "..."}]}'
    )
    prompt = f"Bài tập: {rubric['title']}\nTiêu chí:\n{crit_desc}\n\nBài nộp sinh viên:\n{submission_context}"

    ai_res = call_ai(
        prompt=prompt,
        system_instruction=system_instruction,
        user_id=teacher_id,
        role="teacher",
        service_name="rubric_draft",
    )

    proposals = []
    model_used = "heuristic-fallback"
    overall_comment = "Bản chấm nháp tự động theo tiêu chí Rubric (chờ giảng viên xem xét và duyệt)."

    if ai_res.get("success") and ai_res.get("content"):
        raw = ai_res["content"].strip()
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1] if len(parts) > 1 else raw
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()
        try:
            parsed = json.loads(raw)
            ai_evals = {int(e["criterion_id"]): e for e in parsed.get("evaluations", []) if "criterion_id" in e}
            overall_comment = parsed.get("overall_comment") or overall_comment
            for c in criteria:
                cid = int(c["id"])
                max_pts = float(c["max_points"] or 10.0)
                match = ai_evals.get(cid, {})
                pts = min(max_pts, max(0.0, float(match.get("awarded_points", round(max_pts * 0.75, 1)))))
                proposals.append(
                    {
                        "criterion_id": cid,
                        "criterion_name": c["criterion_name"],
                        "max_points": max_pts,
                        "weight_pct": float(c["weight_pct"] or 0.0),
                        "awarded_points": round(pts, 2),
                        "feedback": str(match.get("feedback", "Đáp ứng cơ bản tiêu chí, giảng viên kiểm tra thêm.")).strip(),
                    }
                )
            model_used = "gemini-gateway"
        except Exception:
            proposals = []

    if not proposals:
        # Offline deterministic heuristic draft based on evidence length & notes presence
        text_len = len((sub["notes"] or "") + file_excerpt)
        base_ratio = 0.82 if (sub["file_path"] and text_len >= 40) else (0.72 if sub["file_path"] or text_len >= 20 else 0.55)
        if sub["is_late"]:
            base_ratio = max(0.4, base_ratio - 0.1)
        for c in criteria:
            max_pts = float(c["max_points"] or 10.0)
            suggested_pts = round(max_pts * base_ratio, 2)
            fb = f"Đề xuất nháp dựa trên mức độ đầy đủ minh chứng bài nộp ({text_len} ký tự)."
            if sub["is_late"]:
                fb += " Lưu ý: bài nộp trễ hạn."
            proposals.append(
                {
                    "criterion_id": int(c["id"]),
                    "criterion_name": c["criterion_name"],
                    "max_points": max_pts,
                    "weight_pct": float(c["weight_pct"] or 0.0),
                    "awarded_points": suggested_pts,
                    "feedback": fb,
                }
            )

    suggested_total = 0.0
    for p in proposals:
        ratio = min(1.0, max(0.0, p["awarded_points"] / (p["max_points"] or 10.0)))
        suggested_total += ratio * (p["weight_pct"] / 10.0)
    suggested_total = round(min(10.0, suggested_total), 2)

    draft_id = execute_db(
        """
        INSERT INTO ai_rubric_drafts
            (rubric_id, submission_id, teacher_id, proposals_json, suggested_total, overall_comment, model_used, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'draft')
        """,
        (
            rubric_id,
            submission_id,
            teacher_id,
            json.dumps(proposals, ensure_ascii=False),
            suggested_total,
            overall_comment,
            model_used,
        ),
    )

    return {
        "success": True,
        "status_code": 200,
        "draft_id": draft_id,
        "status": "draft",
        "suggested_total": suggested_total,
        "proposals": proposals,
        "model_used": model_used,
        "message": f"Đã tạo bản chấm nháp AI ({suggested_total}/10). Điểm chưa được công bố cho tới khi giảng viên duyệt.",
    }


def get_rubric_drafts_for_assignment(assignment_id):
    """Fetch AI rubric drafts keyed by submission_id for a teacher grading view."""
    rows = query_db(
        """
        SELECT d.*
        FROM ai_rubric_drafts d
        JOIN submissions s ON d.submission_id = s.id
        WHERE s.assignment_id = ?
        ORDER BY d.id DESC
        """,
        (assignment_id,),
    )
    by_sub = {}
    for r in rows:
        sid = r["submission_id"]
        if sid not in by_sub:
            d = dict(r)
            try:
                d["proposals"] = json.loads(d["proposals_json"] or "[]")
            except Exception:
                d["proposals"] = []
            by_sub[sid] = d
    return by_sub


def approve_ai_rubric_draft(draft_id, teacher_id, overridden_scores=None):
    """Approve an AI draft (optionally adjusted by teacher) and publish final grade to submissions & grade_audit."""
    draft = query_db(
        """
        SELECT d.*, s.student_id, s.score as current_score, a.course_id, c.teacher_id as course_teacher_id
        FROM ai_rubric_drafts d
        JOIN submissions s ON d.submission_id = s.id
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE d.id = ?
        """,
        (draft_id,),
        one=True,
    )
    if not draft:
        return {"success": False, "status_code": 404, "message": "Bản chấm nháp không tồn tại."}
    if draft["course_teacher_id"] != teacher_id:
        return {"success": False, "status_code": 403, "message": "Bạn không có quyền duyệt điểm của lớp học phần khác."}
    if draft["status"] != "draft":
        return {"success": False, "status_code": 400, "message": f"Bản nháp này đã ở trạng thái '{draft['status']}'."}

    proposals = json.loads(draft["proposals_json"] or "[]")
    evaluations = []
    for p in proposals:
        cid = int(p["criterion_id"])
        pts = float(p["awarded_points"])
        if overridden_scores and str(cid) in overridden_scores:
            pts = float(overridden_scores[str(cid)])
        evaluations.append({"criterion_id": cid, "awarded_points": pts, "feedback": p.get("feedback", "")})

    res = grade_with_rubric(draft["rubric_id"], draft["submission_id"], evaluations, teacher_id)
    if res.get("success"):
        execute_db(
            """
            UPDATE ai_rubric_drafts
            SET status = 'approved', reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (teacher_id, draft_id),
        )
        record_grade_audit(
            course_id=draft["course_id"],
            student_id=draft["student_id"],
            teacher_id=teacher_id,
            action="AI_RUBRIC_APPROVED",
            old_values={"submission_id": draft["submission_id"], "score": draft["current_score"]},
            new_values={"submission_id": draft["submission_id"], "score": res["final_score"], "draft_id": draft_id},
            old_total=draft["current_score"],
            new_total=res["final_score"],
            note=f"Duyệt bản nháp AI #{draft_id}",
        )
        res["status_code"] = 200
        return res
    return {"success": False, "status_code": 400, "message": res.get("message", "Lỗi khi lưu điểm Rubric.")}


def reject_ai_rubric_draft(draft_id, teacher_id):
    """Reject/discard an AI rubric draft without publishing any score."""
    draft = query_db(
        """
        SELECT d.id, d.status, c.teacher_id as course_teacher_id
        FROM ai_rubric_drafts d
        JOIN submissions s ON d.submission_id = s.id
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE d.id = ?
        """,
        (draft_id,),
        one=True,
    )
    if not draft:
        return {"success": False, "status_code": 404, "message": "Bản nháp không tồn tại."}
    if draft["course_teacher_id"] != teacher_id:
        return {"success": False, "status_code": 403, "message": "Bạn không có quyền thao tác lớp học phần khác."}
    execute_db(
        "UPDATE ai_rubric_drafts SET status = 'rejected', reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP WHERE id = ?",
        (teacher_id, draft_id),
    )
    return {"success": True, "status_code": 200, "message": "Đã từ chối bản chấm nháp AI."}
