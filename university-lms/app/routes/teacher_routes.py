import json
from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, url_for
from auth import get_current_user, login_required, role_required
from database import execute_db, query_db
from forms import parse_bounded_float, parse_bounded_int
from services.adaptive_service import get_teacher_adaptive_overview
from services.ai_teacher_service import (
    approve_ai_rubric_draft,
    generate_ai_rubric_draft,
    generate_lecture_outline,
    generate_quiz_questions,
    get_rubric_drafts_for_assignment,
    reject_ai_rubric_draft,
    save_generated_question_to_exam,
)
from services.analytics_service import get_teacher_learning_analytics
from services.audit_service import log_audit
from services.auth_service import is_course_teacher, require_course_teacher
from services.email_service import enqueue_grade_published_email, enqueue_new_assignment_emails
from services.file_service import save_uploaded_file
from services.grade_service import a1_from_parts, grade_submission_record, record_grade_audit, update_student_grade
from services.online_coding_service import create_coding_problem, get_coding_problems, seed_default_coding_problems
from services.portfolio_competency_service import get_all_competencies, update_or_verify_student_competency
from services.predictive_service import update_intervention_status
from services.smart_assessment_service import (
    create_assessment_matrix,
    create_bank_question,
    create_rubric,
    delete_bank_question,
    export_question_bank_gift,
    export_question_bank_moodle_xml,
    generate_ai_questions,
    generate_exam_from_matrix,
    get_assessment_matrices,
    get_question_bank,
    get_question_bank_stats,
    get_rubric_for_assignment,
    grade_with_rubric,
    import_questions_gift,
    import_questions_moodle_xml,
    seed_default_question_bank_if_empty,
)

teacher_bp = Blueprint("teacher_bp", __name__, url_prefix="/teacher")


def _abort_forbidden_or_json(msg):
    if request.is_json:
        return jsonify({"success": False, "message": msg}), 403
    flash(msg, "danger")
    abort(403)


def _bad_request(msg, redirect_target=None):
    if request.is_json:
        return jsonify({"success": False, "message": msg}), 400
    flash(msg, "danger")
    return msg, 400


def _ensure_teacher_owns_course(user, course_id):
    if user["role"] == "admin":
        return True
    return is_course_teacher(user["id"], course_id)


@teacher_bp.route("/dashboard")
@login_required
@role_required("teacher")
def dashboard():
    user = get_current_user()
    classes_count = query_db("SELECT COUNT(*) as count FROM courses WHERE teacher_id = ?", (user["id"],), one=True)["count"]
    total_students = query_db(
        """
        SELECT COUNT(DISTINCT e.student_id) as count
        FROM enrollments e
        JOIN courses c ON e.course_id = c.id
        WHERE c.teacher_id = ?
        """,
        (user["id"],),
        one=True,
    )["count"]
    assignments_count = query_db(
        "SELECT COUNT(*) as count FROM assignments a JOIN courses c ON a.course_id = c.id WHERE c.teacher_id = ?",
        (user["id"],),
        one=True,
    )["count"]
    ungraded_count = query_db(
        """
        SELECT COUNT(s.id) as count
        FROM submissions s
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE c.teacher_id = ? AND s.score IS NULL
        """,
        (user["id"],),
        one=True,
    )["count"]
    recent_classes = query_db(
        """
        SELECT c.*, sub.name as subject_name,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE c.teacher_id = ?
        ORDER BY c.id DESC LIMIT 4
        """,
        (user["id"],),
    )
    pending_submissions = query_db(
        """
        SELECT s.*, u.full_name as student_name, a.title as assignment_title, c.name as course_name
        FROM submissions s
        JOIN users u ON s.student_id = u.id
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE c.teacher_id = ? AND s.score IS NULL
        ORDER BY s.submitted_at DESC LIMIT 5
        """,
        (user["id"],),
    )
    return render_template(
        "teacher/dashboard.html",
        classes_count=classes_count,
        total_students=total_students,
        assignments_count=assignments_count,
        ungraded_count=ungraded_count,
        recent_classes=recent_classes,
        pending_submissions=pending_submissions,
    )


@teacher_bp.route("/classes")
@login_required
@role_required("teacher")
def classes():
    user = get_current_user()
    courses = query_db(
        """
        SELECT c.*, sub.name as subject_name, sub.code as subject_code, sub.credits,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE c.teacher_id = ?
        ORDER BY c.id DESC
        """,
        (user["id"],),
    )
    subjects = query_db("SELECT * FROM subjects ORDER BY name ASC")
    return render_template("teacher/classes.html", courses=courses, subjects=subjects)


@teacher_bp.route("/class/create", methods=["POST"])
@login_required
@role_required("teacher")
def create_class():
    user = get_current_user()
    subject_id = request.form.get("subject_id")
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    semester = request.form.get("semester", "HK1 (2024-2025)").strip()
    room = request.form.get("room", "Phòng A.101").strip()
    schedule_info = request.form.get("schedule_info", "Thứ 2 (08:00 - 11:30)").strip()
    description = request.form.get("description", "").strip()

    if not subject_id or not code or not name:
        flash("Vui lòng điền các trường bắt buộc.", "danger")
        return redirect(url_for("teacher_bp.classes"))

    try:
        execute_db(
            """
            INSERT INTO courses (subject_id, teacher_id, code, name, semester, room, schedule_info, description)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (subject_id, user["id"], code, name, semester, room, schedule_info, description),
        )
        flash(f"Tạo lớp học phần {name} ({code}) thành công!", "success")
    except Exception:
        flash(f"Lỗi tạo lớp học: Mã lớp {code} đã tồn tại hoặc dữ liệu không hợp lệ.", "danger")

    return redirect(url_for("teacher_bp.classes"))


@teacher_bp.route("/materials")
@login_required
@role_required("teacher")
def materials():
    user = get_current_user()
    materials_list = query_db(
        """
        SELECT m.*, c.name as course_name
        FROM materials m
        JOIN courses c ON m.course_id = c.id
        WHERE c.teacher_id = ?
        ORDER BY m.created_at DESC
        """,
        (user["id"],),
    )
    my_courses = query_db("SELECT id, name, code FROM courses WHERE teacher_id = ?", (user["id"],))
    return render_template("teacher/materials.html", materials=materials_list, courses=my_courses)


@teacher_bp.route("/material/upload", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def upload_material():
    user = get_current_user()
    course_id = request.form.get("course_id")
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    file_type = request.form.get("file_type", "PDF")
    content_type = request.form.get("content_type", "file").strip() or "file"
    h5p_embed_url = request.form.get("h5p_embed_url", "").strip()
    duration_seconds, err_d = parse_bounded_int(request.form.get("duration_seconds", 0), "Thời lượng (giây)", 0, 86400, 0)
    if err_d:
        return _bad_request(err_d)
    file = request.files.get("material_file")

    if not course_id or not title:
        flash("Vui lòng nhập tên tài liệu và chọn lớp học.", "danger")
        return redirect(url_for("teacher_bp.materials"))

    file_path = ""
    file_size = "0 KB"
    if file and file.filename != "":
        rel_path, size_label, err = save_uploaded_file(file, subdir="materials", prefix=f"mat_{user['id']}")
        if err:
            return _bad_request(err)
        file_path = rel_path
        file_size = size_label
    elif h5p_embed_url:
        file_path = h5p_embed_url
        file_size = "Interactive"

    mat_id = execute_db(
        """
        INSERT INTO materials (course_id, title, description, file_path, file_type, file_size, uploaded_by, content_type, h5p_embed_url, duration_seconds)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (course_id, title, description, file_path, file_type, file_size, user["id"], content_type, h5p_embed_url, duration_seconds),
    )
    from services.rag_service import index_material_document
    index_material_document(mat_id)

    log_audit(
        user_id=user["id"],
        user_email=user["email"],
        user_role="teacher",
        action="UPLOAD_MATERIAL",
        target_type="material",
        target_id=course_id,
        details={"title": title, "file_type": file_type, "file_size": file_size},
    )
    flash(f"Đã tải lên tài liệu '{title}' thành công!", "success")
    return redirect(url_for("teacher_bp.materials"))


@teacher_bp.route("/assignments")
@login_required
@role_required("teacher")
def assignments():
    user = get_current_user()
    assignments_list = query_db(
        """
        SELECT a.*, c.name as course_name,
               (SELECT COUNT(*) FROM submissions WHERE assignment_id = a.id) as submitted_count,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = a.course_id) as total_students
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        WHERE c.teacher_id = ?
        ORDER BY a.created_at DESC
        """,
        (user["id"],),
    )
    my_courses = query_db("SELECT id, name FROM courses WHERE teacher_id = ?", (user["id"],))
    return render_template("teacher/assignments.html", assignments=assignments_list, courses=my_courses)


@teacher_bp.route("/assignment/create", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def create_assignment():
    user = get_current_user()
    course_id = request.form.get("course_id")
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    due_date = request.form.get("due_date", "").strip()
    max_points, err = parse_bounded_float(request.form.get("max_points", 10.0), "Điểm tối đa", 1.0, 100.0, 10.0)
    allow_late = 1 if request.form.get("allow_late") else 0
    if err:
        return _bad_request(err)

    if not course_id or not title or not due_date:
        return _bad_request("Vui lòng điền các thông tin bài tập bắt buộc.")

    file_path = ""
    file = request.files.get("assignment_file")
    if file and file.filename != "":
        rel_path, _, f_err = save_uploaded_file(file, subdir="assignments", prefix=f"assign_{user['id']}")
        if f_err:
            return _bad_request(f_err)
        file_path = rel_path

    due_date_str = due_date.replace("T", " ") + ":00" if "T" in due_date else due_date
    assign_id = execute_db(
        """
        INSERT INTO assignments (course_id, title, description, file_path, due_date, max_points, allow_late, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (course_id, title, description, file_path, due_date_str, max_points, allow_late, user["id"]),
    )
    enqueue_new_assignment_emails(assign_id)
    flash(f"Tạo bài tập '{title}' thành công!", "success")
    return redirect(url_for("teacher_bp.assignments"))


@teacher_bp.route("/assignment/<int:assignment_id>/submissions")
@login_required
@role_required("teacher")
def assignment_submissions(assignment_id):
    user = get_current_user()
    assignment = query_db(
        """
        SELECT a.*, c.name as course_name, c.teacher_id
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        WHERE a.id = ?
        """,
        (assignment_id,),
        one=True,
    )
    if not assignment:
        abort(404)
    if user["role"] != "admin" and assignment["teacher_id"] != user["id"]:
        return _abort_forbidden_or_json("Bạn không có quyền xem bài nộp của lớp học phần này.")

    submissions_list = query_db(
        """
        SELECT s.*, u.full_name as student_name, st.student_code
        FROM submissions s
        JOIN users u ON s.student_id = u.id
        LEFT JOIN students st ON u.id = st.user_id
        WHERE s.assignment_id = ?
        ORDER BY s.submitted_at DESC
        """,
        (assignment_id,),
    )
    rubric = get_rubric_for_assignment(assignment_id)
    ai_drafts = get_rubric_drafts_for_assignment(assignment_id)
    return render_template(
        "teacher/submissions.html",
        assignment=assignment,
        submissions=submissions_list,
        rubric=rubric,
        ai_drafts=ai_drafts,
    )


@teacher_bp.route("/submission/<int:submission_id>/grade", methods=["POST"])
@login_required
@role_required("teacher")
def grade_submission(submission_id):
    user = get_current_user()
    raw_score = request.form.get("score")
    feedback = request.form.get("feedback", "").strip()
    ok, status, msg, assignment_id = grade_submission_record(user, submission_id, raw_score, feedback)

    if status == 403:
        return _abort_forbidden_or_json(msg)
    if status == 404:
        abort(404)
    if not ok:
        return _bad_request(msg)

    sub_row = query_db(
        "SELECT s.student_id, a.course_id, a.title FROM submissions s JOIN assignments a ON s.assignment_id = a.id WHERE s.id = ?",
        (submission_id,),
        one=True,
    )
    if sub_row:
        enqueue_grade_published_email(
            sub_row["student_id"],
            sub_row["course_id"],
            f"Bài tập '{sub_row['title']}': {raw_score}/10. Nhận xét: {feedback or 'Đã chấm'}",
            item_key=f"sub_{submission_id}",
        )

    flash(msg, "success")
    return redirect(url_for("teacher_bp.assignment_submissions", assignment_id=assignment_id))


@teacher_bp.route("/exams")
@login_required
@role_required("teacher")
def exams():
    user = get_current_user()
    exams_list = query_db(
        """
        SELECT ex.*, c.name as course_name,
               (SELECT COUNT(*) FROM questions WHERE exam_id = ex.id) as question_count,
               (SELECT COUNT(*) FROM exam_results WHERE exam_id = ex.id) as result_count
        FROM exams ex
        JOIN courses c ON ex.course_id = c.id
        WHERE c.teacher_id = ?
        ORDER BY ex.created_at DESC
        """,
        (user["id"],),
    )
    my_courses = query_db("SELECT id, name FROM courses WHERE teacher_id = ?", (user["id"],))
    return render_template("teacher/exams.html", exams=exams_list, courses=my_courses)


@teacher_bp.route("/exam/create", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def create_exam():
    user = get_current_user()
    course_id = request.form.get("course_id")
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    duration_minutes, err = parse_bounded_int(request.form.get("duration_minutes", 45), "Thời lượng (phút)", 1, 300, 45)
    if err:
        return _bad_request(err)

    if not course_id or not title:
        return _bad_request("Vui lòng điền tiêu đề bài kiểm tra và chọn lớp học.")

    start_time = (request.form.get("start_time") or "").strip().replace("T", " ") or None
    end_time = (request.form.get("end_time") or "").strip().replace("T", " ") or None

    exam_id = execute_db(
        """
        INSERT INTO exams (course_id, title, description, duration_minutes, start_time, end_time, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (course_id, title, description, duration_minutes, start_time, end_time, user["id"]),
    )

    log_audit(
        user_id=user["id"],
        user_email=user["email"],
        user_role="teacher",
        action="CREATE_EXAM",
        target_type="exam",
        target_id=exam_id,
        details={"title": title, "duration_minutes": duration_minutes, "course_id": course_id},
    )
    flash(f"Tạo bài kiểm tra '{title}' thành công. Hãy thêm các câu hỏi trắc nghiệm!", "success")
    return redirect(url_for("teacher_bp.exam_questions", exam_id=exam_id))


@teacher_bp.route("/exam/<int:exam_id>/questions")
@login_required
@role_required("teacher")
def exam_questions(exam_id):
    user = get_current_user()
    exam = query_db(
        "SELECT ex.*, c.name as course_name, c.teacher_id FROM exams ex JOIN courses c ON ex.course_id = c.id WHERE ex.id = ?",
        (exam_id,),
        one=True,
    )
    if not exam:
        abort(404)
    if not _ensure_teacher_owns_course(user, exam["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền quản lý đề thi của lớp học phần này.")

    questions = query_db("SELECT * FROM questions WHERE exam_id = ?", (exam_id,))
    formatted_questions = []
    for q in questions:
        q_dict = dict(q)
        q_dict["options"] = json.loads(q["options_json"])
        q_dict["correct_indices"] = json.loads(q["correct_answers_json"])
        formatted_questions.append(q_dict)

    return render_template("teacher/exam_questions.html", exam=exam, questions=formatted_questions)


@teacher_bp.route("/exam/<int:exam_id>/question/add", methods=["POST"])
@login_required
@role_required("teacher")
def add_question(exam_id):
    user = get_current_user()
    exam = query_db("SELECT id, course_id FROM exams WHERE id = ?", (exam_id,), one=True)
    if not exam:
        abort(404)
    if not _ensure_teacher_owns_course(user, exam["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền thêm câu hỏi vào đề thi này.")

    question_text = request.form.get("question_text", "").strip()
    q_type = request.form.get("question_type", "single")
    points, err1 = parse_bounded_float(request.form.get("points", 2.0), "Điểm câu hỏi", 0.1, 100.0, 2.0)
    correct_idx, err2 = parse_bounded_int(request.form.get("correct_option", 0), "Đáp án đúng", 0, 3, 0)
    if err1 or err2 or not question_text:
        return _bad_request(err1 or err2 or "Nội dung câu hỏi không được để trống.")

    options = [
        request.form.get("opt_a", "").strip(),
        request.form.get("opt_b", "").strip(),
        request.form.get("opt_c", "").strip(),
        request.form.get("opt_d", "").strip(),
    ]
    if not any(options):
        return _bad_request("Phải có ít nhất một phương án trả lời.")

    execute_db(
        """
        INSERT INTO questions (exam_id, question_text, question_type, options_json, correct_answers_json, points)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (exam_id, question_text, q_type, json.dumps(options), json.dumps([correct_idx]), points),
    )
    flash("Đã thêm câu hỏi mới thành công!", "success")
    return redirect(url_for("teacher_bp.exam_questions", exam_id=exam_id))


@teacher_bp.route("/grades")
@login_required
@role_required("teacher")
def grades():
    user = get_current_user()
    course_id = request.args.get("course_id", "")
    my_courses = query_db("SELECT id, name, code FROM courses WHERE teacher_id = ?", (user["id"],))

    students_grades = []
    selected_course_info = None
    grade_audits = []

    if course_id:
        if not course_id.isdigit():
            return _bad_request("Mã lớp học phần không hợp lệ.")
        cid = int(course_id)
        if not _ensure_teacher_owns_course(user, cid):
            return _abort_forbidden_or_json("Bạn không có quyền xem sổ điểm của lớp học phần này.")

        selected_course_info = query_db("SELECT * FROM courses WHERE id = ?", (cid,), one=True)
        raw_grades = query_db(
            """
            SELECT u.id as student_id, u.full_name, st.student_code,
                   g.assignment_score, g.quiz_score, g.midterm_score, g.final_score, g.total_score, g.letter_grade
            FROM enrollments e
            JOIN users u ON e.student_id = u.id
            LEFT JOIN students st ON u.id = st.user_id
            LEFT JOIN grades g ON g.course_id = e.course_id AND g.student_id = e.student_id
            WHERE e.course_id = ?
            ORDER BY u.full_name ASC
            """,
            (cid,),
        )
        for sg in raw_grades:
            item = dict(sg)
            item["a1"] = a1_from_parts(item.get("assignment_score"), item.get("quiz_score"))
            item["a2"] = round(float(item["midterm_score"] or 0), 2)
            item["a3"] = round(float(item["final_score"] or 0), 2)
            item["total_score"] = round(item["a1"] * 0.2 + item["a2"] * 0.3 + item["a3"] * 0.5, 2)
            students_grades.append(item)

        grade_audits = query_db(
            """
            SELECT ga.*, u.full_name as student_name, t.full_name as teacher_name
            FROM grade_audit ga
            JOIN users u ON ga.student_id = u.id
            JOIN users t ON ga.teacher_id = t.id
            WHERE ga.course_id = ?
            ORDER BY ga.id DESC LIMIT 20
            """,
            (cid,),
        )

    return render_template(
        "teacher/grades.html",
        courses=my_courses,
        students_grades=students_grades,
        selected_course=course_id,
        selected_course_info=selected_course_info,
        grade_audits=grade_audits,
    )


@teacher_bp.route("/grades/update", methods=["POST"])
@login_required
@role_required("teacher")
def update_grade():
    user = get_current_user()
    cid, err_c = parse_bounded_int(request.form.get("course_id"), "Lớp học phần", 1, 1000000)
    sid, err_s = parse_bounded_int(request.form.get("student_id"), "Sinh viên", 1, 1000000)
    if err_c or err_s:
        return _bad_request(err_c or err_s)

    raw_a1 = request.form.get("a1_score", request.form.get("assignment_score", 0.0))
    raw_a2 = request.form.get("a2_score", request.form.get("midterm_score", 0.0))
    raw_a3 = request.form.get("a3_score", request.form.get("final_score", 0.0))

    ok, status, msg = update_student_grade(user, cid, sid, raw_a1, raw_a2, raw_a3)
    if status == 403:
        return _abort_forbidden_or_json(msg)
    if not ok:
        return _bad_request(msg)

    enqueue_grade_published_email(
        sid,
        cid,
        f"Điểm thành phần đã được cập nhật (A1={raw_a1}, A2={raw_a2}, A3={raw_a3}).",
        item_key=f"course_{cid}",
    )
    flash(msg, "success")
    return redirect(url_for("teacher_bp.grades", course_id=cid))


@teacher_bp.route("/notifications", methods=["GET", "POST"])
@login_required
@role_required("teacher")
def class_notifications():
    user = get_current_user()
    if request.method == "POST":
        course_id = request.form.get("course_id")
        title = request.form.get("title", "").strip()
        content = request.form.get("content", "").strip()

        if not course_id or not title or not content:
            flash("Vui lòng chọn lớp học phần và điền đầy đủ tiêu đề, nội dung.", "danger")
            return redirect(url_for("teacher_bp.class_notifications"))

        course = query_db("SELECT * FROM courses WHERE id = ? AND teacher_id = ?", (course_id, user["id"]), one=True)
        if not course:
            return _abort_forbidden_or_json("Bạn không có quyền gửi thông báo cho lớp học phần này.")

        execute_db(
            "INSERT INTO announcements (sender_id, title, content, target_type, course_id) VALUES (?, ?, ?, 'course', ?)",
            (user["id"], title, content, course["id"]),
        )
        enrolled_students = query_db("SELECT student_id FROM enrollments WHERE course_id = ?", (course["id"],))
        for s in enrolled_students:
            execute_db(
                "INSERT INTO notifications (user_id, title, message, category, link) VALUES (?, ?, ?, 'teacher', ?)",
                (s["student_id"], f"[{course['name']}] {title}", content, f"/student/class/{course['id']}"),
            )
        flash(f"Đã gửi thông báo đến {len(enrolled_students)} sinh viên của lớp học phần {course['name']} thành công!", "success")
        return redirect(url_for("teacher_bp.class_notifications"))

    courses = query_db(
        """
        SELECT c.*, sub.name as subject_name,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE c.teacher_id = ?
        ORDER BY c.id DESC
        """,
        (user["id"],),
    )
    announcements = query_db(
        """
        SELECT a.*, c.name as course_name, c.code as course_code
        FROM announcements a
        JOIN courses c ON a.course_id = c.id
        WHERE a.sender_id = ? AND a.target_type = 'course'
        ORDER BY a.created_at DESC
        """,
        (user["id"],),
    )
    return render_template("teacher/class_notifications.html", courses=courses, announcements=announcements)


@teacher_bp.route("/notification/<int:announcement_id>/delete", methods=["POST"])
@login_required
@role_required("teacher")
def delete_class_notification(announcement_id):
    user = get_current_user()
    execute_db("DELETE FROM announcements WHERE id = ? AND sender_id = ?", (announcement_id, user["id"]))
    flash("Đã xóa bản ghi thông báo lớp học phần.", "info")
    return redirect(url_for("teacher_bp.class_notifications"))


@teacher_bp.route("/analytics")
@login_required
@role_required("teacher")
def learning_analytics():
    user = get_current_user()
    course_id = request.args.get("course_id")
    if course_id and course_id.isdigit() and not _ensure_teacher_owns_course(user, int(course_id)):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")
    analytics_data = get_teacher_learning_analytics(user["id"], course_id=course_id)
    return render_template("teacher/analytics.html", analytics=analytics_data)


@teacher_bp.route("/analytics/interventions/<int:intervention_id>/update", methods=["POST"])
@login_required
@role_required("teacher")
def update_student_intervention(intervention_id):
    user = get_current_user()
    inter = query_db("SELECT id, course_id FROM student_interventions WHERE id = ?", (intervention_id,), one=True)
    if not inter:
        abort(404)
    if not _ensure_teacher_owns_course(user, inter["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền cập nhật can thiệp học vụ của lớp khác.")

    status = request.form.get("status", "in_progress")
    notes = request.form.get("notes", "").strip()
    outcome_accurate = request.form.get("outcome_accurate")
    course_id = request.form.get("course_id") or inter["course_id"]

    update_intervention_status(
        intervention_id,
        status,
        notes=notes,
        teacher_id=user["id"],
        outcome_accurate=outcome_accurate,
    )
    flash("Đã cập nhật trạng thái can thiệp học vụ thành công!", "success")
    return redirect(url_for("teacher_bp.learning_analytics", course_id=course_id))


@teacher_bp.route("/ai-assistant")
@login_required
@role_required("teacher")
def ai_assistant():
    user = get_current_user()
    my_courses = query_db("SELECT c.id, c.name, c.code, c.semester FROM courses c WHERE c.teacher_id = ? ORDER BY c.id DESC", (user["id"],))
    my_exams = query_db(
        """
        SELECT ex.id, ex.title, c.name as course_name
        FROM exams ex
        JOIN courses c ON ex.course_id = c.id
        WHERE c.teacher_id = ?
        ORDER BY ex.id DESC
        """,
        (user["id"],),
    )
    return render_template("teacher/ai_assistant.html", courses=my_courses, exams=my_exams)


@teacher_bp.route("/ai-assistant/generate-quiz", methods=["POST"])
@login_required
@role_required("teacher")
def ai_generate_quiz():
    data = request.get_json(silent=True) or request.form.to_dict()
    topic = (data.get("topic") or "").strip()
    course_name = (data.get("course_name") or "").strip()
    difficulty = data.get("difficulty", "Trung bình")
    num_q, err = parse_bounded_int(data.get("num_questions", 3), "Số câu hỏi", 1, 10, 3)
    if err:
        return jsonify({"success": False, "message": err}), 400
    if not topic:
        return jsonify({"success": False, "message": "Vui lòng nhập chủ đề cần tạo câu hỏi."}), 400

    result = generate_quiz_questions(topic=topic, num_questions=num_q, difficulty=difficulty, course_name=course_name)
    return jsonify(result)


@teacher_bp.route("/ai-assistant/save-question", methods=["POST"])
@login_required
@role_required("teacher")
def ai_save_question():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form.to_dict()
    exam_id, err_e = parse_bounded_int(data.get("exam_id"), "Đề thi", 1, 1000000)
    correct_idx, err_c = parse_bounded_int(data.get("correct_index", 0), "Đáp án đúng", 0, 10, 0)
    points, err_p = parse_bounded_float(data.get("points", 1.0), "Điểm", 0.1, 100.0, 1.0)
    if err_e or err_c or err_p:
        return jsonify({"success": False, "message": err_e or err_c or err_p}), 400

    exam = query_db("SELECT id, course_id FROM exams WHERE id = ?", (exam_id,), one=True)
    if not exam:
        return jsonify({"success": False, "message": "Đề thi không tồn tại."}), 404
    if not _ensure_teacher_owns_course(user, exam["course_id"]):
        return jsonify({"success": False, "message": "Bạn không có quyền thêm câu hỏi vào đề thi này."}), 403

    question_text = (data.get("question") or "").strip()
    options = data.get("options")
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except Exception:
            options = [options]

    if not question_text or not options:
        return jsonify({"success": False, "message": "Thiếu thông tin câu hỏi hoặc đề thi."}), 400

    new_id = save_generated_question_to_exam(
        exam_id=exam_id,
        question_text=question_text,
        options=options,
        correct_index=correct_idx,
        points=points,
    )
    return jsonify({"success": True, "message": "Đã lưu câu hỏi vào đề thi thành công!", "question_id": new_id})


@teacher_bp.route("/ai-assistant/generate-outline", methods=["POST"])
@login_required
@role_required("teacher")
def ai_generate_outline():
    data = request.get_json(silent=True) or request.form.to_dict()
    topic = (data.get("topic") or "").strip()
    course_name = (data.get("course_name") or "").strip()
    if not topic:
        return jsonify({"success": False, "message": "Vui lòng nhập chủ đề bài học."}), 400
    return jsonify(generate_lecture_outline(topic=topic, course_name=course_name))


@teacher_bp.route("/adaptive-learning")
@login_required
@role_required("teacher")
def adaptive_learning():
    user = get_current_user()
    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    if cid and not _ensure_teacher_owns_course(user, cid):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")
    data = get_teacher_adaptive_overview(user["id"], course_id=cid)
    return render_template("teacher/adaptive_learning.html", user=user, data=data)


@teacher_bp.route("/question-bank")
@login_required
@role_required("teacher")
def question_bank():
    user = get_current_user()
    course_id = request.args.get("course_id")
    chapter = request.args.get("chapter")
    difficulty = request.args.get("difficulty")
    tag = request.args.get("tag")
    search = request.args.get("search")

    courses = query_db("SELECT id, code, name FROM courses WHERE teacher_id = ? ORDER BY code ASC", (user["id"],))
    cid = int(course_id) if course_id and course_id.isdigit() else (courses[0]["id"] if courses else None)
    if cid and not _ensure_teacher_owns_course(user, cid):
        return _abort_forbidden_or_json("Bạn không có quyền truy cập ngân hàng câu hỏi của lớp này.")

    if cid:
        seed_default_question_bank_if_empty(cid, user["id"])

    chap_num = int(chapter) if chapter and chapter.isdigit() else None
    questions = get_question_bank(course_id=cid, chapter_num=chap_num, difficulty=difficulty, tag=tag, search=search)
    stats = get_question_bank_stats(course_id=cid)

    return render_template(
        "teacher/question_bank.html",
        user=user,
        courses=courses,
        selected_course_id=cid,
        questions=questions,
        stats=stats,
        current_chapter=chap_num,
        current_difficulty=difficulty,
        current_search=search,
    )


@teacher_bp.route("/question-bank/create", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def create_question_endpoint():
    user = get_current_user()
    course_id, err_c = parse_bounded_int(request.form.get("course_id"), "Lớp học phần", 1, 1000000)
    chapter_num, err_ch = parse_bounded_int(request.form.get("chapter_num", 1), "Chương", 1, 50, 1)
    correct_idx, err_idx = parse_bounded_int(request.form.get("correct_index", 0), "Đáp án đúng", 0, 3, 0)
    points, err_p = parse_bounded_float(request.form.get("points", 1.0), "Điểm", 0.1, 100.0, 1.0)
    if err_c or err_ch or err_idx or err_p:
        return _bad_request(err_c or err_ch or err_idx or err_p)

    question_text = request.form.get("question_text", "").strip()
    options = [
        opt for opt in [
            request.form.get("option_a", "").strip(),
            request.form.get("option_b", "").strip(),
            request.form.get("option_c", "").strip(),
            request.form.get("option_d", "").strip(),
        ] if opt
    ]
    tags = [t.strip() for t in request.form.get("tags", "").split(",") if t.strip()]
    res = create_bank_question(
        course_id=course_id,
        question_text=question_text,
        options=options,
        correct_answers=[correct_idx],
        chapter_num=chapter_num,
        difficulty=request.form.get("difficulty", "MEDIUM"),
        points=points,
        tags=tags,
        explanation=request.form.get("explanation", "").strip(),
        created_by=user["id"],
    )
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("teacher_bp.question_bank", course_id=course_id))


@teacher_bp.route("/question-bank/<int:qid>/delete", methods=["POST"])
@login_required
@role_required("teacher")
def delete_question_endpoint(qid):
    user = get_current_user()
    q = query_db("SELECT id, course_id FROM question_bank WHERE id = ?", (qid,), one=True)
    if not q:
        abort(404)
    if not _ensure_teacher_owns_course(user, q["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền xóa câu hỏi của lớp khác.")
    res = delete_bank_question(qid, user_id=user["id"])
    flash(res.get("message"), "info" if res.get("success") else "danger")
    return redirect(request.referrer or url_for("teacher_bp.question_bank"))


@teacher_bp.route("/question-bank/ai-generate", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def ai_generate_questions_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    course_id, err1 = parse_bounded_int(data.get("course_id"), "Lớp học phần", 1, 1000000)
    chapter_num, err2 = parse_bounded_int(data.get("chapter_num", 1), "Chương", 1, 50, 1)
    count, err3 = parse_bounded_int(data.get("count", 5), "Số lượng", 1, 15, 5)
    if err1 or err2 or err3:
        return jsonify({"success": False, "message": err1 or err2 or err3}), 400

    res = generate_ai_questions(
        course_id=course_id,
        chapter_num=chapter_num,
        count=count,
        difficulty=data.get("difficulty", "MEDIUM"),
        prompt_hint=data.get("prompt_hint", ""),
        teacher_id=user["id"],
    )
    return jsonify(res)


@teacher_bp.route("/question-bank/approve", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def approve_question_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    course_id, err1 = parse_bounded_int(data.get("course_id"), "Lớp học phần", 1, 1000000)
    chapter_num, err2 = parse_bounded_int(data.get("chapter_num", 1), "Chương", 1, 50, 1)
    correct_idx, err3 = parse_bounded_int(data.get("correct_index", 0), "Đáp án đúng", 0, 10, 0)
    if err1 or err2 or err3:
        return jsonify({"success": False, "message": err1 or err2 or err3}), 400

    options = data.get("options", [])
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except Exception:
            options = [options]
    tags = data.get("tags", [])
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:
            tags = [tags]

    res = create_bank_question(
        course_id=course_id,
        question_text=data.get("question", "").strip(),
        options=options,
        correct_answers=[correct_idx],
        chapter_num=chapter_num,
        difficulty=data.get("difficulty", "MEDIUM"),
        points=1.0,
        tags=tags,
        explanation=data.get("explanation", ""),
        created_by=user["id"],
    )
    return jsonify(res)


@teacher_bp.route("/question-bank/<int:course_id>/export-moodle-xml")
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def export_moodle_xml_endpoint(course_id):
    xml_data = export_question_bank_moodle_xml(course_id)
    return Response(
        xml_data,
        mimetype="application/xml",
        headers={"Content-Disposition": f"attachment; filename=course_{course_id}_moodle.xml"},
    )


@teacher_bp.route("/question-bank/<int:course_id>/export-gift")
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def export_gift_endpoint(course_id):
    gift_data = export_question_bank_gift(course_id)
    return Response(
        gift_data,
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=course_{course_id}_gift.txt"},
    )


@teacher_bp.route("/question-bank/import", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def import_question_bank_endpoint():
    user = get_current_user()
    course_id, err = parse_bounded_int(request.form.get("course_id"), "Lớp học phần", 1, 1000000)
    if err:
        return _bad_request(err)
    fmt = request.form.get("format", "gift").strip().lower()
    raw_content = request.form.get("content", "").strip()
    if not raw_content and "import_file" in request.files and request.files["import_file"].filename:
        raw_content = request.files["import_file"].read().decode("utf-8", errors="ignore")
    if fmt == "xml":
        res = import_questions_moodle_xml(course_id, raw_content, user["id"])
    else:
        res = import_questions_gift(course_id, raw_content, user["id"])
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("teacher_bp.question_bank", course_id=course_id))


@teacher_bp.route("/assessment-matrices")
@login_required
@role_required("teacher")
def assessment_matrices():
    user = get_current_user()
    courses = query_db("SELECT id, code, name FROM courses WHERE teacher_id = ? ORDER BY code ASC", (user["id"],))
    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else (courses[0]["id"] if courses else None)
    if cid and not _ensure_teacher_owns_course(user, cid):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")
    matrices = get_assessment_matrices(course_id=cid)
    return render_template("teacher/assessment_matrices.html", user=user, courses=courses, selected_course_id=cid, matrices=matrices)


@teacher_bp.route("/assessment-matrices/create", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def create_assessment_matrix_endpoint():
    user = get_current_user()
    course_id, err = parse_bounded_int(request.form.get("course_id"), "Lớp học phần", 1, 1000000)
    if err:
        return _bad_request(err)

    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    def _cnt(key, dflt):
        val, e = parse_bounded_int(request.form.get(key, dflt), key, 0, 100, dflt)
        return val if not e else dflt

    items = [
        {"chapter_num": 1, "topic_title": "Chương 1: Tổng quan & Cơ sở lý thuyết", "easy_count": _cnt("ch1_easy", 2), "medium_count": _cnt("ch1_medium", 1), "hard_count": _cnt("ch1_hard", 0), "points_per_question": 1.0, "skill_evaluated": "Ghi nhớ & Nhận biết"},
        {"chapter_num": 2, "topic_title": "Chương 2: Kiến trúc & Phương pháp cốt lõi", "easy_count": _cnt("ch2_easy", 1), "medium_count": _cnt("ch2_medium", 2), "hard_count": _cnt("ch2_hard", 1), "points_per_question": 1.0, "skill_evaluated": "Hiểu & Áp dụng"},
        {"chapter_num": 3, "topic_title": "Chương 3: Kỹ thuật nâng cao & Ứng dụng", "easy_count": _cnt("ch3_easy", 0), "medium_count": _cnt("ch3_medium", 1), "hard_count": _cnt("ch3_hard", 2), "points_per_question": 1.0, "skill_evaluated": "Phân tích & Đánh giá"},
    ]
    res = create_assessment_matrix(course_id, title, description, items, user["id"])
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("teacher_bp.assessment_matrices", course_id=course_id))


@teacher_bp.route("/assessment-matrices/<int:mid>/generate-exam", methods=["POST"])
@login_required
@role_required("teacher")
def generate_exam_from_matrix_endpoint(mid):
    user = get_current_user()
    mat = query_db("SELECT id, course_id FROM assessment_matrices WHERE id = ?", (mid,), one=True)
    if not mat:
        abort(404)
    if not _ensure_teacher_owns_course(user, mat["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền sinh đề thi từ ma trận của lớp khác.")

    exam_title = request.form.get("exam_title", "").strip()
    duration, err = parse_bounded_int(request.form.get("duration_minutes", 45), "Thời lượng", 1, 300, 45)
    if err:
        return _bad_request(err)

    res = generate_exam_from_matrix(mid, exam_title, duration_minutes=duration, created_by=user["id"])
    if res.get("success"):
        flash(res.get("message"), "success")
        return redirect(url_for("teacher_bp.exams"))
    flash(res.get("message"), "danger")
    return redirect(url_for("teacher_bp.assessment_matrices"))


@teacher_bp.route("/courses/<int:course_id>/coding-assessments")
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def coding_assessments(course_id):
    user = get_current_user()
    course = query_db("SELECT id, code, name FROM courses WHERE id = ?", (course_id,), one=True)
    if not course:
        abort(404)
    seed_default_coding_problems(course_id, user["id"])
    problems = get_coding_problems(course_id=course_id)
    return render_template("teacher/coding_assessments.html", user=user, course=course, problems=problems)


@teacher_bp.route("/courses/<int:course_id>/coding-assessments/create", methods=["POST"])
@login_required
@role_required("teacher")
@require_course_teacher("course_id")
def create_coding_problem_endpoint(course_id):
    user = get_current_user()
    time_limit, err = parse_bounded_float(request.form.get("time_limit_seconds", 2.0), "Giới hạn thời gian", 0.5, 30.0, 2.0)
    if err:
        return _bad_request(err)

    test_cases = []
    if request.form.get("input_1", "").strip() and request.form.get("output_1", "").strip():
        test_cases.append({"input_data": request.form.get("input_1", "").strip(), "expected_output": request.form.get("output_1", "").strip(), "is_hidden": 0})
    if request.form.get("input_2", "").strip() and request.form.get("output_2", "").strip():
        test_cases.append({"input_data": request.form.get("input_2", "").strip(), "expected_output": request.form.get("output_2", "").strip(), "is_hidden": 1})

    res = create_coding_problem(
        course_id=course_id,
        title=request.form.get("title", "").strip(),
        description=request.form.get("description", "").strip(),
        difficulty=request.form.get("difficulty", "EASY"),
        language=request.form.get("language", "python"),
        starter_code=request.form.get("starter_code", ""),
        time_limit_seconds=time_limit,
        test_cases=test_cases,
        created_by=user["id"],
    )
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("teacher_bp.coding_assessments", course_id=course_id))


@teacher_bp.route("/assignments/<int:assignment_id>/rubric")
@login_required
@role_required("teacher")
def rubric_view(assignment_id):
    user = get_current_user()
    assignment = query_db(
        """
        SELECT a.*, c.name as course_name, c.code as course_code, c.teacher_id
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        WHERE a.id = ?
        """,
        (assignment_id,),
        one=True,
    )
    if not assignment:
        abort(404)
    if not _ensure_teacher_owns_course(user, assignment["course_id"]):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần của bài tập này.")

    rubric = get_rubric_for_assignment(assignment_id)
    return render_template("teacher/rubric_config.html", user=user, assignment=assignment, rubric=rubric)


@teacher_bp.route("/assignments/<int:assignment_id>/rubric/save", methods=["POST"])
@login_required
@role_required("teacher")
def save_rubric_endpoint(assignment_id):
    user = get_current_user()
    assignment = query_db("SELECT id, course_id FROM assignments WHERE id = ?", (assignment_id,), one=True)
    if not assignment:
        abort(404)
    if not _ensure_teacher_owns_course(user, assignment["course_id"]):
        return _abort_forbidden_or_json("Bạn không có quyền sửa Rubric của lớp khác.")

    title = request.form.get("title", "Rubric Tiêu chuẩn").strip()
    description = request.form.get("description", "").strip()
    crit_names = request.form.getlist("criterion_name[]")
    weights = request.form.getlist("weight_pct[]")
    max_pts = request.form.getlist("max_points[]")

    criteria_list = []
    for i in range(len(crit_names)):
        if crit_names[i].strip():
            w, err_w = parse_bounded_float(weights[i] if i < len(weights) else 25.0, "Trọng số", 1.0, 100.0, 25.0)
            mp, err_m = parse_bounded_float(max_pts[i] if i < len(max_pts) else 10.0, "Điểm tối đa", 1.0, 100.0, 10.0)
            if err_w or err_m:
                return _bad_request(err_w or err_m)
            criteria_list.append({"criterion_name": crit_names[i].strip(), "weight_pct": w, "max_points": mp, "description": "Đánh giá mức độ hoàn thiện tiêu chí"})

    if not criteria_list:
        criteria_list = [
            {"criterion_name": "Nội dung & Tính chính xác", "weight_pct": 40.0, "max_points": 10.0},
            {"criterion_name": "Cấu trúc & Trình bày", "weight_pct": 30.0, "max_points": 10.0},
            {"criterion_name": "Tính sáng tạo & Kỹ năng giải quyết vấn đề", "weight_pct": 30.0, "max_points": 10.0},
        ]

    res = create_rubric(assignment_id, title, description, criteria_list, user["id"])
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("teacher_bp.rubric_view", assignment_id=assignment_id))


@teacher_bp.route("/submissions/<int:submission_id>/rubric-grade", methods=["POST"])
@login_required
@role_required("teacher")
def rubric_grade_endpoint(submission_id):
    user = get_current_user()
    sub = query_db(
        """
        SELECT s.*, a.course_id, c.teacher_id
        FROM submissions s
        JOIN assignments a ON s.assignment_id = a.id
        JOIN courses c ON a.course_id = c.id
        WHERE s.id = ?
        """,
        (submission_id,),
        one=True,
    )
    if not sub:
        return jsonify({"success": False, "message": "Bài nộp không tồn tại."}), 404
    if not _ensure_teacher_owns_course(user, sub["course_id"]):
        return jsonify({"success": False, "message": "Bạn không có quyền chấm bài của lớp khác."}), 403

    data = request.get_json(silent=True) or request.form
    rubric_id, err = parse_bounded_int(data.get("rubric_id"), "Rubric", 1, 1000000)
    if err:
        return jsonify({"success": False, "message": err}), 400

    evaluations = data.get("evaluations", [])
    if isinstance(evaluations, str):
        try:
            evaluations = json.loads(evaluations)
        except Exception:
            evaluations = []

    old_score = sub["score"]
    res = grade_with_rubric(rubric_id, submission_id, evaluations, user["id"])
    if res.get("success"):
        record_grade_audit(
            course_id=sub["course_id"],
            student_id=sub["student_id"],
            teacher_id=user["id"],
            action="RUBRIC_GRADE",
            old_values={"submission_id": submission_id, "score": old_score},
            new_values={"submission_id": submission_id, "score": res.get("final_score")},
            old_total=old_score,
            new_total=res.get("final_score"),
            note=f"Rubric #{rubric_id}",
        )
    return jsonify(res)


@teacher_bp.route("/competencies")
@login_required
@role_required("teacher")
def teacher_competencies():
    user = get_current_user()
    courses = query_db("SELECT id, code, name FROM courses WHERE teacher_id = ? ORDER BY code ASC", (user["id"],))
    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else (courses[0]["id"] if courses else None)
    if cid and not _ensure_teacher_owns_course(user, cid):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")

    competencies = get_all_competencies()
    students = []
    if cid:
        students = query_db(
            """
            SELECT u.id, u.full_name, u.email, st.student_code
            FROM enrollments e
            JOIN users u ON e.student_id = u.id
            LEFT JOIN students st ON u.id = st.user_id
            WHERE e.course_id = ?
            ORDER BY u.full_name ASC
            """,
            (cid,),
        )

    return render_template(
        "teacher/competency_verification.html",
        user=user,
        courses=courses,
        selected_course_id=cid,
        competencies=competencies,
        students=students,
    )


@teacher_bp.route("/competencies/verify", methods=["POST"])
@login_required
@role_required("teacher")
def verify_competency_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    student_id, err_s = parse_bounded_int(data.get("student_id"), "Sinh viên", 1, 1000000)
    competency_id, err_c = parse_bounded_int(data.get("competency_id"), "Năng lực", 1, 1000000)
    level, err_l = parse_bounded_int(data.get("level", 3), "Cấp độ", 1, 5, 3)
    if err_s or err_c or err_l:
        return jsonify({"success": False, "message": err_s or err_c or err_l}), 400

    if user["role"] != "admin":
        teaches_student = query_db(
            """
            SELECT e.id FROM enrollments e
            JOIN courses c ON e.course_id = c.id
            WHERE e.student_id = ? AND c.teacher_id = ?
            """,
            (student_id, user["id"]),
            one=True,
        )
        if not teaches_student:
            return jsonify({"success": False, "message": "Sinh viên này không thuộc lớp học phần bạn giảng dạy."}), 403

    res = update_or_verify_student_competency(
        student_id=student_id,
        competency_id=competency_id,
        level=level,
        status=data.get("status", "ACHIEVED"),
        evidence_text=data.get("evidence", "Giảng viên xác thực qua kết quả đồ án và bài kiểm tra trên lớp."),
        verified_by=user["id"],
    )
    return jsonify(res)


@teacher_bp.route("/rubric-drafts/generate", methods=["POST"])
@login_required
@role_required("teacher")
def generate_ai_rubric_draft_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    rubric_id, err_r = parse_bounded_int(data.get("rubric_id"), "Rubric", 1, 1000000)
    submission_id, err_s = parse_bounded_int(data.get("submission_id"), "Bài nộp", 1, 1000000)
    if err_r or err_s:
        if request.is_json:
            return jsonify({"success": False, "message": err_r or err_s}), 400
        return _bad_request(err_r or err_s)

    res = generate_ai_rubric_draft(rubric_id, submission_id, user["id"])
    status_code = res.get("status_code", 200 if res.get("success") else 400)
    if request.is_json:
        return jsonify(res), status_code
    if status_code == 403:
        return _abort_forbidden_or_json(res.get("message", "Không có quyền."))
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(request.referrer or url_for("teacher_bp.assignments"))


@teacher_bp.route("/rubric-drafts/<int:draft_id>/approve", methods=["POST"])
@login_required
@role_required("teacher")
def approve_ai_rubric_draft_endpoint(draft_id):
    user = get_current_user()
    data = request.get_json(silent=True) or {}
    overrides = data.get("scores")
    res = approve_ai_rubric_draft(draft_id, user["id"], overridden_scores=overrides)
    status_code = res.get("status_code", 200 if res.get("success") else 400)
    if request.is_json:
        return jsonify(res), status_code
    if status_code == 403:
        return _abort_forbidden_or_json(res.get("message", "Không có quyền."))
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(request.referrer or url_for("teacher_bp.assignments"))


@teacher_bp.route("/rubric-drafts/<int:draft_id>/reject", methods=["POST"])
@login_required
@role_required("teacher")
def reject_ai_rubric_draft_endpoint(draft_id):
    user = get_current_user()
    res = reject_ai_rubric_draft(draft_id, user["id"])
    status_code = res.get("status_code", 200 if res.get("success") else 400)
    if request.is_json:
        return jsonify(res), status_code
    if status_code == 403:
        return _abort_forbidden_or_json(res.get("message", "Không có quyền."))
    flash(res.get("message"), "info")
    return redirect(request.referrer or url_for("teacher_bp.assignments"))


@teacher_bp.route("/courses/<int:course_id>/engagement")
@login_required
@role_required("teacher")
def course_engagement_view(course_id):
    user = get_current_user()
    if not _ensure_teacher_owns_course(user, course_id):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")
    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if not course:
        abort(404)
    from services.interactive_learning_service import get_course_engagement_report

    report = get_course_engagement_report(course_id)
    return render_template("teacher/engagement.html", user=user, course=course, report=report)


@teacher_bp.route("/courses/<int:course_id>/live-sessions/create", methods=["POST"])
@login_required
@role_required("teacher")
def create_live_session_endpoint(course_id):
    user = get_current_user()
    if not _ensure_teacher_owns_course(user, course_id):
        return _abort_forbidden_or_json("Bạn không phụ trách lớp học phần này.")
    title = request.form.get("title", "").strip()
    provider = request.form.get("provider", "jitsi")
    scheduled_at = request.form.get("scheduled_at", "").strip()
    duration, err_d = parse_bounded_int(request.form.get("duration_minutes", 90), "Thời lượng", 15, 360, 90)
    if err_d or not title or not scheduled_at:
        return _bad_request(err_d or "Vui lòng nhập tiêu đề và thời gian buổi học trực tuyến.")
    from services.interactive_learning_service import create_live_session

    res = create_live_session(course_id, title, provider, scheduled_at, duration, user["id"])
    flash(res["message"], "success")
    return redirect(url_for("teacher_bp.course_engagement_view", course_id=course_id))
