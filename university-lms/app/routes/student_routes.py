import json
from datetime import datetime
from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from auth import get_current_user, login_required, role_required
from database import execute_db, query_db
from forms import parse_bounded_float, parse_bounded_int
from services.activity_service import track_activity
from services.adaptive_service import compute_student_learning_path, get_student_courses, update_topic_progress
from services.ai_gateway import call_ai
from services.auth_service import is_student_enrolled
from services.exam_service import start_or_resume_exam, submit_exam_attempt
from services.file_service import save_uploaded_file
from services.online_coding_service import get_coding_problem_detail, get_student_coding_submissions, seed_default_coding_problems, submit_coding_solution
from services.portfolio_competency_service import (
    add_portfolio_item,
    check_and_auto_award_badges,
    delete_portfolio_item,
    get_all_badges,
    get_or_create_student_portfolio,
    get_student_badges,
    get_student_competency_profile,
    update_portfolio_profile,
)
from services.rag_service import query_rag_learning_assistant
from services.smart_assessment_service import (
    get_adaptive_practice_report,
    get_submission_history,
    record_submission_version,
    seed_default_question_bank_if_empty,
    start_adaptive_practice,
    submit_adaptive_practice_answer,
)
from services.spaced_repetition_service import (
    create_flashcard,
    create_student_note,
    delete_flashcard,
    delete_student_note,
    generate_flashcards_with_ai,
    get_flashcard_stats,
    get_student_flashcards,
    get_student_notes,
    get_study_session_stats,
    process_flashcard_review,
    record_study_session,
)

student_bp = Blueprint("student_bp", __name__, url_prefix="/student")


def score10_to_gpa4(score):
    if score is None:
        return 0.0
    s = float(score)
    if s >= 9.0:
        return 4.0
    if s >= 8.5:
        return 3.7
    if s >= 8.0:
        return 3.5
    if s >= 7.0:
        return 3.0
    if s >= 6.5:
        return 2.5
    if s >= 5.5:
        return 2.0
    if s >= 4.0:
        return 1.0
    return 0.0


def classify_gpa4(gpa):
    if gpa >= 3.6:
        return "Xuất sắc"
    if gpa >= 3.2:
        return "Giỏi"
    if gpa >= 2.5:
        return "Khá"
    if gpa >= 2.0:
        return "Trung bình"
    return "Yếu"


def compute_gpa4(grade_rows):
    total_credits = 0
    weighted = 0.0
    for row in grade_rows or []:
        credits = row["credits"] or 0
        total_credits += credits
        weighted += score10_to_gpa4(row["total_score"]) * credits
    if total_credits <= 0:
        return 0.0
    return round(weighted / total_credits, 2)


def grade_components(row):
    """A1 chuyên cần (bài tập + kiểm tra, thang 10); A2 giữa kỳ; A3 cuối kỳ."""
    assignment = float(row["assignment_score"] or 0)
    quiz = float(row["quiz_score"] or 0)
    a1 = round(assignment, 2) if (quiz == 0 or assignment == quiz) else round((assignment + quiz) / 2.0, 2)
    a2 = round(float(row["midterm_score"] or 0), 2)
    a3 = round(float(row["final_score"] or 0), 2)
    return a1, a2, a3


def compute_total10(a1, a2, a3):
    return round(float(a1) * 0.2 + float(a2) * 0.3 + float(a3) * 0.5, 2)


def _is_past_due(due_date_str):
    if not due_date_str:
        return False
    txt = str(due_date_str).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(txt[:19], fmt)
            return datetime.now() > dt
        except ValueError:
            continue
    return False


@student_bp.route("/dashboard")
@login_required
@role_required("student")
def dashboard():
    user = get_current_user()
    user_id = user["id"]

    student_info = query_db(
        """
        SELECT s.*, c.name as class_name, m.name as major_name, d.name as dept_name
        FROM students s
        LEFT JOIN student_classes c ON s.student_class_id = c.id
        LEFT JOIN majors m ON s.major_id = m.id
        LEFT JOIN departments d ON s.department_id = d.id
        WHERE s.user_id = ?
        """,
        (user_id,),
        one=True,
    )

    classes_count = query_db("SELECT COUNT(*) as count FROM enrollments WHERE student_id = ? AND status = 'active'", (user_id,), one=True)["count"]
    materials_count = query_db(
        "SELECT COUNT(m.id) as count FROM materials m JOIN enrollments e ON m.course_id = e.course_id WHERE e.student_id = ?",
        (user_id,),
        one=True,
    )["count"]
    assignments_count = query_db(
        "SELECT COUNT(a.id) as count FROM assignments a JOIN enrollments e ON a.course_id = e.course_id WHERE e.student_id = ?",
        (user_id,),
        one=True,
    )["count"]
    exams_count = query_db(
        "SELECT COUNT(ex.id) as count FROM exams ex JOIN enrollments e ON ex.course_id = e.course_id WHERE e.student_id = ?",
        (user_id,),
        one=True,
    )["count"]

    grade_rows = query_db(
        """
        SELECT g.total_score, g.assignment_score, g.quiz_score, g.midterm_score, g.final_score, sub.credits
        FROM grades g
        JOIN courses c ON g.course_id = c.id
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE g.student_id = ?
        """,
        (user_id,),
    )
    recomputed = []
    for r in grade_rows:
        item = dict(r)
        a1, a2, a3 = grade_components(item)
        item["total_score"] = compute_total10(a1, a2, a3)
        recomputed.append(item)
    avg_grade = compute_gpa4(recomputed)
    gpa_classification = classify_gpa4(avg_grade)

    submitted_count = query_db("SELECT COUNT(*) as count FROM submissions WHERE student_id = ?", (user_id,), one=True)["count"]
    progress_pct = round((submitted_count / assignments_count * 100), 1) if assignments_count > 0 else 0

    upcoming_assignments = query_db(
        """
        SELECT a.*, c.name as course_name, s.score, s.submitted_at
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        JOIN enrollments e ON a.course_id = e.course_id
        LEFT JOIN submissions s ON a.id = s.assignment_id AND s.student_id = e.student_id
        WHERE e.student_id = ?
        ORDER BY a.due_date ASC LIMIT 5
        """,
        (user_id,),
    )
    recent_notifs = query_db("SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT 5", (user_id,))
    recent_classes = query_db(
        """
        SELECT c.*, u.full_name as teacher_name, sub.name as subject_name,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN enrollments e ON c.id = e.course_id
        JOIN users u ON c.teacher_id = u.id
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE e.student_id = ?
        LIMIT 4
        """,
        (user_id,),
    )

    return render_template(
        "student/dashboard.html",
        user=user,
        student_info=student_info,
        classes_count=classes_count,
        materials_count=materials_count,
        assignments_count=assignments_count,
        exams_count=exams_count,
        avg_grade=avg_grade,
        gpa_classification=gpa_classification,
        progress_pct=progress_pct,
        upcoming_assignments=upcoming_assignments,
        recent_notifs=recent_notifs,
        recent_classes=recent_classes,
    )


