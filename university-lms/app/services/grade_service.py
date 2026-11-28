import json
from database import execute_db, query_db
from forms import parse_bounded_float
from services.audit_service import log_audit
from services.auth_service import is_course_teacher, is_student_enrolled


def letter_from_total(total):
    if total >= 9.0:
        return "A+"
    if total >= 8.5:
        return "A"
    if total >= 8.0:
        return "B+"
    if total >= 7.0:
        return "B"
    if total >= 6.5:
        return "C+"
    if total >= 5.5:
        return "C"
    if total >= 4.0:
        return "D"
    return "F"


def a1_from_parts(assignment_score, quiz_score):
    assignment = float(assignment_score or 0)
    quiz = float(quiz_score or 0)
    if quiz == 0 or assignment == quiz:
        return round(assignment, 2)
    return round((assignment + quiz) / 2.0, 2)


def record_grade_audit(
    course_id,
    student_id,
    teacher_id,
    action,
    old_values,
    new_values,
    old_total=None,
    new_total=None,
    grade_id=None,
    note="",
):
    execute_db(
        """
        INSERT INTO grade_audit (
            grade_id, course_id, student_id, teacher_id, action,
            old_values_json, new_values_json, old_total, new_total, note
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            grade_id,
            course_id,
            student_id,
            teacher_id,
            action,
            json.dumps(old_values, ensure_ascii=False),
            json.dumps(new_values, ensure_ascii=False),
            old_total,
            new_total,
            note,
        ),
    )


def update_student_grade(teacher_user, course_id, student_id, raw_a1, raw_a2, raw_a3):
    """Validate teacher ownership, enrollment, 0-10 bounds, update grade and log grade_audit."""
    if not course_id or not student_id:
        return False, 400, "Thiếu thông tin lớp học phần hoặc sinh viên."

    if teacher_user["role"] != "admin" and not is_course_teacher(teacher_user["id"], course_id):
        return False, 403, "Bạn không có quyền sửa điểm cho lớp học phần này."

    if not is_student_enrolled(student_id, course_id):
        return False, 400, "Sinh viên này không thuộc danh sách lớp học phần."

    a1, err1 = parse_bounded_float(raw_a1, "Điểm A1", 0.0, 10.0)
    a2, err2 = parse_bounded_float(raw_a2, "Điểm A2", 0.0, 10.0)
    a3, err3 = parse_bounded_float(raw_a3, "Điểm A3", 0.0, 10.0)
    for err in (err1, err2, err3):
        if err:
            return False, 400, err

    total = round(a1 * 0.2 + a2 * 0.3 + a3 * 0.5, 2)
    letter = letter_from_total(total)

    existing = query_db(
        "SELECT * FROM grades WHERE course_id = ? AND student_id = ?",
        (course_id, student_id),
        one=True,
    )

    old_values = {}
    old_total = None
    if existing:
        old_a1 = a1_from_parts(existing["assignment_score"], existing["quiz_score"])
        old_values = {
            "a1": old_a1,
            "a2": float(existing["midterm_score"] or 0.0),
            "a3": float(existing["final_score"] or 0.0),
            "letter_grade": existing["letter_grade"],
        }
        old_total = float(existing["total_score"] or 0.0)
        grade_id = existing["id"]
        execute_db(
            """
            UPDATE grades
            SET assignment_score = ?, quiz_score = ?, midterm_score = ?, final_score = ?,
                total_score = ?, letter_grade = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (a1, a1, a2, a3, total, letter, grade_id),
        )
        audit_action = "UPDATE_GRADE"
    else:
        grade_id = execute_db(
            """
            INSERT INTO grades (
                course_id, student_id, assignment_score, quiz_score,
                midterm_score, final_score, total_score, letter_grade
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (course_id, student_id, a1, a1, a2, a3, total, letter),
        )
        audit_action = "CREATE_GRADE"

    new_values = {"a1": a1, "a2": a2, "a3": a3, "letter_grade": letter}
    record_grade_audit(
        course_id=course_id,
        student_id=student_id,
        teacher_id=teacher_user["id"],
        action=audit_action,
        old_values=old_values,
        new_values=new_values,
        old_total=old_total,
        new_total=total,
        grade_id=grade_id,
    )

    log_audit(
        user_id=teacher_user["id"],
        user_email=teacher_user["email"],
        user_role=teacher_user["role"],
        action="UPDATE_GRADE",
        target_type="grade",
        target_id=f"course_{course_id}_student_{student_id}",
        details={
            "course_id": course_id,
            "student_id": student_id,
            "old_total": old_total,
            "new_total": total,
            "letter": letter,
        },
    )
    return True, 200, "Cập nhật điểm thành công!"


def grade_submission_record(teacher_user, submission_id, raw_score, feedback=""):
    """Validate ownership and 0-10 score before grading a student submission."""
    sub = query_db(
        """
        SELECT s.*, a.course_id, a.max_points, c.teacher_id
        FROM submissions s
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE s.id = ?
        """,
        (submission_id,),
        one=True,
    )
    if not sub:
        return False, 404, "Không tìm thấy bài nộp.", None

    if teacher_user["role"] != "admin" and sub["teacher_id"] != teacher_user["id"]:
        return False, 403, "Bạn không có quyền chấm bài cho lớp học phần này.", sub["assignment_id"]

    max_allowed = min(10.0, float(sub["max_points"] or 10.0))
    score, err = parse_bounded_float(raw_score, "Điểm chấm bài", 0.0, max_allowed)
    if err:
        return False, 400, err, sub["assignment_id"]

    old_score = sub["score"]
    execute_db(
        """
        UPDATE submissions
        SET score = ?, feedback = ?, graded_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (score, (feedback or "").strip(), submission_id),
    )

    record_grade_audit(
        course_id=sub["course_id"],
        student_id=sub["student_id"],
        teacher_id=teacher_user["id"],
        action="GRADE_SUBMISSION",
        old_values={"submission_id": submission_id, "score": old_score, "feedback": sub["feedback"]},
        new_values={"submission_id": submission_id, "score": score, "feedback": (feedback or "").strip()},
        old_total=old_score,
        new_total=score,
        note=f"Assignment #{sub['assignment_id']}",
    )

    log_audit(
        user_id=teacher_user["id"],
        user_email=teacher_user["email"],
        user_role=teacher_user["role"],
        action="GRADE_SUBMISSION",
        target_type="submission",
        target_id=submission_id,
        details={"old_score": old_score, "new_score": score},
    )
    return True, 200, "Đã lưu điểm và nhận xét thành công!", sub["assignment_id"]
