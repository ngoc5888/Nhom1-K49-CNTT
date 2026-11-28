from datetime import datetime
from flask import Blueprint, Response, flash, jsonify, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash
from auth import get_current_user, login_required, role_required
from database import execute_db, get_setting, query_db, set_setting
from forms import parse_bounded_float, parse_bounded_int
from services.admin_service import (
    build_admin_reports_context,
    get_admin_dashboard_summary,
    get_filtered_users_and_stats,
)
from services.ai_gateway import get_ai_usage_stats
from services.analytics_service import get_admin_learning_analytics
from services.audit_service import log_audit
from services.config_service import update_system_config

admin_bp = Blueprint("admin_bp", __name__, url_prefix="/admin")


@admin_bp.route("/dashboard")
@login_required
@role_required("admin")
def dashboard():
    counts, major_stats, dept_stats, recent_users = get_admin_dashboard_summary()
    return render_template(
        "admin/dashboard.html",
        **counts,
        maintenance_mode=get_setting("maintenance_mode", "0"),
        system_lock=get_setting("system_lock", "0"),
        major_stats=major_stats,
        dept_stats=dept_stats,
        recent_users=recent_users,
    )


@admin_bp.route("/system/toggle-maintenance", methods=["POST"])
@login_required
@role_required("admin")
def toggle_maintenance():
    current_val = get_setting("maintenance_mode", "0")
    new_val = "0" if current_val == "1" else "1"
    set_setting("maintenance_mode", new_val)
    admin = get_current_user()

    now_str = datetime.now().strftime("%H:%M %d/%m/%Y")
    if new_val == "1":
        title = "HỆ THỐNG ĐANG BẢO TRÌ"
        msg = f"Hệ thống sẽ bảo trì từ {now_str}. Vui lòng lưu lại công việc của bạn."
        flash("Đã BẬT chế độ bảo trì hệ thống và tự động phát thông báo đến toàn bộ người dùng!", "warning")
    else:
        title = "Hệ thống LMS đã hoàn tất bảo trì"
        msg = f"Hệ thống LMS đã hoàn tất bảo trì vào lúc {now_str} và hoạt động bình thường trở lại."
        flash("Đã TẮT chế độ bảo trì. Hệ thống mở lại bình thường cho toàn bộ người dùng!", "success")

    execute_db(
        "INSERT INTO announcements (sender_id, title, content, target_type) VALUES (?, ?, ?, 'all')",
        (admin["id"], title, msg),
    )
    for u in query_db("SELECT id FROM users"):
        execute_db(
            "INSERT INTO notifications (user_id, title, message, category, link) VALUES (?, ?, ?, 'system', '#')",
            (u["id"], title, msg),
        )

    log_audit(
        user_id=admin["id"] if admin else None,
        user_email=admin["email"] if admin else "",
        user_role="admin",
        action="TOGGLE_MAINTENANCE",
        target_type="system_setting",
        target_id="maintenance_mode",
        details={"new_value": new_val},
    )
    return redirect(request.referrer or url_for("admin_bp.dashboard"))


@admin_bp.route("/system/toggle-lock", methods=["POST"])
@login_required
@role_required("admin")
def toggle_system_lock():
    current_val = get_setting("system_lock", "0")
    new_val = "0" if current_val == "1" else "1"
    set_setting("system_lock", new_val)
    admin = get_current_user()

    if new_val == "1":
        title = "HỆ THỐNG HIỆN ĐANG BỊ KHÓA"
        msg = "Hệ thống tạm thời bị khóa để kiểm tra kỹ thuật."
        flash("Đã KHÓA toàn bộ hệ thống và tự động gửi thông báo kiểm tra kỹ thuật đến toàn bộ người dùng!", "danger")
    else:
        title = "Hệ thống LMS đã được mở khóa"
        msg = "Hệ thống LMS đã được mở khóa và có thể truy cập bình thường."
        flash("Đã MỞ KHÓA hệ thống. Mọi người dùng đã có thể truy cập lại bình thường!", "success")

    execute_db(
        "INSERT INTO announcements (sender_id, title, content, target_type) VALUES (?, ?, ?, 'all')",
        (admin["id"], title, msg),
    )
    for u in query_db("SELECT id FROM users"):
        execute_db(
            "INSERT INTO notifications (user_id, title, message, category, link) VALUES (?, ?, ?, 'system', '#')",
            (u["id"], title, msg),
        )

    log_audit(
        user_id=admin["id"] if admin else None,
        user_email=admin["email"] if admin else "",
        user_role="admin",
        action="TOGGLE_SYSTEM_LOCK",
        target_type="system_setting",
        target_id="system_lock",
        details={"new_value": new_val},
    )
    return redirect(request.referrer or url_for("admin_bp.dashboard"))


@admin_bp.route("/notifications", methods=["GET", "POST"])
@login_required
@role_required("admin")
def broadcast_notifications():
    admin = get_current_user()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        content = request.form.get("content", "").strip()
        target_type = request.form.get("target_type", "all").strip()
        if target_type not in ("all", "student", "teacher"):
            target_type = "all"

        if not title or not content:
            flash("Vui lòng nhập đầy đủ tiêu đề và nội dung thông báo.", "danger")
            return redirect(url_for("admin_bp.broadcast_notifications"))

        execute_db(
            "INSERT INTO announcements (sender_id, title, content, target_type) VALUES (?, ?, ?, ?)",
            (admin["id"], title, content, target_type),
        )
        if target_type == "student":
            recipients = query_db("SELECT id FROM users WHERE role = 'student'")
            target_label = "toàn bộ sinh viên"
        elif target_type == "teacher":
            recipients = query_db("SELECT id FROM users WHERE role = 'teacher'")
            target_label = "toàn bộ giảng viên"
        else:
            recipients = query_db("SELECT id FROM users")
            target_label = "toàn bộ người dùng"

        for u in recipients:
            execute_db(
                "INSERT INTO notifications (user_id, title, message, category, link) VALUES (?, ?, ?, 'system', '#')",
                (u["id"], title, content),
            )
        flash(f"Đã phát thông báo thành công đến {target_label} ({len(recipients)} người dùng)!", "success")
        return redirect(url_for("admin_bp.broadcast_notifications"))

    broadcasts = query_db(
        """
        SELECT a.*, u.full_name as sender_name
        FROM announcements a
        JOIN users u ON a.sender_id = u.id
        WHERE a.target_type IN ('all', 'student', 'teacher')
        ORDER BY a.created_at DESC
        """
    )
    return render_template(
        "admin/broadcast_notifications.html",
        broadcasts=broadcasts,
        total_users_count=query_db("SELECT COUNT(*) as c FROM users", one=True)["c"],
        total_students_count=query_db("SELECT COUNT(*) as c FROM users WHERE role = 'student'", one=True)["c"],
        total_teachers_count=query_db("SELECT COUNT(*) as c FROM users WHERE role = 'teacher'", one=True)["c"],
    )


@admin_bp.route("/notification/<int:announcement_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_broadcast(announcement_id):
    execute_db("DELETE FROM announcements WHERE id = ?", (announcement_id,))
    flash("Đã xóa bản ghi thông báo toàn trường.", "info")
    return redirect(url_for("admin_bp.broadcast_notifications"))


@admin_bp.route("/users")
@login_required
@role_required("admin")
def users():
    role_filter = request.args.get("role", "").strip()
    status_filter = request.args.get("status", "").strip()
    dept_filter = request.args.get("dept_id", "").strip()
    search = request.args.get("search", "").strip()

    users_list, stats = get_filtered_users_and_stats(role_filter, status_filter, dept_filter, search)
    return render_template(
        "admin/users.html",
        users=users_list,
        stats=stats,
        departments=query_db("SELECT * FROM departments ORDER BY name ASC"),
        majors=query_db("SELECT * FROM majors ORDER BY name ASC"),
        student_classes=query_db("SELECT * FROM student_classes ORDER BY name ASC"),
        selected_role=role_filter,
        selected_status=status_filter,
        selected_dept=dept_filter,
        search=search,
    )


@admin_bp.route("/user/create", methods=["POST"])
@login_required
@role_required("admin")
def create_user():
    full_name = request.form.get("full_name", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    role = request.form.get("role", "student").strip()
    password = request.form.get("password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()
    is_active, err = parse_bounded_int(request.form.get("is_active", 1), "Trạng thái", 0, 1, 1)
    if err or role not in ("student", "teacher", "admin"):
        flash("Dữ liệu vai trò hoặc trạng thái không hợp lệ.", "danger")
        return redirect(url_for("admin_bp.users"))

    dept_id = request.form.get("department_id")
    major_id = request.form.get("major_id")
    class_id = request.form.get("student_class_id")

    if not full_name or not email or not password:
        flash("Vui lòng điền Họ tên, Email và Mật khẩu.", "danger")
        return redirect(url_for("admin_bp.users"))
    if len(password) < 6 or password != confirm_password:
        flash("Mật khẩu phải từ 6 ký tự và khớp với mật khẩu xác nhận.", "danger")
        return redirect(url_for("admin_bp.users"))
    if query_db("SELECT id FROM users WHERE email = ?", (email,), one=True):
        flash(f"Email {email} đã tồn tại trong hệ thống.", "danger")
        return redirect(url_for("admin_bp.users"))

    pass_hash = generate_password_hash(password)
    user_id = execute_db(
        """
        INSERT INTO users (email, password_hash, full_name, role, phone, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (email, pass_hash, full_name, role, phone, is_active),
    )

    if role == "student":
        code = f"SV2024{user_id:04d}"
        execute_db(
            """
            INSERT INTO students (user_id, student_code, department_id, major_id, student_class_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                user_id,
                code,
                int(dept_id) if dept_id and dept_id.isdigit() else None,
                int(major_id) if major_id and major_id.isdigit() else None,
                int(class_id) if class_id and class_id.isdigit() else None,
            ),
        )
    elif role == "teacher":
        code = f"GV2024{user_id:03d}"
        execute_db(
            "INSERT INTO teachers (user_id, teacher_code, department_id, title) VALUES (?, ?, ?, ?)",
            (user_id, code, int(dept_id) if dept_id and dept_id.isdigit() else None, "Giảng viên"),
        )

    admin = get_current_user()
    log_audit(
        user_id=admin["id"] if admin else None,
        user_email=admin["email"] if admin else "",
        user_role="admin",
        action="CREATE_USER",
        target_type="user",
        target_id=user_id,
        details={"email": email, "full_name": full_name, "role": role, "is_active": is_active},
    )
    flash("Đã tạo tài khoản thành công.", "success")
    return redirect(url_for("admin_bp.users"))


@admin_bp.route("/user/<int:user_id>/edit", methods=["POST"])
@login_required
@role_required("admin")
def edit_user(user_id):
    current_admin = get_current_user()
    target_user = query_db("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if not target_user:
        flash("Tài khoản không tồn tại.", "danger")
        return redirect(url_for("admin_bp.users"))

    full_name = request.form.get("full_name", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    role = request.form.get("role", target_user["role"]).strip()
    is_active, err = parse_bounded_int(request.form.get("is_active", 1), "Trạng thái", 0, 1, 1)
    if err or role not in ("student", "teacher", "admin"):
        flash("Dữ liệu không hợp lệ.", "danger")
        return redirect(url_for("admin_bp.users"))

    dept_id = request.form.get("department_id")
    major_id = request.form.get("major_id")
    class_id = request.form.get("student_class_id")
    new_password = request.form.get("new_password", "").strip()
    confirm_password = request.form.get("confirm_password", "").strip()

    if not full_name or not email:
        flash("Vui lòng điền Họ tên và Email.", "danger")
        return redirect(url_for("admin_bp.users"))
    if query_db("SELECT id FROM users WHERE email = ? AND id != ?", (email, user_id), one=True):
        flash(f"Email {email} đã được sử dụng bởi người dùng khác.", "danger")
        return redirect(url_for("admin_bp.users"))

    if current_admin and current_admin["id"] == user_id:
        if is_active == 0:
            flash("Bạn không thể khóa hoặc xóa tài khoản đang đăng nhập.", "danger")
            is_active = 1
        if role != "admin":
            flash("Bạn không thể thay đổi vai trò tài khoản đang đăng nhập.", "danger")
            role = "admin"

    if new_password:
        if new_password != confirm_password or len(new_password) < 6:
            flash("Mật khẩu mới phải từ 6 ký tự và trùng khớp xác nhận.", "danger")
            return redirect(url_for("admin_bp.users"))
        execute_db("UPDATE users SET password_hash = ? WHERE id = ?", (generate_password_hash(new_password), user_id))

    execute_db(
        "UPDATE users SET full_name = ?, email = ?, phone = ?, role = ?, is_active = ? WHERE id = ?",
        (full_name, email, phone, role, is_active, user_id),
    )

    if role == "student":
        d_val = int(dept_id) if dept_id and dept_id.isdigit() else None
        m_val = int(major_id) if major_id and major_id.isdigit() else None
        c_val = int(class_id) if class_id and class_id.isdigit() else None
        if query_db("SELECT user_id FROM students WHERE user_id = ?", (user_id,), one=True):
            execute_db("UPDATE students SET department_id = ?, major_id = ?, student_class_id = ? WHERE user_id = ?", (d_val, m_val, c_val, user_id))
        else:
            execute_db(
                "INSERT INTO students (user_id, student_code, department_id, major_id, student_class_id) VALUES (?, ?, ?, ?, ?)",
                (user_id, f"SV2024{user_id:04d}", d_val, m_val, c_val),
            )
    elif role == "teacher":
        d_val = int(dept_id) if dept_id and dept_id.isdigit() else None
        if query_db("SELECT user_id FROM teachers WHERE user_id = ?", (user_id,), one=True):
            execute_db("UPDATE teachers SET department_id = ? WHERE user_id = ?", (d_val, user_id))
        else:
            execute_db(
                "INSERT INTO teachers (user_id, teacher_code, department_id, title) VALUES (?, ?, ?, ?)",
                (user_id, f"GV2024{user_id:03d}", d_val, "Giảng viên"),
            )

    log_audit(
        user_id=current_admin["id"] if current_admin else None,
        user_email=current_admin["email"] if current_admin else "",
        user_role="admin",
        action="EDIT_USER",
        target_type="user",
        target_id=user_id,
        details={"email": email, "role": role, "is_active": is_active},
    )
    flash("Đã cập nhật tài khoản thành công.", "success")
    return redirect(url_for("admin_bp.users"))


@admin_bp.route("/user/<int:user_id>/json")
@login_required
@role_required("admin")
def get_user_json(user_id):
    row = query_db(
        """
        SELECT u.id, u.email, u.full_name, u.role, u.phone, u.avatar, u.is_active, u.created_at,
               s.student_code, s.department_id as student_dept_id, s.major_id as student_major_id, s.student_class_id,
               t.teacher_code, t.department_id as teacher_dept_id, t.title as teacher_title,
               sc.name as class_name, sc.code as class_code,
               m.name as major_name, m.code as major_code,
               COALESCE(d_s.name, d_t.name) as dept_name,
               COALESCE(d_s.code, d_t.code) as dept_code,
               COALESCE(s.department_id, t.department_id) as dept_id
        FROM users u
        LEFT JOIN students s ON u.id = s.user_id
        LEFT JOIN student_classes sc ON s.student_class_id = sc.id
        LEFT JOIN majors m ON s.major_id = m.id
        LEFT JOIN departments d_s ON s.department_id = d_s.id
        LEFT JOIN teachers t ON u.id = t.user_id
        LEFT JOIN departments d_t ON t.department_id = d_t.id
        WHERE u.id = ?
        """,
        (user_id,),
        one=True,
    )
    if not row:
        return jsonify({"error": "User not found"}), 404
    return jsonify(dict(row))


@admin_bp.route("/user/<int:user_id>/toggle-status", methods=["POST"])
@login_required
@role_required("admin")
def toggle_user_status(user_id):
    current_admin = get_current_user()
    if current_admin and current_admin["id"] == user_id:
        flash("Bạn không thể khóa hoặc xóa tài khoản đang đăng nhập.", "danger")
        return redirect(url_for("admin_bp.users"))

    user = query_db("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if user:
        new_status = 0 if user["is_active"] else 1
        execute_db("UPDATE users SET is_active = ? WHERE id = ?", (new_status, user_id))
        status_str = "Mở khóa" if new_status else "Khóa"
        log_audit(
            user_id=current_admin["id"] if current_admin else None,
            user_email=current_admin["email"] if current_admin else "",
            user_role="admin",
            action="LOCK_USER" if new_status == 0 else "UNLOCK_USER",
            target_type="user",
            target_id=user_id,
            details={"target_email": user["email"], "new_status": new_status},
        )
        flash(f"Đã {status_str} tài khoản {user['email']}.", "success" if new_status else "info")
    return redirect(url_for("admin_bp.users"))


@admin_bp.route("/user/<int:user_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_user(user_id):
    current_admin = get_current_user()
    if current_admin and current_admin["id"] == user_id:
        flash("Bạn không thể khóa hoặc xóa tài khoản đang đăng nhập.", "danger")
        return redirect(url_for("admin_bp.users"))

    user = query_db("SELECT * FROM users WHERE id = ?", (user_id,), one=True)
    if not user:
        flash("Tài khoản không tồn tại.", "danger")
        return redirect(url_for("admin_bp.users"))

    if user["role"] == "teacher":
        course_count = query_db("SELECT COUNT(*) as c FROM courses WHERE teacher_id = ?", (user_id,), one=True)["c"]
        if course_count > 0:
            execute_db("UPDATE users SET is_active = 0 WHERE id = ?", (user_id,))
            flash(
                f"Giảng viên {user['full_name']} đang phụ trách {course_count} lớp học phần. Để bảo toàn dữ liệu lớp học và điểm của sinh viên, tài khoản đã được chuyển sang trạng thái Đã khóa.",
                "warning",
            )
            return redirect(url_for("admin_bp.users"))

    if user["role"] == "student":
        for tbl in ("enrollments", "submissions", "exam_results", "grades", "exam_attempts"):
            execute_db(f"DELETE FROM {tbl} WHERE student_id = ?", (user_id,))
        execute_db("DELETE FROM students WHERE user_id = ?", (user_id,))
    elif user["role"] == "teacher":
        execute_db("DELETE FROM teachers WHERE user_id = ?", (user_id,))

    execute_db("DELETE FROM notifications WHERE user_id = ?", (user_id,))
    execute_db("DELETE FROM users WHERE id = ?", (user_id,))

    log_audit(
        user_id=current_admin["id"] if current_admin else None,
        user_email=current_admin["email"] if current_admin else "",
        user_role="admin",
        action="DELETE_USER",
        target_type="user",
        target_id=user_id,
        details={"deleted_email": user["email"], "role": user["role"], "full_name": user["full_name"]},
    )
    flash(f"Đã xóa tài khoản {user['full_name']} thành công.", "success")
    return redirect(url_for("admin_bp.users"))


@admin_bp.route("/education")
@login_required
@role_required("admin")
def education():
    departments = query_db("SELECT d.*, (SELECT COUNT(*) FROM majors WHERE department_id = d.id) as major_count FROM departments d ORDER BY d.id DESC")
    majors = query_db("SELECT m.*, d.name as dept_name FROM majors m JOIN departments d ON m.department_id = d.id ORDER BY m.id DESC")
    student_classes = query_db("SELECT c.*, m.name as major_name FROM student_classes c JOIN majors m ON c.major_id = m.id ORDER BY c.id DESC")
    subjects = query_db("SELECT s.*, d.name as dept_name FROM subjects s LEFT JOIN departments d ON s.department_id = d.id ORDER BY s.id DESC")
    courses = query_db(
        """
        SELECT c.*, sub.name as subject_name, u.full_name as teacher_name,
               (SELECT COUNT(*) FROM enrollments WHERE course_id = c.id) as student_count
        FROM courses c
        JOIN subjects sub ON c.subject_id = sub.id
        JOIN users u ON c.teacher_id = u.id
        ORDER BY c.id DESC
        """
    )
    teachers = query_db("SELECT id, full_name FROM users WHERE role = 'teacher'")
    return render_template(
        "admin/education.html",
        departments=departments,
        majors=majors,
        student_classes=student_classes,
        subjects=subjects,
        courses=courses,
        teachers=teachers,
    )


@admin_bp.route("/department/create", methods=["POST"])
@login_required
@role_required("admin")
def create_department():
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    if code and name:
        execute_db("INSERT INTO departments (code, name, description) VALUES (?, ?, ?)", (code, name, description))
        flash(f"Thêm Khoa {name} thành công!", "success")
    else:
        flash("Vui lòng nhập đầy đủ mã và tên Khoa.", "danger")
    return redirect(url_for("admin_bp.education"))


@admin_bp.route("/major/create", methods=["POST"])
@login_required
@role_required("admin")
def create_major():
    dept_id = request.form.get("department_id")
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    if dept_id and dept_id.isdigit() and code and name:
        execute_db("INSERT INTO majors (department_id, code, name) VALUES (?, ?, ?)", (int(dept_id), code, name))
        flash(f"Thêm Ngành {name} thành công!", "success")
    else:
        flash("Dữ liệu Ngành học không hợp lệ.", "danger")
    return redirect(url_for("admin_bp.education"))


@admin_bp.route("/subject/create", methods=["POST"])
@login_required
@role_required("admin")
def create_subject():
    dept_id = request.form.get("department_id")
    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    credits_val, err = parse_bounded_int(request.form.get("credits", 3), "Số tín chỉ", 1, 20, 3)
    description = request.form.get("description", "").strip()
    if err or not code or not name:
        flash(err or "Vui lòng nhập mã và tên môn học.", "danger")
        return redirect(url_for("admin_bp.education"))
    execute_db(
        "INSERT INTO subjects (department_id, code, name, credits, description) VALUES (?, ?, ?, ?, ?)",
        (int(dept_id) if dept_id and dept_id.isdigit() else None, code, name, credits_val, description),
    )
    flash(f"Thêm Môn học {name} thành công!", "success")
    return redirect(url_for("admin_bp.education"))


@admin_bp.route("/reports")
@login_required
@role_required("admin")
def reports():
    academic_year = request.args.get("academic_year", "").strip()
    semester = request.args.get("semester", "").strip()
    dept_id = request.args.get("department_id", "").strip()
    major_id = request.args.get("major_id", "").strip()
    export_format = request.args.get("export", "").strip()

    ctx = build_admin_reports_context(academic_year, semester, dept_id, major_id)
    if export_format == "csv":
        csv_data = "\ufeffMã Sinh Viên,Họ và Tên,Khoa,Ngành,Năm Học,Học Kỳ,Lớp Học Phần,Điểm Tổng Kết,Xếp Loại\n"
        for row in ctx["filtered_grades"]:
            sc_code = row["student_code"] or ""
            name = (row["full_name"] or "").replace(",", " ")
            dept = (row["dept_name"] or "").replace(",", " ")
            maj = (row["major_name"] or "").replace(",", " ")
            ay = row["academic_year"] or ""
            sem = (row["semester"] or "").replace(",", " ")
            course = (row["course_name"] or "").replace(",", " ")
            score = row["total_score"] if row["total_score"] is not None else ""
            letter = row["letter_grade"] or ""
            csv_data += f"{sc_code},{name},{dept},{maj},{ay},{sem},{course},{score},{letter}\n"
        return Response(
            csv_data,
            mimetype="text/csv; charset=utf-8",
            headers={"Content-disposition": "attachment; filename=bao_cao_ket_qua_hoc_tap.csv"},
        )
    return render_template("admin/reports.html", **ctx)


@admin_bp.route("/analytics")
@login_required
@role_required("admin")
def learning_analytics():
    academic_year = request.args.get("academic_year")
    semester = request.args.get("semester")
    department_id = request.args.get("department_id")
    major_id = request.args.get("major_id")
    subject_id = request.args.get("subject_id")
    student_class_id = request.args.get("student_class_id")
    course_id = request.args.get("course_id")

    analytics_data = get_admin_learning_analytics(
        academic_year=academic_year,
        semester=semester,
        department_id=department_id,
        major_id=major_id,
        subject_id=subject_id,
        student_class_id=student_class_id,
        course_id=course_id,
    )
    return render_template(
        "admin/analytics.html",
        analytics=analytics_data,
        years=query_db("SELECT code, name FROM academic_years ORDER BY start_year DESC"),
        semesters=query_db("SELECT code, name FROM semesters ORDER BY id DESC"),
        departments=query_db("SELECT id, code, name FROM departments ORDER BY name"),
        majors=query_db("SELECT id, code, name, department_id FROM majors ORDER BY name"),
        subjects=query_db("SELECT id, code, name FROM subjects ORDER BY name"),
        classes=query_db("SELECT id, code, name FROM student_classes ORDER BY name"),
        courses=query_db("SELECT id, code, name FROM courses ORDER BY name"),
        selected_year=academic_year,
        selected_semester=semester,
        selected_dept=int(department_id) if department_id and department_id.isdigit() else None,
        selected_major=int(major_id) if major_id and major_id.isdigit() else None,
        selected_subject=int(subject_id) if subject_id and subject_id.isdigit() else None,
        selected_class=int(student_class_id) if student_class_id and student_class_id.isdigit() else None,
        selected_course=int(course_id) if course_id and course_id.isdigit() else None,
    )


@admin_bp.route("/analytics/export")
@login_required
@role_required("admin")
def export_learning_analytics():
    data = get_admin_learning_analytics(
        academic_year=request.args.get("academic_year"),
        semester=request.args.get("semester"),
        department_id=request.args.get("department_id"),
        subject_id=request.args.get("subject_id"),
    )
    ov = data["overview"]
    ac = data["academic"]
    risk = data["risk_analysis"]

    csv_rows = [
        "=== BÁO CÁO PHÂN TÍCH HỌC TẬP THÔNG MINH (LEARNING ANALYTICS) ===",
        f"Thời điểm xuất: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}",
        "",
        "--- 1. TỔNG QUAN ĐÀO TẠO ---",
        f"Tổng số sinh viên,{ov['total_students']}",
        f"Tổng số giảng viên,{ov['total_teachers']}",
        f"Số lớp học phần,{ov['total_courses']}",
        f"Lượt đăng ký học phần,{ov['total_enrollments']}",
        f"Tỷ lệ hoàn thành học phần,{ov['completion_rate']}%",
        "",
        "--- 2. KẾT QUẢ HỌC TẬP & PHÂN BỐ ĐIỂM ---",
        f"Điểm trung bình,{ac['avg_score']}/10",
        f"Tỷ lệ đạt,{ac['pass_rate']}%",
        f"Tỷ lệ trượt,{ac['fail_rate']}%",
    ]
    for grade, count in ac["letter_dist"].items():
        csv_rows.append(f"Điểm chữ {grade},{count}")
    csv_rows.append("")
    csv_rows.append("--- 3. DANH SÁCH SINH VIÊN CẦN HỖ TRỢ SỚM (PREDICTIVE ALERTS) ---")
    csv_rows.append("Mã SV,Họ tên,Lớp SH,Lớp học phần,Mức độ cảnh báo,Lý do cảnh báo,Hành động đề xuất")
    for s in risk["at_risk_list"]:
        reasons_clean = " | ".join(s["reasons"])
        csv_rows.append(f'"{s["student_code"]}","{s["student_name"]}","{s["class_name"]}","{s["course_name"]}","{s["risk_level"]}","{reasons_clean}","{s["suggested_action"]}"')

    csv_content = "\ufeff" + "\n".join(csv_rows)
    filename = f"Learning_Analytics_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return Response(
        csv_content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@admin_bp.route("/ai-usage")
@login_required
@role_required("admin")
def ai_usage():
    return render_template("admin/ai_usage.html", stats=get_ai_usage_stats())


@admin_bp.route("/ai-usage/config", methods=["POST"])
@login_required
@role_required("admin")
def ai_usage_config():
    admin = get_current_user()
    enabled = "1" if request.form.get("ai_api_enabled") == "1" else "0"
    api_key = request.form.get("ai_api_key", "").strip()
    model = request.form.get("ai_model", "gemini-1.5-flash").strip()
    daily_limit, err1 = parse_bounded_int(request.form.get("ai_daily_token_limit", "50000"), "Giới hạn token", 1000, 10000000, 50000)
    temp, err2 = parse_bounded_float(request.form.get("ai_temperature", "0.7"), "Nhiệt độ", 0.0, 2.0, 0.7)
    if err1 or err2:
        flash(err1 or err2, "danger")
        return redirect(url_for("admin_bp.ai_usage"))

    update_system_config("ai_api_enabled", enabled)
    if api_key:
        update_system_config("ai_api_key", api_key)
    update_system_config("ai_model", model)
    update_system_config("ai_daily_token_limit", str(daily_limit))
    update_system_config("ai_temperature", str(temp))

    log_audit(
        user_id=admin["id"],
        user_email=admin["email"],
        user_role="admin",
        action="CHANGE_AI_CONFIG",
        target_type="ai_config",
        details={
            "ai_api_enabled": enabled,
            "ai_model": model,
            "ai_daily_token_limit": daily_limit,
            "has_api_key": bool(api_key),
        },
    )
    flash("Đã cập nhật cấu hình AI Gateway thành công!", "success")
    return redirect(url_for("admin_bp.ai_usage"))


@admin_bp.route("/competencies")
@login_required
@role_required("admin")
def admin_competencies():
    user = get_current_user()
    from services.portfolio_competency_service import get_all_competencies, get_competency_mappings

    competencies = get_all_competencies()
    mappings = get_competency_mappings()
    stats = {
        "total": len(competencies),
        "cntt": len([c for c in competencies if c["category"] == "CNTT"]),
        "general": len([c for c in competencies if c["category"] == "Kỹ năng chung"]),
        "mappings_count": len(mappings),
    }
    return render_template("admin/competencies.html", user=user, competencies=competencies, mappings=mappings, stats=stats)


@admin_bp.route("/competencies/create", methods=["POST"])
@login_required
@role_required("admin")
def admin_create_competency():
    from services.portfolio_competency_service import create_competency

    code = request.form.get("code", "").strip()
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "CNTT")
    description = request.form.get("description", "").strip()
    max_level, err = parse_bounded_int(request.form.get("max_level", 5), "Cấp độ tối đa", 1, 10, 5)
    if err:
        flash(err, "danger")
        return redirect(url_for("admin_bp.admin_competencies"))
    criteria = request.form.get("criteria", "").strip()
    icon = request.form.get("icon", "fa-award")

    res = create_competency(code, name, category, description, max_level, criteria, icon)
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("admin_bp.admin_competencies"))


@admin_bp.route("/badges")
@login_required
@role_required("admin")
def admin_badges():
    user = get_current_user()
    from services.portfolio_competency_service import get_all_badges

    badges = get_all_badges()
    recent_awards = query_db(
        """
        SELECT sb.*, b.name as badge_name, b.icon, b.color_gradient, u.full_name as student_name, st.student_code
        FROM student_badges sb
        JOIN digital_badges b ON sb.badge_id = b.id
        JOIN users u ON sb.student_id = u.id
        LEFT JOIN students st ON u.id = st.user_id
        ORDER BY sb.awarded_at DESC LIMIT 20
        """
    )
    return render_template("admin/badges.html", user=user, badges=badges, recent_awards=recent_awards)


@admin_bp.route("/email-queue/run", methods=["POST"])
@login_required
@role_required("admin")
def run_email_queue_endpoint():
    from services.email_service import enqueue_upcoming_deadline_reminders, process_email_queue

    queued_deadlines = enqueue_upcoming_deadline_reminders(hours_ahead=48)
    stats = process_email_queue(limit=100)
    return jsonify({"success": True, "queued_deadlines": queued_deadlines, **stats})


@admin_bp.route("/backup/run", methods=["POST"])
@login_required
@role_required("admin")
def run_scheduled_backup_endpoint():
    from backup_recovery import backup_database

    path = backup_database()
    flash(f"Đã tạo bản sao lưu an toàn: {path}", "success")
    return redirect(url_for("admin_bp.dashboard"))