@student_bp.route("/classes")
@login_required
@role_required("student")
def classes():
    user = get_current_user()
    search = request.args.get("search", "").strip()
    subject_id = request.args.get("subject_id", "")

    query = """
        SELECT c.*, u.full_name as teacher_name, sub.name as subject_name, sub.credits,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN enrollments e ON c.id = e.course_id
        JOIN users u ON c.teacher_id = u.id
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE e.student_id = ?
    """
    params = [user["id"]]
    if search:
        query += " AND (c.name LIKE ? OR c.code LIKE ? OR sub.name LIKE ?)"
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    if subject_id and subject_id.isdigit():
        query += " AND c.subject_id = ?"
        params.append(int(subject_id))

    query += " ORDER BY c.id DESC"
    return render_template(
        "student/classes.html",
        courses=query_db(query, params),
        subjects=query_db("SELECT * FROM subjects ORDER BY name ASC"),
        search=search,
        selected_subject=subject_id,
    )


@student_bp.route("/class/<int:course_id>")
@login_required
@role_required("student")
def class_detail(course_id):
    user = get_current_user()
    if not is_student_enrolled(user["id"], course_id):
        flash("Bạn chưa đăng ký tham gia lớp học này.", "danger")
        return abort(403)

    track_activity(user["id"], course_id=course_id, event_type="VIEW_COURSE")

    course = query_db(
        """
        SELECT c.*, u.full_name as teacher_name, u.email as teacher_email, u.phone as teacher_phone,
               sub.name as subject_name, sub.code as subject_code, sub.credits, sub.description as subject_desc
        FROM courses c
        JOIN users u ON c.teacher_id = u.id
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE c.id = ?
        """,
        (course_id,),
        one=True,
    )
    materials = query_db("SELECT m.*, u.full_name as uploader FROM materials m JOIN users u ON m.uploaded_by = u.id WHERE m.course_id = ? ORDER BY m.created_at DESC", (course_id,))
    assignments = query_db(
        """
        SELECT a.*, s.submitted_at, s.score
        FROM assignments a
        LEFT JOIN submissions s ON a.id = s.assignment_id AND s.student_id = ?
        WHERE a.course_id = ?
        ORDER BY a.due_date ASC
        """,
        (user["id"], course_id),
    )
    exams = query_db(
        """
        SELECT ex.*, er.score as my_score, er.submitted_at as exam_submitted_at
        FROM exams ex
        LEFT JOIN exam_results er ON ex.id = er.exam_id AND er.student_id = ?
        WHERE ex.course_id = ?
        ORDER BY ex.created_at DESC
        """,
        (user["id"], course_id),
    )
    members = query_db(
        """
        SELECT u.full_name, u.email, u.avatar, st.student_code
        FROM enrollments e
        JOIN users u ON e.student_id = u.id
        LEFT JOIN students st ON u.id = st.user_id
        WHERE e.course_id = ?
        ORDER BY u.full_name ASC
        """,
        (course_id,),
    )
    return render_template("student/class_detail.html", course=course, materials=materials, assignments=assignments, exams=exams, members=members)


@student_bp.route("/materials")
@login_required
@role_required("student")
def materials():
    user = get_current_user()
    search = request.args.get("search", "").strip()
    course_id = request.args.get("course_id", "")
    file_type = request.args.get("file_type", "")

    query = """
        SELECT m.*, c.name as course_name, u.full_name as uploader_name,
               COALESCE(mp.progress_pct, 0) as progress_pct,
               COALESCE(mp.completed, 0) as completed
        FROM materials m
        JOIN courses c ON m.course_id = c.id
        JOIN enrollments e ON c.id = e.course_id
        JOIN users u ON m.uploaded_by = u.id
        LEFT JOIN material_progress mp ON mp.material_id = m.id AND mp.student_id = e.student_id
        WHERE e.student_id = ?
    """
    params = [user["id"]]
    if search:
        query += " AND (m.title LIKE ? OR m.description LIKE ?)"
        params.extend([f"%{search}%", f"%{search}%"])
    if course_id and course_id.isdigit():
        query += " AND m.course_id = ?"
        params.append(int(course_id))
    if file_type:
        query += " AND m.file_type = ?"
        params.append(file_type)

    query += " ORDER BY m.created_at DESC"
    enrolled_courses = query_db("SELECT c.id, c.name FROM courses c JOIN enrollments e ON c.id = e.course_id WHERE e.student_id = ?", (user["id"],))
    return render_template(
        "student/materials.html",
        materials=query_db(query, params),
        courses=enrolled_courses,
        search=search,
        selected_course=course_id,
        selected_type=file_type,
    )


@student_bp.route("/assignments")
@login_required
@role_required("student")
def assignments():
    user = get_current_user()
    search = request.args.get("search", "").strip()
    course_id = request.args.get("course_id", "")
    status = request.args.get("status", "")

    query = """
        SELECT a.*, c.name as course_name, s.file_path as sub_file, s.submitted_at, s.score, s.feedback
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        JOIN enrollments e ON c.id = e.course_id
        LEFT JOIN submissions s ON a.id = s.assignment_id AND s.student_id = ?
        WHERE e.student_id = ?
    """
    params = [user["id"], user["id"]]
    if search:
        query += " AND (a.title LIKE ? OR a.description LIKE ?)"
        params.extend([f"%{search}%", f"%{search}%"])
    if course_id and course_id.isdigit():
        query += " AND a.course_id = ?"
        params.append(int(course_id))

    query += " ORDER BY a.due_date ASC"
    all_assignments = query_db(query, params)

    filtered_assignments = []
    for item in all_assignments:
        item_status = "Đã chấm" if item["score"] is not None else ("Đã nộp" if item["submitted_at"] is not None else "Chưa làm")
        if not status or status == item_status:
            filtered_assignments.append(item)

    enrolled_courses = query_db("SELECT c.id, c.name FROM courses c JOIN enrollments e ON c.id = e.course_id WHERE e.student_id = ?", (user["id"],))
    return render_template(
        "student/assignments.html",
        assignments=filtered_assignments,
        courses=enrolled_courses,
        search=search,
        selected_course=course_id,
        selected_status=status,
    )


@student_bp.route("/assignment/<int:assignment_id>")
@login_required
@role_required("student")
def assignment_detail(assignment_id):
    user = get_current_user()
    assignment = query_db(
        """
        SELECT a.*, c.name as course_name, u.full_name as teacher_name
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        JOIN users u ON a.created_by = u.id
        WHERE a.id = ?
        """,
        (assignment_id,),
        one=True,
    )
    if not assignment:
        abort(404)
    if not is_student_enrolled(user["id"], assignment["course_id"]):
        abort(403)

    submission = query_db("SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ?", (assignment_id, user["id"]), one=True)
    history = get_submission_history(assignment_id, user["id"])
    past_due = _is_past_due(assignment["due_date"])
    return render_template(
        "student/assignment_detail.html",
        assignment=assignment,
        submission=submission,
        history=history,
        past_due=past_due,
    )


@student_bp.route("/assignment/<int:assignment_id>/submit", methods=["POST"])
@login_required
@role_required("student")
def submit_assignment(assignment_id):
    user = get_current_user()
    assignment = query_db("SELECT * FROM assignments WHERE id = ?", (assignment_id,), one=True)
    if not assignment:
        abort(404)
    if not is_student_enrolled(user["id"], assignment["course_id"]):
        abort(403)

    notes = request.form.get("notes", "").strip()
    file = request.files.get("submission_file")

    # 1. File validation FIRST so malicious uploads (.html/.js/.exe) are strictly rejected immediately
    new_file_path = None
    if file and file.filename != "":
        rel_path, _, err = save_uploaded_file(file, subdir="submissions", prefix=f"sub_{user['id']}_{assignment_id}")
        if err:
            flash(err, "danger")
            return err, 400
        new_file_path = rel_path

    # 2. Enforce due_date / late submission rule
    past_due = _is_past_due(assignment["due_date"])
    allow_late = bool(assignment["allow_late"]) if "allow_late" in assignment.keys() else False
    if past_due and not allow_late:
        msg = f"Đã quá hạn nộp bài ({assignment['due_date']}). Hệ thống không tiếp nhận bài nộp muộn."
        flash(msg, "danger")
        return msg, 403

    existing = query_db("SELECT * FROM submissions WHERE assignment_id = ? AND student_id = ?", (assignment_id, user["id"]), one=True)
    file_path = new_file_path if new_file_path is not None else (existing["file_path"] if existing else "")
    is_late_flag = 1 if past_due else 0

    if existing:
        execute_db(
            """
            UPDATE submissions
            SET file_path = ?, notes = ?, is_late = ?, submitted_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (file_path, notes, is_late_flag, existing["id"]),
        )
        flash("Cập nhật bài nộp thành công!" + (" (Nộp muộn)" if is_late_flag else ""), "warning" if is_late_flag else "success")
    else:
        execute_db(
            """
            INSERT INTO submissions (assignment_id, student_id, file_path, notes, is_late)
            VALUES (?, ?, ?, ?, ?)
            """,
            (assignment_id, user["id"], file_path, notes, is_late_flag),
        )
        flash("Nộp bài tập thành công!" + (" (Nộp muộn)" if is_late_flag else ""), "warning" if is_late_flag else "success")

    # Save version snapshot automatically in process_submissions_history
    record_submission_version(
        assignment_id,
        user["id"],
        file_path=file_path,
        notes=notes,
        stage_name="Nộp muộn" if is_late_flag else "Nộp bài chính thức",
    )
    track_activity(user["id"], course_id=assignment["course_id"], event_type="SUBMIT_ASSIGNMENT", reference_id=assignment_id)
    return redirect(url_for("student_bp.assignment_detail", assignment_id=assignment_id))


@student_bp.route("/exams")
@login_required
@role_required("student")
def exams():
    user = get_current_user()
    exams_list = query_db(
        """
        SELECT ex.*, c.name as course_name, er.score as student_score, er.submitted_at as exam_submitted_at,
               (SELECT COUNT(*) FROM questions WHERE exam_id = ex.id) as question_count
        FROM exams ex
        JOIN courses c ON ex.course_id = c.id
        JOIN enrollments e ON c.id = e.course_id
        LEFT JOIN exam_results er ON ex.id = er.exam_id AND er.student_id = ?
        WHERE e.student_id = ?
        ORDER BY ex.created_at DESC
        """,
        (user["id"], user["id"]),
    )
    return render_template("student/exams.html", exams=exams_list)


@student_bp.route("/exam/<int:exam_id>/take")
@login_required
@role_required("student")
def take_exam(exam_id):
    user = get_current_user()
    state, payload = start_or_resume_exam(exam_id, user)
    if state == "ALREADY_SUBMITTED":
        flash("Bạn đã hoàn thành bài kiểm tra này trước đó.", "info")
        return redirect(url_for("student_bp.exam_result", exam_id=exam_id))
    if state == "NOT_FOUND":
        abort(404)
    if state == "FORBIDDEN":
        flash(payload["message"], "danger")
        abort(403)
    if state in ("WINDOW_CLOSED", "EXPIRED"):
        flash(payload["message"], "danger")
        return payload["message"], 403

    return render_template(
        "student/take_exam.html",
        exam=payload["exam"],
        questions=payload["questions"],
        remaining_seconds=payload["remaining_seconds"],
    )


@student_bp.route("/exam/<int:exam_id>/submit", methods=["POST"])
@login_required
@role_required("student")
def submit_exam(exam_id):
    user = get_current_user()
    state, status, msg = submit_exam_attempt(exam_id, user, request.form)
    if state == "NOT_FOUND":
        abort(404)
    if state in ("FORBIDDEN", "EXPIRED"):
        flash(msg, "danger")
        return msg, 403
    if state == "NO_ATTEMPT":
        flash(msg, "danger")
        return msg, 400
    if state == "ALREADY_SUBMITTED":
        return redirect(url_for("student_bp.exam_result", exam_id=exam_id))

    flash(msg, "success")
    return redirect(url_for("student_bp.exam_result", exam_id=exam_id))


@student_bp.route("/exam/<int:exam_id>/result")
@login_required
@role_required("student")
def exam_result(exam_id):
    user = get_current_user()
    exam = query_db("SELECT ex.*, c.name as course_name FROM exams ex JOIN courses c ON ex.course_id = c.id WHERE ex.id = ?", (exam_id,), one=True)
    if not exam:
        abort(404)
    if not is_student_enrolled(user["id"], exam["course_id"]):
        abort(403)

    result = query_db("SELECT * FROM exam_results WHERE exam_id = ? AND student_id = ?", (exam_id, user["id"]), one=True)
    if not result:
        flash("Chưa tìm thấy kết quả làm bài.", "danger")
        return redirect(url_for("student_bp.exams"))

    questions = query_db("SELECT * FROM questions WHERE exam_id = ?", (exam_id,))
    answers_given = json.loads(result["answers_json"]) if result["answers_json"] else {}
    formatted_questions = []
    for q in questions:
        q_dict = dict(q)
        q_dict["options"] = json.loads(q["options_json"])
        q_dict["correct_indices"] = json.loads(q["correct_answers_json"])
        q_dict["student_selected"] = answers_given.get(str(q["id"]), [])
        formatted_questions.append(q_dict)

    return render_template("student/exam_result.html", exam=exam, result=result, questions=formatted_questions)


@student_bp.route("/academic-results")
@login_required
@role_required("student")
def academic_results():
    user = get_current_user()
    track_activity(user["id"], event_type="VIEW_RESULTS")

    grades_list = query_db(
        """
        SELECT g.*, c.name as course_name, c.code as course_code, c.semester, c.academic_year, sub.credits
        FROM grades g
        JOIN courses c ON g.course_id = c.id
        JOIN subjects sub ON c.subject_id = sub.id
        WHERE g.student_id = ?
        """,
        (user["id"],),
    )
    latest_term = query_db(
        """
        SELECT c.semester, c.academic_year
        FROM grades g
        JOIN courses c ON g.course_id = c.id
        WHERE g.student_id = ?
        ORDER BY c.academic_year DESC, c.semester DESC LIMIT 1
        """,
        (user["id"],),
        one=True,
    )
    current_semester_label = latest_term["semester"] if latest_term else ""

    formatted_grades = []
    for g in grades_list:
        item = dict(g)
        item["a1"], item["a2"], item["a3"] = grade_components(item)
        item["total_score"] = compute_total10(item["a1"], item["a2"], item["a3"])
        formatted_grades.append(item)

    semester_formatted = (
        [g for g in formatted_grades if g["semester"] == latest_term["semester"] and g["academic_year"] == latest_term["academic_year"]]
        if latest_term
        else formatted_grades
    )
    avg_score = round(sum((g["total_score"] or 0) for g in semester_formatted) / len(semester_formatted), 2) if semester_formatted else 0.0
    gpa4 = compute_gpa4(formatted_grades)
    total_courses = len(formatted_grades)
    completed_courses = len([g for g in formatted_grades if g["total_score"] >= 5.0])
    classification = classify_gpa4(gpa4)

    return render_template(
        "student/academic_results.html",
        grades=formatted_grades,
        avg_score=avg_score,
        gpa4=gpa4,
        current_semester_label=current_semester_label,
        total_courses=total_courses,
        completed_courses=completed_courses,
        classification=classification,
    )


@student_bp.route("/ai-assistant")
@login_required
@role_required("student")
def ai_assistant():
    user = get_current_user()
    conv_id = request.args.get("c", type=int)
    conversations = query_db("SELECT * FROM ai_conversations WHERE user_id = ? ORDER BY updated_at DESC", (user["id"],))
    active_conv = query_db("SELECT * FROM ai_conversations WHERE id = ? AND user_id = ?", (conv_id, user["id"]), one=True) if conv_id else (conversations[0] if conversations else None)

    messages = []
    if active_conv:
        for m in query_db("SELECT * FROM ai_messages WHERE conversation_id = ? ORDER BY id ASC", (active_conv["id"],)):
            d = dict(m)
            d["sources"] = json.loads(d["sources_json"]) if d["sources_json"] else []
            messages.append(d)

    enrolled_courses = query_db("SELECT c.id, c.name, c.code FROM enrollments e JOIN courses c ON e.course_id = c.id WHERE e.student_id = ? ORDER BY c.name", (user["id"],))
    return render_template("student/ai_assistant.html", conversations=conversations, active_conv=active_conv, messages=messages, enrolled_courses=enrolled_courses)


@student_bp.route("/ai-assistant/chat", methods=["POST"])
@login_required
@role_required("student")
def ai_assistant_chat():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form.to_dict()
    prompt = (data.get("message") or "").strip()
    raw_conv = data.get("conversation_id")
    conv_id = int(raw_conv) if raw_conv is not None and str(raw_conv).isdigit() else None
    mode = data.get("mode", "general")
    raw_course = data.get("course_id")
    course_id = int(raw_course) if raw_course and str(raw_course).isdigit() else None
    ip = request.remote_addr or "127.0.0.1"

    if not prompt:
        return jsonify({"success": False, "error": "Vui lòng nhập nội dung câu hỏi."}), 400

    if not conv_id:
        title = prompt[:45] + ("..." if len(prompt) > 45 else "")
        conv_id = execute_db("INSERT INTO ai_conversations (user_id, course_id, title, mode) VALUES (?, ?, ?, ?)", (user["id"], course_id, title, mode))
    elif not query_db("SELECT id FROM ai_conversations WHERE id = ? AND user_id = ?", (conv_id, user["id"]), one=True):
        return jsonify({"success": False, "error": "Cuộc hội thoại không tồn tại."}), 404

    execute_db("INSERT INTO ai_messages (conversation_id, role, content) VALUES (?, 'user', ?)", (conv_id, prompt))

    if mode == "rag_doc" and course_id:
        ai_res = query_rag_learning_assistant(user_id=user["id"], role="student", course_id=course_id, user_question=prompt, ip=ip)
    else:
        system_instruction = (
            "Bạn là Trợ lý Học tập AI thông minh của Trường Đại học. "
            "Hãy trả lời đầy đủ, thân thiện, sư phạm, trình bày từng bước rõ ràng."
        )
        ai_res = call_ai(prompt=prompt, system_instruction=system_instruction, user_id=user["id"], role="student", service_name="chat", ip=ip)
        ai_res["sources"] = []

    execute_db(
        "INSERT INTO ai_messages (conversation_id, role, content, sources_json, tokens_used) VALUES (?, 'assistant', ?, ?, ?)",
        (conv_id, ai_res["content"], json.dumps(ai_res.get("sources", []), ensure_ascii=False), ai_res.get("tokens", 0)),
    )
    execute_db("UPDATE ai_conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = ?", (conv_id,))

    return jsonify({"success": ai_res["success"], "status": ai_res["status"], "conversation_id": conv_id, "content": ai_res["content"], "sources": ai_res.get("sources", [])})


@student_bp.route("/ai-assistant/conversation/new", methods=["POST"])
@login_required
@role_required("student")
def ai_assistant_new_conversation():
    user = get_current_user()
    mode = request.form.get("mode", "general")
    course_id = request.form.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    new_id = execute_db("INSERT INTO ai_conversations (user_id, course_id, title, mode) VALUES (?, ?, 'Cuộc trò chuyện mới', ?)", (user["id"], cid, mode))
    return redirect(url_for("student_bp.ai_assistant", c=new_id))


@student_bp.route("/ai-assistant/conversation/<int:conv_id>/delete", methods=["POST"])
@login_required
@role_required("student")
def ai_assistant_delete_conversation(conv_id):
    user = get_current_user()
    execute_db("DELETE FROM ai_conversations WHERE id = ? AND user_id = ?", (conv_id, user["id"]))
    flash("Đã xóa cuộc hội thoại thành công.", "info")
    return redirect(url_for("student_bp.ai_assistant"))


@student_bp.route("/learning-path")
@login_required
@role_required("student")
def learning_path():
    user = get_current_user()
    course_id = request.args.get("course_id")
    if course_id and course_id.isdigit() and not is_student_enrolled(user["id"], int(course_id)):
        abort(403)
    return render_template("student/learning_path.html", user=user, path=compute_student_learning_path(user["id"], course_id))


@student_bp.route("/learning-path/update-progress", methods=["POST"])
@login_required
@role_required("student")
def update_topic_progress_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    topic_id, err_t = parse_bounded_int(data.get("topic_id"), "Chủ đề", 1, 1000000)
    if err_t:
        return jsonify({"success": False, "message": err_t}), 400

    mastery_val = None
    if data.get("mastery_score") not in (None, ""):
        mastery_val, err_m = parse_bounded_float(data.get("mastery_score"), "Điểm thành thạo", 0.0, 100.0)
        if err_m:
            return jsonify({"success": False, "message": err_m}), 400

    result = update_topic_progress(student_id=user["id"], topic_id=topic_id, mastery_score=mastery_val, status=data.get("status"), notes=data.get("notes"))
    if request.is_json:
        return jsonify(result)
    flash(result.get("message"), "success" if result.get("success") else "danger")
    return redirect(request.referrer or url_for("student_bp.learning_path"))


@student_bp.route("/smart-study")
@login_required
@role_required("student")
def smart_study():
    user = get_current_user()
    tab = request.args.get("tab", "flashcards")
    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    courses = get_student_courses(user["id"])

    return render_template(
        "student/smart_study.html",
        user=user,
        tab=tab,
        courses=courses,
        selected_course_id=cid,
        flashcards=get_student_flashcards(user["id"], course_id=cid),
        due_flashcards=get_student_flashcards(user["id"], course_id=cid, filter_due=True),
        flashcard_stats=get_flashcard_stats(user["id"], course_id=cid),
        notes=get_student_notes(user["id"], course_id=cid),
        study_stats=get_study_session_stats(user["id"]),
    )


@student_bp.route("/smart-study/notes/create", methods=["POST"])
@login_required
@role_required("student")
def create_note_endpoint():
    user = get_current_user()
    course_id = request.form.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    res = create_student_note(user["id"], request.form.get("title", "").strip(), request.form.get("content", "").strip(), course_id=cid, is_pinned=1 if request.form.get("is_pinned") else 0)
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("student_bp.smart_study", tab="notes", course_id=course_id or ""))


@student_bp.route("/smart-study/notes/<int:note_id>/delete", methods=["POST"])
@login_required
@role_required("student")
def delete_note_endpoint(note_id):
    user = get_current_user()
    res = delete_student_note(user["id"], note_id)
    flash(res.get("message"), "info" if res.get("success") else "danger")
    return redirect(url_for("student_bp.smart_study", tab="notes"))


@student_bp.route("/smart-study/flashcards/create", methods=["POST"])
@login_required
@role_required("student")
def create_flashcard_endpoint():
    user = get_current_user()
    course_id = request.form.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    res = create_flashcard(user["id"], request.form.get("front_text", "").strip(), request.form.get("back_text", "").strip(), course_id=cid, deck_name=request.form.get("deck_name", "Mặc định").strip())
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("student_bp.smart_study", tab="flashcards", course_id=course_id or ""))


@student_bp.route("/smart-study/flashcards/ai-generate", methods=["POST"])
@login_required
@role_required("student")
def ai_generate_flashcards_endpoint():
    user = get_current_user()
    course_id = request.form.get("course_id")
    if not course_id or not course_id.isdigit() or not is_student_enrolled(user["id"], int(course_id)):
        flash("Vui lòng chọn học phần bạn đã ghi danh để AI tạo thẻ ghi nhớ.", "warning")
        return redirect(url_for("student_bp.smart_study", tab="flashcards"))

    count, err = parse_bounded_int(request.form.get("count", 5), "Số thẻ", 1, 20, 5)
    if err:
        flash(err, "danger")
        return redirect(url_for("student_bp.smart_study", tab="flashcards", course_id=course_id))

    res = generate_flashcards_with_ai(user["id"], int(course_id), topic_prompt=request.form.get("topic_prompt", "").strip(), count=count)
    flash(res.get("message", "Hoàn tất"), "success" if res.get("success") else "danger")
    return redirect(url_for("student_bp.smart_study", tab="flashcards", course_id=course_id))


@student_bp.route("/smart-study/flashcards/<int:card_id>/review", methods=["POST"])
@login_required
@role_required("student")
def review_flashcard_endpoint(card_id):
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    rating, err = parse_bounded_int(data.get("rating", 3), "Đánh giá", 1, 5, 3)
    if err:
        return jsonify({"success": False, "message": err}), 400
    return jsonify(process_flashcard_review(user["id"], card_id, rating))


@student_bp.route("/smart-study/flashcards/<int:card_id>/delete", methods=["POST"])
@login_required
@role_required("student")
def delete_flashcard_endpoint(card_id):
    user = get_current_user()
    res = delete_flashcard(user["id"], card_id)
    flash(res.get("message"), "info" if res.get("success") else "danger")
    return redirect(url_for("student_bp.smart_study", tab="flashcards"))


@student_bp.route("/smart-study/sessions/record", methods=["POST"])
@login_required
@role_required("student")
def record_study_session_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    duration, err = parse_bounded_int(data.get("duration_minutes", 25), "Thời lượng", 1, 300, 25)
    if err:
        return jsonify({"success": False, "message": err}), 400
    raw_cid = data.get("course_id")
    cid = int(raw_cid) if raw_cid and str(raw_cid).isdigit() else None
    return jsonify(record_study_session(user["id"], course_id=cid, duration_minutes=duration, study_type=data.get("study_type", "pomodoro"), notes=data.get("notes", "")))


@student_bp.route("/practice/adaptive")
@login_required
@role_required("student")
def adaptive_practice():
    user = get_current_user()
    courses = get_student_courses(user["id"])
    for c in courses:
        seed_default_question_bank_if_empty(c["id"], user["id"])
    recent_sessions = query_db(
        "SELECT s.*, c.name as course_name, c.code as course_code FROM adaptive_test_sessions s JOIN courses c ON s.course_id = c.id WHERE s.student_id = ? ORDER BY s.id DESC LIMIT 5",
        (user["id"],),
    )
    return render_template("student/adaptive_practice.html", user=user, courses=courses, recent_sessions=recent_sessions)


@student_bp.route("/practice/adaptive/start", methods=["POST"])
@login_required
@role_required("student")
def start_adaptive_practice_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    course_id, err_c = parse_bounded_int(data.get("course_id"), "Học phần", 1, 1000000)
    total_q, err_t = parse_bounded_int(data.get("total_questions", 10), "Số câu", 1, 50, 10)
    if err_c or err_t:
        return jsonify({"success": False, "message": err_c or err_t}), 400
    if not is_student_enrolled(user["id"], course_id):
        return jsonify({"success": False, "message": "Bạn chưa ghi danh học phần này."}), 403
    return jsonify(start_adaptive_practice(user["id"], course_id, total_questions=total_q))


@student_bp.route("/practice/adaptive/submit", methods=["POST"])
@login_required
@role_required("student")
def submit_adaptive_answer_endpoint():
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    session_id, err1 = parse_bounded_int(data.get("session_id"), "Phiên làm bài", 1, 1000000)
    question_id, err2 = parse_bounded_int(data.get("question_id"), "Câu hỏi", 1, 1000000)
    selected_answer, err3 = parse_bounded_int(data.get("selected_answer", 0), "Đáp án", 0, 10, 0)
    response_time, err4 = parse_bounded_int(data.get("response_time", 10), "Thời gian", 0, 3600, 10)
    if err1 or err2 or err3 or err4:
        return jsonify({"success": False, "message": err1 or err2 or err3 or err4}), 400

    sess = query_db("SELECT student_id FROM adaptive_test_sessions WHERE id = ?", (session_id,), one=True)
    if not sess or sess["student_id"] != user["id"]:
        return jsonify({"success": False, "message": "Không có quyền truy cập phiên làm bài này."}), 403

    return jsonify(submit_adaptive_practice_answer(session_id, question_id, selected_answer, response_time))


@student_bp.route("/practice/adaptive/report/<int:session_id>")
@login_required
@role_required("student")
def adaptive_practice_report_view(session_id):
    user = get_current_user()
    data = get_adaptive_practice_report(session_id)
    if not data or data["student_id"] != user["id"]:
        flash("Không tìm thấy báo cáo hoặc bạn không có quyền xem.", "danger")
        return redirect(url_for("student_bp.adaptive_practice"))
    return render_template("student/adaptive_practice_report.html", user=user, report=data)


@student_bp.route("/coding-assessments")
@login_required
@role_required("student")
def coding_assessments_list():
    user = get_current_user()
    courses = get_student_courses(user["id"])
    for c in courses:
        seed_default_coding_problems(c["id"], user["id"])
    course_ids = [c["id"] for c in courses]
    problems = []
    if course_ids:
        in_clause = ",".join(map(str, course_ids))
        sql = f"""
            SELECT p.*, c.code as course_code, c.name as course_name,
                   (SELECT MAX(score) FROM coding_submissions WHERE problem_id = p.id AND student_id = ?) as best_score,
                   (SELECT status FROM coding_submissions WHERE problem_id = p.id AND student_id = ? ORDER BY id DESC LIMIT 1) as last_status
            FROM coding_problems p
            JOIN courses c ON p.course_id = c.id
            WHERE p.course_id IN ({in_clause})
            ORDER BY p.id DESC
        """
        problems = query_db(sql, (user["id"], user["id"]))
    return render_template("student/coding_list.html", user=user, courses=courses, problems=problems)


@student_bp.route("/coding-assessments/<int:problem_id>")
@login_required
@role_required("student")
def coding_workspace(problem_id):
    user = get_current_user()
    problem = get_coding_problem_detail(problem_id, is_teacher=False)
    if not problem:
        abort(404)
    if not is_student_enrolled(user["id"], problem["course_id"]):
        abort(403)
    submissions = get_student_coding_submissions(problem_id, user["id"])
    return render_template("student/coding_workspace.html", user=user, problem=problem, submissions=submissions)


@student_bp.route("/coding-assessments/<int:problem_id>/submit", methods=["POST"])
@login_required
@role_required("student")
def submit_coding_endpoint(problem_id):
    user = get_current_user()
    problem = get_coding_problem_detail(problem_id, is_teacher=False)
    if not problem:
        return jsonify({"success": False, "message": "Bài tập không tồn tại."}), 404
    if not is_student_enrolled(user["id"], problem["course_id"]):
        return jsonify({"success": False, "message": "Bạn chưa ghi danh học phần này."}), 403
    data = request.get_json(silent=True) or request.form
    return jsonify(submit_coding_solution(problem_id, user["id"], data.get("code", ""), data.get("language", "python")))


@student_bp.route("/assignments/<int:assignment_id>/history")
@login_required
@role_required("student")
def assignment_submission_history_view(assignment_id):
    user = get_current_user()
    assignment = query_db(
        """
        SELECT a.*, c.name as course_name, c.code as course_code
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        WHERE a.id = ?
        """,
        (assignment_id,),
        one=True,
    )
    if not assignment:
        abort(404)
    if not is_student_enrolled(user["id"], assignment["course_id"]):
        abort(403)
    return render_template("student/assignment_history.html", user=user, assignment=assignment, history=get_submission_history(assignment_id, user["id"]))


@student_bp.route("/assignments/<int:assignment_id>/submit-version", methods=["POST"])
@login_required
@role_required("student")
def submit_assignment_version_endpoint(assignment_id):
    user = get_current_user()
    assignment = query_db("SELECT * FROM assignments WHERE id = ?", (assignment_id,), one=True)
    if not assignment:
        abort(404)
    if not is_student_enrolled(user["id"], assignment["course_id"]):
        abort(403)

    past_due = _is_past_due(assignment["due_date"])
    allow_late = bool(assignment["allow_late"]) if "allow_late" in assignment.keys() else False
    if past_due and not allow_late:
        msg = "Đã quá hạn nộp bài. Không thể nộp phiên bản mới."
        flash(msg, "danger")
        return msg, 403

    notes = request.form.get("notes", "").strip()
    stage_name = request.form.get("stage_name", "Bản nộp tiến trình").strip()
    file_path = request.form.get("file_path", "").strip()
    if file_path and not file_path.startswith(("http://", "https://")):
        file_path = ""

    res = record_submission_version(assignment_id, user["id"], file_path=file_path, notes=notes, stage_name=stage_name)
    flash(res.get("message"), "success")
    return redirect(url_for("student_bp.assignment_submission_history_view", assignment_id=assignment_id))


@student_bp.route("/competencies")
@login_required
@role_required("student")
def competencies():
    user = get_current_user()
    return render_template("student/competencies.html", user=user, profile=get_student_competency_profile(user["id"]))


@student_bp.route("/portfolio")
@login_required
@role_required("student")
def portfolio():
    user = get_current_user()
    check_and_auto_award_badges(user["id"])
    return render_template(
        "student/portfolio.html",
        user=user,
        portfolio=get_or_create_student_portfolio(user["id"]),
        badges=get_student_badges(user["id"]),
        comp_profile=get_student_competency_profile(user["id"]),
    )


@student_bp.route("/portfolio/update-profile", methods=["POST"])
@login_required
@role_required("student")
def update_portfolio_profile_endpoint():
    user = get_current_user()
    social_links = {
        "github": request.form.get("github", "").strip(),
        "linkedin": request.form.get("linkedin", "").strip(),
        "website": request.form.get("website", "").strip(),
    }
    res = update_portfolio_profile(user["id"], request.form.get("headline", ""), request.form.get("bio", ""), social_links, 1 if request.form.get("is_public") else 0)
    flash(res.get("message"), "success")
    return redirect(url_for("student_bp.portfolio"))


@student_bp.route("/portfolio/items/add", methods=["POST"])
@login_required
@role_required("student")
def add_portfolio_item_endpoint():
    user = get_current_user()
    port = get_or_create_student_portfolio(user["id"])
    skills = [s.strip() for s in request.form.get("skills", "").strip().split(",") if s.strip()]
    res = add_portfolio_item(
        port["id"],
        request.form.get("item_type", "project"),
        request.form.get("title", "").strip(),
        request.form.get("description", "").strip(),
        request.form.get("image_url", "").strip(),
        request.form.get("link_url", "").strip(),
        skills,
        1 if request.form.get("is_pinned") else 0,
    )
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("student_bp.portfolio"))


@student_bp.route("/portfolio/items/<int:item_id>/delete", methods=["POST"])
@login_required
@role_required("student")
def delete_portfolio_item_endpoint(item_id):
    user = get_current_user()
    port = get_or_create_student_portfolio(user["id"])
    res = delete_portfolio_item(port["id"], item_id)
    flash(res.get("message"), "info")
    return redirect(url_for("student_bp.portfolio"))


@student_bp.route("/badges")
@login_required
@role_required("student")
def badges_view():
    user = get_current_user()
    check_and_auto_award_badges(user["id"])
    earned_badges = get_student_badges(user["id"])
    return render_template("student/badges.html", user=user, earned_badges=earned_badges, all_badges=get_all_badges(), earned_ids={b["badge_id"] for b in earned_badges})


@student_bp.route("/materials/<int:material_id>/viewer")
@login_required
@role_required("student")
def material_viewer(material_id):
    user = get_current_user()
    mat = query_db(
        """
        SELECT m.*, c.name as course_name, c.code as course_code
        FROM materials m
        JOIN courses c ON m.course_id = c.id
        WHERE m.id = ?
        """,
        (material_id,),
        one=True,
    )
    if not mat:
        abort(404)
    if not is_student_enrolled(user["id"], mat["course_id"]):
        abort(403)
    prog = query_db(
        "SELECT * FROM material_progress WHERE material_id = ? AND student_id = ?",
        (material_id, user["id"]),
        one=True,
    )
    return render_template("student/material_viewer.html", user=user, material=mat, progress=prog)


@student_bp.route("/materials/<int:material_id>/progress", methods=["POST"])
@login_required
@role_required("student")
def update_material_progress_endpoint(material_id):
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    pct, err_p = parse_bounded_float(data.get("progress_pct", 0), "Tiến độ", 0.0, 100.0, 0.0)
    pos, err_v = parse_bounded_int(data.get("video_position_sec", 0), "Vị trí video", 0, 86400, 0)
    if err_p or err_v:
        return jsonify({"success": False, "message": err_p or err_v}), 400
    h5p_score = data.get("h5p_score")
    h5p_max = data.get("h5p_max_score")
    if h5p_score is not None and str(h5p_score) != "":
        h5p_score, err_h = parse_bounded_float(h5p_score, "Điểm H5P", 0.0, 1000.0)
        if err_h:
            return jsonify({"success": False, "message": err_h}), 400
    else:
        h5p_score = None
    if h5p_max is not None and str(h5p_max) != "":
        h5p_max, _ = parse_bounded_float(h5p_max, "Điểm tối đa H5P", 1.0, 1000.0, 10.0)
    else:
        h5p_max = None

    from services.interactive_learning_service import record_material_progress

    res = record_material_progress(material_id, user["id"], pct, video_position_sec=pos, h5p_score=h5p_score, h5p_max_score=h5p_max)
    return jsonify(res), res.get("status_code", 200)


@student_bp.route("/courses/<int:course_id>/live-sessions")
@login_required
@role_required("student")
def course_live_sessions(course_id):
    user = get_current_user()
    if not is_student_enrolled(user["id"], course_id):
        abort(403)
    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if not course:
        abort(404)
    sessions = query_db(
        """
        SELECT ls.*, la.status as my_attendance_status, la.duration_seconds as my_duration
        FROM live_sessions ls
        LEFT JOIN live_attendance la ON la.session_id = ls.id AND la.student_id = ?
        WHERE ls.course_id = ?
        ORDER BY ls.scheduled_at DESC, ls.id DESC
        """,
        (user["id"], course_id),
    )
    return render_template("student/live_sessions.html", user=user, course=course, sessions=sessions)


@student_bp.route("/live-sessions/<int:session_id>/join", methods=["POST"])
@login_required
@role_required("student")
def join_live_session_endpoint(session_id):
    user = get_current_user()
    data = request.get_json(silent=True) or request.form
    add_sec, _ = parse_bounded_int(data.get("duration_seconds", 60), "Thời lượng", 1, 14400, 60)
    from services.interactive_learning_service import record_live_attendance

    res = record_live_attendance(session_id, user["id"], add_seconds=add_sec)
    if request.is_json:
        return jsonify(res), res.get("status_code", 200)
    if res.get("status_code") == 403:
        abort(403)
    if res.get("status_code") == 404:
        abort(404)
    sess = query_db("SELECT course_id, meeting_url, title FROM live_sessions WHERE id = ?", (session_id,), one=True)
    flash(f"Đã điểm danh tự động cho buổi học '{sess['title']}'! Phòng học: {sess['meeting_url']}", "success")
    return redirect(url_for("student_bp.course_live_sessions", course_id=sess["course_id"]))
