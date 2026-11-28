import re
from database import execute_db, query_db
from services.activity_service import track_activity


def record_material_progress(material_id, student_id, progress_pct, video_position_sec=0, h5p_score=None, h5p_max_score=None):
    """
    Track student progress (% video watched or H5P interactive completion) for a material.
    Enforces course enrollment RBAC.
    """
    mat = query_db("SELECT id, course_id, title FROM materials WHERE id = ?", (material_id,), one=True)
    if not mat:
        return {"success": False, "status_code": 404, "message": "Học liệu không tồn tại."}

    enrolled = query_db(
        "SELECT id FROM enrollments WHERE course_id = ? AND student_id = ?",
        (mat["course_id"], student_id),
        one=True,
    )
    if not enrolled:
        return {"success": False, "status_code": 403, "message": "Bạn chưa ghi danh lớp học phần này."}

    pct = round(min(100.0, max(0.0, float(progress_pct or 0.0))), 1)
    pos = max(0, int(video_position_sec or 0))
    existing = query_db(
        "SELECT progress_pct, completed FROM material_progress WHERE material_id = ? AND student_id = ?",
        (material_id, student_id),
        one=True,
    )
    if existing:
        pct = max(pct, float(existing["progress_pct"] or 0.0))
        completed = 1 if (existing["completed"] == 1 or pct >= 90.0 or h5p_score is not None) else 0
    else:
        completed = 1 if (pct >= 90.0 or h5p_score is not None) else 0

    execute_db(
        """
        INSERT INTO material_progress (material_id, student_id, progress_pct, video_position_sec, h5p_score, h5p_max_score, completed, last_accessed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(material_id, student_id) DO UPDATE SET
            progress_pct = excluded.progress_pct,
            video_position_sec = excluded.video_position_sec,
            h5p_score = COALESCE(excluded.h5p_score, material_progress.h5p_score),
            h5p_max_score = COALESCE(excluded.h5p_max_score, material_progress.h5p_max_score),
            completed = excluded.completed,
            last_accessed_at = CURRENT_TIMESTAMP
        """,
        (material_id, student_id, pct, pos, h5p_score, h5p_max_score, completed),
    )

    track_activity(
        student_id,
        mat["course_id"],
        "MATERIAL_PROGRESS",
        material_id,
        {"progress_pct": pct, "completed": completed, "h5p_score": h5p_score},
    )
    return {
        "success": True,
        "status_code": 200,
        "progress_pct": pct,
        "completed": completed,
        "message": f"Đã lưu tiến độ học liệu: {pct}%.",
    }


def create_live_session(course_id, title, provider, scheduled_at, duration_minutes, created_by):
    """Schedule a Jitsi Meet or BigBlueButton live session for a course."""
    prov = provider if provider in ("jitsi", "bigbluebutton") else "jitsi"
    slug = re.sub(r"[^a-zA-Z0-9]+", "", f"HPU2LMS_{course_id}_{title}")[:32] or f"HPU2Room{course_id}"
    room_name = f"{slug}_{course_id}"
    if prov == "jitsi":
        meeting_url = f"https://meet.jit.si/{room_name}"
    else:
        meeting_url = f"https://demo.bigbluebutton.org/rooms/{room_name}"

    sid = execute_db(
        """
        INSERT INTO live_sessions (course_id, title, provider, room_name, meeting_url, scheduled_at, duration_minutes, created_by)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (course_id, title.strip(), prov, room_name, meeting_url, scheduled_at, int(duration_minutes or 90), created_by),
    )
    return {"success": True, "session_id": sid, "meeting_url": meeting_url, "message": f"Đã tạo phòng học trực tuyến '{title}'!"}


def record_live_attendance(session_id, student_id, add_seconds=60, status="present"):
    """Automatically record or update student attendance when joining a live online session."""
    sess = query_db("SELECT * FROM live_sessions WHERE id = ?", (session_id,), one=True)
    if not sess:
        return {"success": False, "status_code": 404, "message": "Buổi học không tồn tại."}

    enrolled = query_db(
        "SELECT id FROM enrollments WHERE course_id = ? AND student_id = ?",
        (sess["course_id"], student_id),
        one=True,
    )
    if not enrolled:
        return {"success": False, "status_code": 403, "message": "Bạn chưa ghi danh lớp học phần này."}

    sec = max(1, int(add_seconds or 60))
    st = status if status in ("present", "late", "absent") else "present"
    execute_db(
        """
        INSERT INTO live_attendance (session_id, student_id, duration_seconds, status, joined_at, last_ping_at)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT(session_id, student_id) DO UPDATE SET
            duration_seconds = live_attendance.duration_seconds + excluded.duration_seconds,
            status = excluded.status,
            last_ping_at = CURRENT_TIMESTAMP
        """,
        (session_id, student_id, sec, st),
    )
    track_activity(student_id, sess["course_id"], "LIVE_SESSION_ATTENDANCE", session_id, {"provider": sess["provider"]})
    att = query_db(
        "SELECT * FROM live_attendance WHERE session_id = ? AND student_id = ?",
        (session_id, student_id),
        one=True,
    )
    return {"success": True, "status_code": 200, "attendance": dict(att) if att else None}


def get_course_engagement_report(course_id):
    """Aggregate material completion progress and live session attendance for teachers."""
    materials = query_db("SELECT id, title, file_type, content_type FROM materials WHERE course_id = ? ORDER BY id DESC", (course_id,))
    sessions = query_db("SELECT * FROM live_sessions WHERE course_id = ? ORDER BY id DESC", (course_id,))
    students = query_db(
        """
        SELECT u.id, u.full_name, u.email, st.student_code
        FROM enrollments e
        JOIN users u ON e.student_id = u.id
        LEFT JOIN students st ON u.id = st.user_id
        WHERE e.course_id = ?
        ORDER BY u.full_name ASC
        """,
        (course_id,),
    )

    progress_rows = query_db(
        """
        SELECT mp.*
        FROM material_progress mp
        JOIN materials m ON mp.material_id = m.id
        WHERE m.course_id = ?
        """,
        (course_id,),
    )
    prog_map = {(r["student_id"], r["material_id"]): dict(r) for r in progress_rows}

    att_rows = query_db(
        """
        SELECT la.*
        FROM live_attendance la
        JOIN live_sessions ls ON la.session_id = ls.id
        WHERE ls.course_id = ?
        """,
        (course_id,),
    )
    att_map = {(r["student_id"], r["session_id"]): dict(r) for r in att_rows}

    student_summaries = []
    for stu in students:
        sid = stu["id"]
        mat_items = [prog_map.get((sid, m["id"])) for m in materials]
        avg_prog = round(
            sum((it["progress_pct"] if it else 0.0) for it in mat_items) / len(materials), 1
        ) if materials else 0.0
        completed_cnt = sum(1 for it in mat_items if it and it["completed"] == 1)
        attended_cnt = sum(1 for s in sessions if (sid, s["id"]) in att_map)
        student_summaries.append(
            {
                "student_id": sid,
                "full_name": stu["full_name"],
                "student_code": stu["student_code"] or f"SV{sid}",
                "avg_progress_pct": avg_prog,
                "completed_materials": completed_cnt,
                "total_materials": len(materials),
                "attended_sessions": attended_cnt,
                "total_sessions": len(sessions),
            }
        )

    session_summaries = []
    for sess in sessions:
        cnt = sum(1 for stu in students if (stu["id"], sess["id"]) in att_map)
        sd = dict(sess)
        sd["attendance_count"] = cnt
        sd["enrolled_count"] = len(students)
        session_summaries.append(sd)

    return {
        "materials": [dict(m) for m in materials],
        "sessions": session_summaries,
        "student_summaries": student_summaries,
    }
