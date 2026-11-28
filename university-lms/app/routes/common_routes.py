from datetime import datetime, timezone
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_from_directory, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from auth import get_current_user, login_required
from database import execute_db, query_db
from extensions import csrf
from forms import parse_bounded_float, parse_bounded_int
from services.auth_service import (
    disable_user_2fa,
    generate_totp_secret,
    get_totp_uri,
    get_user_2fa,
    is_course_teacher,
    is_student_enrolled,
    save_user_2fa_secret,
    verify_totp_code,
)
from services.file_service import serve_protected_file

common_bp = Blueprint("common_bp", __name__)


@common_bp.route("/notifications")
@login_required
def notifications():
    user = get_current_user()
    action = request.args.get("action")
    if action == "mark_all_read":
        execute_db("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (user["id"],))
        flash("Đã đánh dấu tất cả thông báo là đã đọc.", "success")
        return redirect(url_for("common_bp.notifications"))

    all_notifs = query_db("SELECT * FROM notifications WHERE user_id = ? ORDER BY created_at DESC", (user["id"],))
    return render_template("common/notifications.html", notifications=all_notifs)


@common_bp.route("/notification/<int:notif_id>/read")
@login_required
def read_notification(notif_id):
    user = get_current_user()
    notif = query_db("SELECT * FROM notifications WHERE id = ? AND user_id = ?", (notif_id, user["id"]), one=True)
    if notif:
        execute_db("UPDATE notifications SET is_read = 1 WHERE id = ?", (notif_id,))
        if notif["link"] and notif["link"] != "#" and notif["link"].startswith("/"):
            return redirect(notif["link"])
    return redirect(url_for("common_bp.notifications"))


@common_bp.route("/notification/<int:notif_id>/delete", methods=["GET", "POST"])
@login_required
def delete_notification(notif_id):
    user = get_current_user()
    execute_db("DELETE FROM notifications WHERE id = ? AND user_id = ?", (notif_id, user["id"]))
    flash("Đã xóa thông báo.", "info")
    return redirect(url_for("common_bp.notifications"))


# =====================================================================
# SECURE FILE DOWNLOAD ROUTES (Authorized & Non-Inline Attachment)
# =====================================================================

def _can_access_course(user, course_id):
    if user["role"] == "admin":
        return True
    if user["role"] == "teacher":
        return is_course_teacher(user["id"], course_id)
    return is_student_enrolled(user["id"], course_id)


@common_bp.route("/files/material/<int:material_id>")
@login_required
def download_material(material_id):
    user = get_current_user()
    mat = query_db("SELECT * FROM materials WHERE id = ?", (material_id,), one=True)
    if not mat:
        abort(404)
    if not _can_access_course(user, mat["course_id"]):
        abort(403)
    fp = (mat["file_path"] or "").strip()
    if fp.startswith(("http://", "https://")):
        return redirect(fp)
    return serve_protected_file(fp)


@common_bp.route("/files/assignment/<int:assignment_id>")
@login_required
def download_assignment_file(assignment_id):
    user = get_current_user()
    assignment = query_db("SELECT * FROM assignments WHERE id = ?", (assignment_id,), one=True)
    if not assignment:
        abort(404)
    if not _can_access_course(user, assignment["course_id"]):
        abort(403)
    fp = (assignment["file_path"] or "").strip()
    if fp.startswith(("http://", "https://")):
        return redirect(fp)
    return serve_protected_file(fp)


@common_bp.route("/files/submission/<int:submission_id>")
@login_required
def download_submission_file(submission_id):
    user = get_current_user()
    sub = query_db(
        """
        SELECT s.*, a.course_id
        FROM submissions s
        JOIN assignments a ON s.assignment_id = a.id
        WHERE s.id = ?
        """,
        (submission_id,),
        one=True,
    )
    if not sub:
        abort(404)

    allowed = (
        user["role"] == "admin"
        or sub["student_id"] == user["id"]
        or (user["role"] == "teacher" and is_course_teacher(user["id"], sub["course_id"]))
    )
    if not allowed:
        abort(403)

    fp = (sub["file_path"] or "").strip()
    if fp.startswith(("http://", "https://")):
        return redirect(fp)
    return serve_protected_file(fp)


@common_bp.route("/files/submission-version/<int:history_id>")
@login_required
def download_submission_version_file(history_id):
    user = get_current_user()
    hist = query_db(
        """
        SELECT h.*, a.course_id
        FROM process_submissions_history h
        JOIN assignments a ON h.assignment_id = a.id
        WHERE h.id = ?
        """,
        (history_id,),
        one=True,
    )
    if not hist:
        abort(404)
    allowed = (
        user["role"] == "admin"
        or hist["student_id"] == user["id"]
        or (user["role"] == "teacher" and is_course_teacher(user["id"], hist["course_id"]))
    )
    if not allowed:
        abort(403)
    fp = (hist["file_path"] or "").strip()
    if fp.startswith(("http://", "https://")):
        return redirect(fp)
    return serve_protected_file(fp)


# =====================================================================
# PROFILE & 2FA MANAGEMENT
# =====================================================================

@common_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = get_current_user()

    student_details = None
    teacher_details = None
    if user["role"] == "student":
        student_details = query_db(
            """
            SELECT s.*, c.name as class_name, m.name as major_name, d.name as dept_name
            FROM students s
            LEFT JOIN student_classes c ON s.student_class_id = c.id
            LEFT JOIN majors m ON s.major_id = m.id
            LEFT JOIN departments d ON s.department_id = d.id
            WHERE s.user_id = ?
            """,
            (user["id"],),
            one=True,
        )
    elif user["role"] == "teacher":
        teacher_details = query_db(
            """
            SELECT t.*, d.name as dept_name
            FROM teachers t
            LEFT JOIN departments d ON t.department_id = d.id
            WHERE t.user_id = ?
            """,
            (user["id"],),
            one=True,
        )

    if request.method == "POST":
        action = request.form.get("action")

        if action == "update_info":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()
            if not full_name:
                flash("Họ tên không được để trống.", "danger")
                return redirect(url_for("common_bp.profile"))
            execute_db("UPDATE users SET full_name = ?, phone = ? WHERE id = ?", (full_name, phone, user["id"]))
            flash("Cập nhật thông tin cá nhân thành công!", "success")
            return redirect(url_for("common_bp.profile"))

        elif action == "change_password":
            old_pass = request.form.get("old_password", "").strip()
            new_pass = request.form.get("new_password", "").strip()
            confirm_pass = request.form.get("confirm_password", "").strip()

            if not check_password_hash(user["password_hash"], old_pass):
                flash("Mật khẩu hiện tại không chính xác.", "danger")
            elif new_pass != confirm_pass:
                flash("Mật khẩu mới không trùng khớp.", "danger")
            elif len(new_pass) < 6:
                flash("Mật khẩu mới phải có ít nhất 6 ký tự.", "danger")
            else:
                new_hash = generate_password_hash(new_pass)
                execute_db("UPDATE users SET password_hash = ? WHERE id = ?", (new_hash, user["id"]))
                flash("Đổi mật khẩu thành công!", "success")
            return redirect(url_for("common_bp.profile"))

        elif action == "setup_2fa":
            secret = generate_totp_secret()
            save_user_2fa_secret(user["id"], secret, enabled=0)
            flash("Đã khởi tạo khóa bí mật 2FA. Vui lòng nhập mã 6 chữ số để kích hoạt.", "info")
            return redirect(url_for("common_bp.profile"))

        elif action == "enable_2fa":
            code = request.form.get("totp_code", "").strip()
            two_fa = get_user_2fa(user["id"])
            if not two_fa:
                flash("Chưa có cấu hình 2FA. Vui lòng bấm Thiết lập 2FA trước.", "danger")
            elif verify_totp_code(two_fa["secret"], code):
                save_user_2fa_secret(user["id"], two_fa["secret"], enabled=1)
                flash("Đã bật xác thực 2 lớp (TOTP 2FA) thành công!", "success")
            else:
                flash("Mã TOTP không chính xác. Vui lòng thử lại.", "danger")
            return redirect(url_for("common_bp.profile"))

        elif action == "disable_2fa":
            disable_user_2fa(user["id"])
            flash("Đã tắt xác thực 2 lớp (2FA).", "info")
            return redirect(url_for("common_bp.profile"))

    two_fa = get_user_2fa(user["id"])
    totp_uri = get_totp_uri(two_fa["secret"], user["email"]) if two_fa else None

    return render_template(
        "common/profile.html",
        user=user,
        student_details=student_details,
        teacher_details=teacher_details,
        two_fa=two_fa,
        totp_uri=totp_uri,
    )


@common_bp.route("/maintenance")
def maintenance():
    return render_template("common/maintenance.html")


@common_bp.route("/system-locked")
def system_locked():
    return render_template("common/system_locked.html")


@common_bp.route("/portfolio/<int:student_id>")
def public_portfolio(student_id):
    from services.portfolio_competency_service import get_public_portfolio_by_user_id

    portfolio_data = get_public_portfolio_by_user_id(student_id)
    if not portfolio_data:
        return render_template("common/public_portfolio_not_found.html"), 404
    return render_template("common/public_portfolio.html", portfolio=portfolio_data)


# =====================================================================
# PHASE 7: SMART CALENDAR, DISCUSSION FORUM, GROUP WORKSPACE & INTEROP
# =====================================================================

@common_bp.route("/calendar")
@login_required
def calendar_view():
    user = get_current_user()
    from services.ecosystem_service import get_user_calendar_events

    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    events = get_user_calendar_events(user["id"], user["role"], course_id=cid)

    if user["role"] == "student":
        user_courses = query_db(
            "SELECT c.id, c.code, c.name FROM enrollments e JOIN courses c ON e.course_id = c.id WHERE e.student_id = ?",
            (user["id"],),
        )
    elif user["role"] == "teacher":
        user_courses = query_db("SELECT id, code, name FROM courses WHERE teacher_id = ?", (user["id"],))
    else:
        user_courses = query_db("SELECT id, code, name FROM courses LIMIT 50")

    return render_template(
        "calendar/smart_calendar.html",
        user=user,
        events=events,
        user_courses=user_courses,
        selected_course_id=cid,
    )


@common_bp.route("/api/calendar/events", methods=["GET", "POST"])
@login_required
def api_calendar_events():
    user = get_current_user()
    from services.ecosystem_service import create_calendar_event, get_user_calendar_events

    if request.method == "POST":
        data = request.get_json(silent=True) or request.form
        title = (data.get("title") or "").strip()
        start_time = (data.get("start_time") or "").strip()
        end_time = (data.get("end_time") or "").strip() or None
        raw_cid = data.get("course_id")
        cid = int(raw_cid) if raw_cid and str(raw_cid).isdigit() else None
        description = (data.get("description") or "").strip()
        event_type = data.get("event_type", "personal")
        color = data.get("color", "#6366f1")
        res = create_calendar_event(user["id"], title, start_time, end_time, cid, description, event_type, color)
        return jsonify(res)

    course_id = request.args.get("course_id")
    cid = int(course_id) if course_id and course_id.isdigit() else None
    events = get_user_calendar_events(user["id"], user["role"], course_id=cid)
    return jsonify({"success": True, "events": events})


@common_bp.route("/api/calendar/events/<int:event_id>", methods=["DELETE", "POST"])
@login_required
def api_delete_calendar_event(event_id):
    user = get_current_user()
    from services.ecosystem_service import delete_calendar_event

    res = delete_calendar_event(event_id, user["id"])
    return jsonify(res)


@common_bp.route("/calendar/export.ics")
@login_required
def calendar_export_ics():
    user = get_current_user()
    from services.ecosystem_service import export_calendar_ics
    from flask import Response

    ics_content = export_calendar_ics(user["id"], user["role"])
    return Response(
        ics_content,
        mimetype="text/calendar",
        headers={"Content-Disposition": "attachment; filename=lms_calendar.ics"},
    )


@common_bp.route("/courses/<int:course_id>/discussions")
@login_required
def course_discussions_view(course_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_course_discussions

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        flash("Bạn không có quyền truy cập diễn đàn của môn học này.", "danger")
        return redirect(url_for("common_bp.notifications"))

    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if not course:
        flash("Lớp học phần không tồn tại.", "danger")
        return redirect(url_for("common_bp.notifications"))

    search = request.args.get("q", "").strip()
    tag = request.args.get("tag", "").strip()
    discussions = get_course_discussions(course_id, search=search or None, tag=tag or None)
    return render_template(
        "discussion/course_discussions.html",
        user=user,
        course=course,
        discussions=discussions,
        search_query=search,
        selected_tag=tag,
    )


@common_bp.route("/courses/<int:course_id>/discussions/create", methods=["POST"])
@login_required
def create_discussion_endpoint(course_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, create_discussion_topic

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        flash("Bạn không có quyền đăng thảo luận trong môn này.", "danger")
        return redirect(url_for("common_bp.notifications"))

    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    tags_raw = request.form.get("tags", "").strip()
    is_pinned = 1 if (request.form.get("is_pinned") and user["role"] in ["teacher", "admin"]) else 0

    res = create_discussion_topic(course_id, user["id"], title, content, is_pinned=is_pinned, tags=tags_raw)
    if res.get("success"):
        flash(res.get("message"), "success")
        return redirect(url_for("common_bp.discussion_detail_view", discussion_id=res["discussion_id"]))
    flash(res.get("message"), "danger")
    return redirect(url_for("common_bp.course_discussions_view", course_id=course_id))


@common_bp.route("/discussions/<int:discussion_id>")
@login_required
def discussion_detail_view(discussion_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_discussion_detail

    topic = get_discussion_detail(discussion_id)
    if not topic:
        flash("Chủ đề thảo luận không tồn tại.", "danger")
        return redirect(url_for("common_bp.notifications"))

    if not can_access_course_forum(user["id"], topic["course_id"], user["role"]):
        flash("Bạn không có quyền xem thảo luận của môn học này.", "danger")
        return redirect(url_for("common_bp.notifications"))

    return render_template("discussion/discussion_detail.html", user=user, topic=topic)


@common_bp.route("/discussions/<int:discussion_id>/comment", methods=["POST"])
@login_required
def add_discussion_comment_endpoint(discussion_id):
    user = get_current_user()
    from services.ecosystem_service import add_discussion_comment, can_access_course_forum, get_discussion_detail

    topic = get_discussion_detail(discussion_id)
    if not topic or not can_access_course_forum(user["id"], topic["course_id"], user["role"]):
        flash("Không có quyền gửi phản hồi.", "danger")
        return redirect(url_for("common_bp.notifications"))

    content = request.form.get("content", "").strip()
    res = add_discussion_comment(discussion_id, user["id"], content)
    if res.get("success"):
        flash("Đã gửi câu trả lời thành công!", "success")
    else:
        flash(res.get("message", "Lỗi gửi câu trả lời"), "danger")
    return redirect(url_for("common_bp.discussion_detail_view", discussion_id=discussion_id))


@common_bp.route("/discussions/<int:discussion_id>/upvote", methods=["POST"])
@login_required
def upvote_discussion_endpoint(discussion_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_discussion_detail, upvote_discussion

    topic = get_discussion_detail(discussion_id)
    if not topic or not can_access_course_forum(user["id"], topic["course_id"], user["role"]):
        return jsonify({"success": False, "message": "Không có quyền."}), 403
    res = upvote_discussion(discussion_id)
    return jsonify(res)


@common_bp.route("/discussions/comments/<int:comment_id>/accept", methods=["POST"])
@login_required
def accept_comment_endpoint(comment_id):
    user = get_current_user()
    from services.ecosystem_service import toggle_accepted_answer

    res = toggle_accepted_answer(comment_id, user["id"])
    return jsonify(res)


@common_bp.route("/discussions/<int:discussion_id>/pin", methods=["POST"])
@login_required
def pin_discussion_endpoint(discussion_id):
    user = get_current_user()
    if user["role"] not in ["teacher", "admin"]:
        return jsonify({"success": False, "message": "Chỉ giảng viên mới có quyền ghim thông báo."}), 403
    from services.ecosystem_service import toggle_pin_discussion

    res = toggle_pin_discussion(discussion_id, user["id"])
    return jsonify(res)


@common_bp.route("/courses/<int:course_id>/groups")
@login_required
def course_groups_view(course_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_course_groups

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        flash("Bạn không có quyền truy cập không gian nhóm của môn học này.", "danger")
        return redirect(url_for("common_bp.notifications"))

    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    group_data = get_course_groups(course_id, current_user_id=user["id"])
    return render_template(
        "group/group_workspace.html",
        user=user,
        course=course,
        groups=group_data["groups"],
        user_group_id=group_data["user_group_id"],
    )


@common_bp.route("/courses/<int:course_id>/groups/create", methods=["POST"])
@login_required
def create_group_endpoint(course_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, create_course_group

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        flash("Bạn không thuộc môn học này.", "danger")
        return redirect(url_for("common_bp.notifications"))

    name = request.form.get("name", "").strip()
    description = request.form.get("description", "").strip()
    topic_name = request.form.get("topic_name", "").strip()
    max_members, err = parse_bounded_int(request.form.get("max_members", 5), "Số thành viên tối đa", 2, 50, 5)
    if err:
        flash(err, "danger")
        return redirect(url_for("common_bp.course_groups_view", course_id=course_id))

    res = create_course_group(course_id, name, description, leader_id=user["id"], max_members=max_members, topic_name=topic_name)
    if res.get("success"):
        flash(res.get("message"), "success")
        return redirect(url_for("common_bp.group_detail_view", group_id=res["group_id"]))
    flash(res.get("message"), "danger")
    return redirect(url_for("common_bp.course_groups_view", course_id=course_id))


@common_bp.route("/groups/<int:group_id>")
@login_required
def group_detail_view(group_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_group_detail

    group_data = get_group_detail(group_id, current_user_id=user["id"])
    if not group_data:
        flash("Nhóm học tập không tồn tại.", "danger")
        return redirect(url_for("common_bp.notifications"))
    if not can_access_course_forum(user["id"], group_data["course_id"], user["role"]):
        abort(403)

    return render_template("group/group_detail.html", user=user, group=group_data)


@common_bp.route("/groups/<int:group_id>/join", methods=["POST"])
@login_required
def join_group_endpoint(group_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, get_group_detail, join_course_group

    group = get_group_detail(group_id, user["id"])
    if not group or not can_access_course_forum(user["id"], group["course_id"], user["role"]):
        abort(403)
    res = join_course_group(group_id, user["id"])
    flash(res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("common_bp.group_detail_view", group_id=group_id))


@common_bp.route("/groups/<int:group_id>/leave", methods=["POST"])
@login_required
def leave_group_endpoint(group_id):
    user = get_current_user()
    from services.ecosystem_service import get_group_detail, leave_course_group

    group = get_group_detail(group_id, user["id"])
    cid = group["course_id"] if group else 1
    res = leave_course_group(group_id, user["id"])
    flash(res.get("message"), "info")
    return redirect(url_for("common_bp.course_groups_view", course_id=cid))


@common_bp.route("/groups/<int:group_id>/tasks/add", methods=["POST"])
@login_required
def add_group_task_endpoint(group_id):
    user = get_current_user()
    from services.ecosystem_service import create_group_task, get_group_detail

    group = get_group_detail(group_id, user["id"])
    if not group or (user["role"] != "admin" and not group.get("is_member")):
        abort(403)
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    raw_assigned = request.form.get("assigned_to")
    assigned_to = int(raw_assigned) if raw_assigned and raw_assigned.isdigit() else None
    due_date = request.form.get("due_date", "").strip() or None
    priority = request.form.get("priority", "MEDIUM")

    res = create_group_task(group_id, title, description, assigned_to=assigned_to, due_date=due_date, priority=priority, created_by=user["id"])
    flash("Đã giao nhiệm vụ mới cho nhóm!" if res.get("success") else res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("common_bp.group_detail_view", group_id=group_id))


@common_bp.route("/groups/tasks/<int:task_id>/update-status", methods=["POST"])
@login_required
def update_group_task_endpoint(task_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum, update_group_task_status

    task = query_db(
        "SELECT gt.*, cg.course_id FROM group_tasks gt JOIN course_groups cg ON gt.group_id = cg.id WHERE gt.id = ?",
        (task_id,),
        one=True,
    )
    if not task or not can_access_course_forum(user["id"], task["course_id"], user["role"]):
        return jsonify({"success": False, "message": "Không có quyền."}), 403

    data = request.get_json(silent=True) or request.form
    status = data.get("status", "DONE")
    progress_pct, err = parse_bounded_float(data.get("progress_pct"), "Tiến độ", 0.0, 100.0, 100.0)
    if err:
        return jsonify({"success": False, "message": err}), 400
    res = update_group_task_status(task_id, status, progress_pct)
    return jsonify(res)


@common_bp.route("/groups/<int:group_id>/resources/add", methods=["POST"])
@login_required
def add_group_resource_endpoint(group_id):
    user = get_current_user()
    from services.ecosystem_service import add_group_resource, get_group_detail

    group = get_group_detail(group_id, user["id"])
    if not group or (user["role"] != "admin" and not group.get("is_member")):
        abort(403)
    title = request.form.get("title", "").strip()
    url_or_path = request.form.get("url_or_path", "").strip()
    resource_type = request.form.get("resource_type", "link")
    notes = request.form.get("notes", "").strip()

    res = add_group_resource(group_id, user["id"], title, resource_type=resource_type, url_or_path=url_or_path, notes=notes)
    flash("Đã thêm tài liệu chia sẻ thành công!" if res.get("success") else res.get("message"), "success" if res.get("success") else "danger")
    return redirect(url_for("common_bp.group_detail_view", group_id=group_id))


# INTEROPERABILITY APIS
@common_bp.route("/api/v1/interop/exams/<int:exam_id>/qti.xml")
def interop_export_qti_xml(exam_id):
    from flask import Response
    from services.ecosystem_service import export_exam_to_qti_xml

    xml = export_exam_to_qti_xml(exam_id)
    if not xml:
        return Response("<error>Đề thi không tồn tại</error>", status=404, mimetype="application/xml")
    return Response(xml, mimetype="application/xml", headers={"Content-Disposition": f"attachment; filename=exam_{exam_id}_qti.xml"})


@common_bp.route("/api/v1/interop/badges/<int:student_badge_id>.json")
def interop_export_open_badges(student_badge_id):
    from services.ecosystem_service import export_badge_open_badges_json_ld

    base_url = request.host_url.rstrip("/")
    data = export_badge_open_badges_json_ld(student_badge_id, base_url=base_url)
    if not data:
        return jsonify({"error": "Huy hiệu không tồn tại"}), 404
    return jsonify(data)


@common_bp.route("/api/v1/interop/xapi/statements", methods=["POST", "GET"])
def interop_xapi_endpoint():
    if request.method == "GET":
        return jsonify({"status": "active", "standard": "xAPI / ADL Tin Can 1.0.3", "lrs_endpoint": "/api/v1/interop/xapi/statements"})
    payload = request.get_json(silent=True) or {}
    return jsonify({
        "success": True,
        "statement_id": f"xapi_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
        "received": bool(payload is not None),
    })


# OPEN BADGES 3.0 + PORTABLE PORTFOLIO EXPORT
@common_bp.route("/api/v1/interop/badges/<int:student_badge_id>/ob3.json")
def interop_export_open_badges_30(student_badge_id):
    from services.ecosystem_service import export_badge_open_badges_30

    base_url = request.host_url.rstrip("/")
    data = export_badge_open_badges_30(student_badge_id, base_url=base_url)
    if not data:
        return jsonify({"error": "Huy hiệu không tồn tại"}), 404
    return jsonify(data)


@common_bp.route("/api/v1/interop/badges/<int:student_badge_id>/verify")
def interop_verify_open_badges_30(student_badge_id):
    from services.ecosystem_service import export_badge_open_badges_30, verify_open_badges_30

    base_url = request.host_url.rstrip("/")
    vc = export_badge_open_badges_30(student_badge_id, base_url=base_url)
    if not vc:
        return jsonify({"valid": False, "error": "Chứng chỉ huy hiệu không tồn tại"}), 404
    return jsonify(verify_open_badges_30(vc))


@common_bp.route("/badges/verify/<int:student_badge_id>")
def verify_badge_page(student_badge_id):
    from services.ecosystem_service import export_badge_open_badges_30, verify_open_badges_30

    base_url = request.host_url.rstrip("/")
    vc = export_badge_open_badges_30(student_badge_id, base_url=base_url)
    if not vc:
        abort(404)
    result = verify_open_badges_30(vc)
    return render_template("common/verify_badge.html", vc=vc, result=result, student_badge_id=student_badge_id)


@common_bp.route("/portfolio/<int:student_id>/export")
def export_public_portfolio(student_id):
    from services.ecosystem_service import export_badge_open_badges_30
    from services.portfolio_competency_service import get_public_portfolio_by_user_id

    portfolio = get_public_portfolio_by_user_id(student_id)
    if not portfolio:
        return jsonify({"error": "Hồ sơ không tồn tại hoặc đang đặt chế độ riêng tư."}), 404

    base_url = request.host_url.rstrip("/")
    verifiable_badges = [
        export_badge_open_badges_30(b["id"], base_url=base_url)
        for b in portfolio.get("badges", [])
    ]
    grades_rows = query_db(
        """
        SELECT c.code as course_code, c.name as course_name, g.total_score, g.letter_grade
        FROM grades g
        JOIN courses c ON g.course_id = c.id
        WHERE g.student_id = ?
        ORDER BY c.id DESC
        """,
        (student_id,),
    )
    export_doc = {
        "schema": "university-lms-portfolio/v1",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "student": {
            "id": student_id,
            "full_name": portfolio.get("full_name"),
            "student_code": portfolio.get("student_code"),
            "major_name": portfolio.get("major_name"),
            "department_name": portfolio.get("department_name"),
            "headline": portfolio.get("headline"),
            "bio": portfolio.get("bio"),
        },
        "grades_summary": [dict(r) for r in grades_rows],
        "competency_summary": portfolio.get("competency_profile", {}).get("summary", {}),
        "portfolio_items": portfolio.get("items", []),
        "verifiable_badges_ob3": [b for b in verifiable_badges if b],
    }
    return jsonify(export_doc)


# LTI 1.3 PLATFORM & BUILT-IN SAMPLE TOOL
@common_bp.route("/.well-known/jwks.json")
def lti_jwks():
    from services.lti_service import get_jwks_document

    return jsonify(get_jwks_document())


@common_bp.route("/courses/<int:course_id>/lti", methods=["GET", "POST"])
@login_required
def course_lti_tools(course_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum
    from services.lti_service import ensure_sample_lti_tool, register_lti_tool

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        abort(403)
    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    if not course:
        abort(404)

    base_url = request.host_url.rstrip("/")
    if request.method == "POST":
        if user["role"] not in ("teacher", "admin") or (user["role"] == "teacher" and course["teacher_id"] != user["id"]):
            abort(403)
        name = request.form.get("name", "").strip()
        client_id = request.form.get("client_id", "").strip()
        deployment_id = request.form.get("deployment_id", f"deploy-{course_id}").strip()
        target_link_uri = request.form.get("target_link_uri", "").strip()
        if not name or not client_id or not target_link_uri:
            flash("Vui lòng nhập đầy đủ Tên, Client ID và Target Link URI cho công cụ LTI 1.3.", "danger")
        else:
            res = register_lti_tool(
                course_id,
                name,
                client_id,
                deployment_id,
                oidc_auth_url=request.form.get("oidc_auth_url", target_link_uri).strip(),
                target_link_uri=target_link_uri,
                jwks_url=request.form.get("jwks_url", "").strip(),
                created_by=user["id"],
            )
            flash(res["message"], "success")
        return redirect(url_for("common_bp.course_lti_tools", course_id=course_id))

    tools = ensure_sample_lti_tool(course_id, course["teacher_id"], base_url=base_url)
    return render_template("common/lti_tools.html", user=user, course=course, tools=tools)


@common_bp.route("/courses/<int:course_id>/lti/launch/<int:tool_id>", methods=["POST"])
@login_required
def launch_lti_tool(course_id, tool_id):
    user = get_current_user()
    from services.ecosystem_service import can_access_course_forum
    from services.lti_service import create_lti_launch_token

    if not can_access_course_forum(user["id"], course_id, user["role"]):
        abort(403)
    course = query_db("SELECT * FROM courses WHERE id = ?", (course_id,), one=True)
    tool = query_db("SELECT * FROM lti_tools WHERE id = ? AND course_id = ?", (tool_id, course_id), one=True)
    if not course or not tool:
        abort(404)

    base_url = request.host_url.rstrip("/")
    id_token = create_lti_launch_token(user, course, tool, base_url=base_url)
    return render_template("common/lti_launch_post.html", tool=tool, id_token=id_token)


@common_bp.route("/lti/sample-tool/launch", methods=["POST", "GET"])
@csrf.exempt
def sample_lti_tool_launch():
    from services.lti_service import verify_lti_launch_token

    id_token = request.form.get("id_token") or request.args.get("id_token") or ""
    if not id_token:
        return jsonify({"error": "Thiếu id_token LTI 1.3."}), 400
    try:
        claims = verify_lti_launch_token(id_token)
    except Exception as exc:
        return jsonify({"error": f"Xác thực LTI 1.3 thất bại: {exc}"}), 403
    return render_template("common/lti_sample_tool.html", claims=claims)


@common_bp.route("/sw.js")
def pwa_service_worker():
    import os

    css_dir = os.path.join(current_app.root_path, "static")
    resp = send_from_directory(css_dir, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp
