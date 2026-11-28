import json
import random
from datetime import datetime, timedelta, timezone
from database import execute_db, query_db
from services.activity_service import track_activity
from services.auth_service import is_student_enrolled


def _utc_now():
    return datetime.now(timezone.utc)


def _parse_dt(val):
    if not val:
        return None
    txt = str(val).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(txt[:19], fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(str(val).strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _check_exam_window(exam):
    """Verify current time falls inside exam start_time..end_time if configured."""
    now = _utc_now()
    # Notice seeded timestamps in DB may be naive local strings; compare safely in naive local/UTC
    now_local = datetime.now()
    start_dt = _parse_dt(exam["start_time"])
    end_dt = _parse_dt(exam["end_time"])
    if start_dt:
        start_naive = start_dt.replace(tzinfo=None)
        if now_local < start_naive and now < start_dt:
            return False, f"Bài kiểm tra chưa mở. Thời gian mở đề: {exam['start_time']}."
    if end_dt:
        end_naive = end_dt.replace(tzinfo=None)
        if now_local > end_naive and now > end_dt:
            return False, f"Bài kiểm tra đã đóng từ {exam['end_time']}."
    return True, None


def start_or_resume_exam(exam_id, student_user):
    """
    Validate enrollment, check window, create or resume server-side exam_attempt with
    shuffled question order and per-student shuffled answer options.
    Returns (status_code_or_state, payload_dict).
    """
    existing_result = query_db(
        "SELECT * FROM exam_results WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_user["id"]),
        one=True,
    )
    if existing_result:
        return "ALREADY_SUBMITTED", {"result": existing_result}

    exam = query_db(
        "SELECT ex.*, c.name as course_name FROM exams ex JOIN courses c ON ex.course_id = c.id WHERE ex.id = ?",
        (exam_id,),
        one=True,
    )
    if not exam:
        return "NOT_FOUND", {"message": "Bài kiểm tra không tồn tại."}

    if student_user["role"] == "student" and not is_student_enrolled(student_user["id"], exam["course_id"]):
        return "FORBIDDEN", {"message": "Bạn chưa đăng ký tham gia lớp học phần của bài thi này."}

    window_ok, window_msg = _check_exam_window(exam)
    if not window_ok:
        return "WINDOW_CLOSED", {"message": window_msg}

    questions = query_db("SELECT * FROM questions WHERE exam_id = ?", (exam_id,))
    questions_by_id = {q["id"]: dict(q) for q in questions}

    attempt = query_db(
        "SELECT * FROM exam_attempts WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_user["id"]),
        one=True,
    )
    now = _utc_now()

    if not attempt:
        q_ids = list(questions_by_id.keys())
        random.shuffle(q_ids)

        option_order = {}
        for qid in q_ids:
            opts = json.loads(questions_by_id[qid]["options_json"])
            indices = list(range(len(opts)))
            random.shuffle(indices)
            option_order[str(qid)] = indices

        duration_mins = max(1, int(exam["duration_minutes"] or 45))
        expires_at = now + timedelta(minutes=duration_mins)
        execute_db(
            """
            INSERT INTO exam_attempts (exam_id, student_id, started_at, expires_at, question_order_json, option_order_json, status)
            VALUES (?, ?, ?, ?, ?, ?, 'IN_PROGRESS')
            """,
            (
                exam_id,
                student_user["id"],
                now.isoformat(),
                expires_at.isoformat(),
                json.dumps(q_ids),
                json.dumps(option_order),
            ),
        )
        attempt = query_db(
            "SELECT * FROM exam_attempts WHERE exam_id = ? AND student_id = ?",
            (exam_id, student_user["id"]),
            one=True,
        )
        track_activity(student_user["id"], course_id=exam["course_id"], event_type="TAKE_EXAM", reference_id=exam_id)
    else:
        q_ids = json.loads(attempt["question_order_json"] or "[]")
        option_order = json.loads(attempt["option_order_json"] or "{}")

    expires_at = _parse_dt(attempt["expires_at"]) or now
    remaining_seconds = max(0, int((expires_at - now).total_seconds()))

    if remaining_seconds <= 0 and attempt["status"] == "IN_PROGRESS":
        execute_db("UPDATE exam_attempts SET status = 'EXPIRED' WHERE id = ?", (attempt["id"],))
        return "EXPIRED", {"message": "Thời gian làm bài thi của bạn đã hết."}

    if attempt["status"] == "EXPIRED":
        return "EXPIRED", {"message": "Phiên làm bài thi này đã hết hạn."}

    formatted_questions = []
    # Fallback if questions were added after attempt creation
    ordered_ids = [qid for qid in q_ids if qid in questions_by_id]
    for qid in questions_by_id:
        if qid not in ordered_ids:
            ordered_ids.append(qid)

    for qid in ordered_ids:
        q_dict = dict(questions_by_id[qid])
        orig_opts = json.loads(q_dict["options_json"])
        perm = option_order.get(str(qid), list(range(len(orig_opts))))
        q_dict["options"] = [orig_opts[idx] for idx in perm if idx < len(orig_opts)]
        formatted_questions.append(q_dict)

    return "OK", {
        "exam": exam,
        "questions": formatted_questions,
        "remaining_seconds": remaining_seconds,
        "attempt": attempt,
    }


def submit_exam_attempt(exam_id, student_user, form_data, grace_seconds=15):
    """
    Enforce server-side timer + enrollment + translate shuffled options back to canonical indices
    before scoring and storing exam_results atomically.
    """
    exam = query_db("SELECT * FROM exams WHERE id = ?", (exam_id,), one=True)
    if not exam:
        return "NOT_FOUND", 404, "Bài kiểm tra không tồn tại."

    if student_user["role"] == "student" and not is_student_enrolled(student_user["id"], exam["course_id"]):
        return "FORBIDDEN", 403, "Bạn chưa đăng ký tham gia lớp học phần của bài thi này."

    existing_result = query_db(
        "SELECT id FROM exam_results WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_user["id"]),
        one=True,
    )
    if existing_result:
        return "ALREADY_SUBMITTED", 200, "Bạn đã nộp bài thi này trước đó."

    attempt = query_db(
        "SELECT * FROM exam_attempts WHERE exam_id = ? AND student_id = ?",
        (exam_id, student_user["id"]),
        one=True,
    )
    if not attempt:
        return "NO_ATTEMPT", 400, "Phiên làm bài thi chưa được khởi tạo hợp lệ."

    now = _utc_now()
    expires_at = _parse_dt(attempt["expires_at"])
    if not expires_at or now > expires_at + timedelta(seconds=grace_seconds) or attempt["status"] == "EXPIRED":
        execute_db("UPDATE exam_attempts SET status = 'EXPIRED' WHERE id = ?", (attempt["id"],))
        return "EXPIRED", 403, "Đã quá thời gian làm bài thi trên máy chủ. Bài nộp bị từ chối."

    option_order = json.loads(attempt["option_order_json"] or "{}")
    questions = query_db("SELECT * FROM questions WHERE exam_id = ?", (exam_id,))
    total_questions = len(questions)
    correct_count = 0
    total_points_earned = 0.0
    total_possible_points = sum(q["points"] for q in questions) if questions else 10.0

    student_answers = {}
    for q in questions:
        q_id = str(q["id"])
        correct_indices = json.loads(q["correct_answers_json"])
        perm = option_order.get(q_id)

        selected_displayed = form_data.getlist(f"question_{q_id}")
        displayed_indices = [int(x) for x in selected_displayed if str(x).isdigit()]

        # Translate shuffled display index back to canonical original option index
        if perm:
            canonical_selected = [perm[idx] for idx in displayed_indices if 0 <= idx < len(perm)]
        else:
            canonical_selected = displayed_indices

        student_answers[q_id] = canonical_selected
        if sorted(canonical_selected) == sorted(correct_indices):
            correct_count += 1
            total_points_earned += q["points"]

    final_score = round((total_points_earned / total_possible_points) * 10.0, 1) if total_possible_points > 0 else 0.0

    execute_db(
        """
        INSERT INTO exam_results (exam_id, student_id, started_at, score, total_questions, correct_count, answers_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            exam_id,
            student_user["id"],
            attempt["started_at"],
            final_score,
            total_questions,
            correct_count,
            json.dumps(student_answers),
        ),
    )
    execute_db(
        "UPDATE exam_attempts SET status = 'SUBMITTED', submitted_at = ? WHERE id = ?",
        (now.isoformat(), attempt["id"]),
    )

    track_activity(
        student_user["id"],
        course_id=exam["course_id"],
        event_type="SUBMIT_EXAM",
        reference_id=exam_id,
        metadata={"score": final_score, "correct_count": correct_count, "total_questions": total_questions},
    )
    return "OK", 200, f"Nộp bài kiểm tra thành công! Điểm của bạn: {final_score}/10"
