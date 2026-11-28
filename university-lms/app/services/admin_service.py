from database import query_db


def get_admin_dashboard_summary():
    """Aggregate KPI counts and chart data for Admin Dashboard."""
    counts = {
        "total_students": query_db("SELECT COUNT(*) as count FROM users WHERE role = 'student'", one=True)["count"],
        "total_teachers": query_db("SELECT COUNT(*) as count FROM users WHERE role = 'teacher'", one=True)["count"],
        "total_departments": query_db("SELECT COUNT(*) as count FROM departments", one=True)["count"],
        "total_majors": query_db("SELECT COUNT(*) as count FROM majors", one=True)["count"],
        "total_subjects": query_db("SELECT COUNT(*) as count FROM subjects", one=True)["count"],
        "total_student_classes": query_db("SELECT COUNT(*) as count FROM student_classes", one=True)["count"],
        "total_courses": query_db("SELECT COUNT(*) as count FROM courses", one=True)["count"],
        "total_active_users": query_db("SELECT COUNT(*) as count FROM users WHERE is_active = 1", one=True)["count"],
        "total_locked_users": query_db("SELECT COUNT(*) as count FROM users WHERE is_active = 0", one=True)["count"],
        "total_notifications": query_db("SELECT COUNT(*) as count FROM notifications", one=True)["count"],
        "total_academic_years": query_db("SELECT COUNT(*) as count FROM academic_years", one=True)["count"],
        "total_semesters": query_db("SELECT COUNT(*) as count FROM semesters", one=True)["count"],
        "total_materials": query_db("SELECT COUNT(*) as count FROM materials", one=True)["count"],
        "total_assignments": query_db("SELECT COUNT(*) as count FROM assignments", one=True)["count"],
    }

    major_stats = query_db(
        """
        SELECT m.name as major_name, COUNT(s.user_id) as student_count
        FROM majors m
        LEFT JOIN students s ON m.id = s.major_id
        GROUP BY m.id
        """
    )

    dept_stats = query_db(
        """
        SELECT d.name as dept_name, COUNT(c.id) as course_count
        FROM departments d
        LEFT JOIN subjects sub ON d.id = sub.department_id
        LEFT JOIN courses c ON sub.id = c.subject_id
        GROUP BY d.id
        """
    )

    recent_users = query_db("SELECT * FROM users ORDER BY created_at DESC LIMIT 6")
    return counts, major_stats, dept_stats, recent_users


def get_filtered_users_and_stats(role_filter="", status_filter="", dept_filter="", search=""):
    """Fetch filtered user roster along with role/status breakdown counters."""
    query = """
        SELECT u.*,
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
        WHERE 1=1
    """
    params = []

    if role_filter in ["student", "teacher", "admin"]:
        query += " AND u.role = ?"
        params.append(role_filter)
    if status_filter in ["0", "1"]:
        query += " AND u.is_active = ?"
        params.append(int(status_filter))
    if dept_filter and dept_filter.isdigit():
        query += " AND (s.department_id = ? OR t.department_id = ?)"
        params.extend([int(dept_filter), int(dept_filter)])
    if search:
        query += """ AND (
            u.full_name LIKE ? OR
            u.email LIKE ? OR
            u.phone LIKE ? OR
            s.student_code LIKE ? OR
            t.teacher_code LIKE ? OR
            sc.name LIKE ?
        )"""
        p = f"%{search}%"
        params.extend([p, p, p, p, p, p])

    query += " ORDER BY u.id DESC"
    users_list = query_db(query, params)

    stats = {
        "total": query_db("SELECT COUNT(*) as c FROM users", one=True)["c"],
        "student": query_db("SELECT COUNT(*) as c FROM users WHERE role = 'student'", one=True)["c"],
        "teacher": query_db("SELECT COUNT(*) as c FROM users WHERE role = 'teacher'", one=True)["c"],
        "admin": query_db("SELECT COUNT(*) as c FROM users WHERE role = 'admin'", one=True)["c"],
        "active": query_db("SELECT COUNT(*) as c FROM users WHERE is_active = 1", one=True)["c"],
        "locked": query_db("SELECT COUNT(*) as c FROM users WHERE is_active = 0", one=True)["c"],
    }
    return users_list, stats


def build_admin_reports_context(academic_year="", semester="", dept_id="", major_id=""):
    """Compute multi-filter training statistics and Chart.js datasets for Admin Reports."""
    academic_years = query_db("SELECT * FROM academic_years ORDER BY start_year ASC")
    semesters = query_db("SELECT * FROM semesters ORDER BY id ASC")
    departments = query_db("SELECT * FROM departments ORDER BY id ASC")
    majors = query_db("SELECT * FROM majors ORDER BY id ASC")

    grade_query = """
        SELECT g.*, u.full_name, st.student_code,
               d.name as dept_name, m.name as major_name,
               c.name as course_name, c.code as course_code, c.academic_year, c.semester
        FROM grades g
        JOIN courses c ON g.course_id = c.id
        JOIN subjects sub ON c.subject_id = sub.id
        JOIN users u ON g.student_id = u.id
        LEFT JOIN students st ON u.id = st.user_id
        LEFT JOIN departments d ON st.department_id = d.id
        LEFT JOIN majors m ON st.major_id = m.id
        WHERE 1=1
    """
    params = []
    if academic_year:
        grade_query += " AND c.academic_year = ?"
        params.append(academic_year)
    if semester:
        grade_query += " AND c.semester LIKE ?"
        params.append(f"%{semester}%")
    if dept_id and dept_id.isdigit():
        grade_query += " AND (st.department_id = ? OR sub.department_id = ?)"
        params.extend([int(dept_id), int(dept_id)])
    if major_id and major_id.isdigit():
        grade_query += " AND st.major_id = ?"
        params.append(int(major_id))
    grade_query += " ORDER BY g.total_score DESC"
    filtered_grades = query_db(grade_query, params)

    sv_sql = """
        SELECT s.*, u.full_name
        FROM students s
        JOIN users u ON s.user_id = u.id
        WHERE 1=1
    """
    sv_params = []
    if dept_id and dept_id.isdigit():
        sv_sql += " AND s.department_id = ?"
        sv_params.append(int(dept_id))
    if major_id and major_id.isdigit():
        sv_sql += " AND s.major_id = ?"
        sv_params.append(int(major_id))
    total_students_count = len(query_db(sv_sql, sv_params))

    gv_sql = "SELECT t.* FROM teachers t WHERE 1=1"
    gv_params = []
    if dept_id and dept_id.isdigit():
        gv_sql += " AND t.department_id = ?"
        gv_params.append(int(dept_id))
    total_teachers_count = len(query_db(gv_sql, gv_params))

    sub_sql = "SELECT sub.* FROM subjects sub WHERE 1=1"
    sub_params = []
    if dept_id and dept_id.isdigit():
        sub_sql += " AND sub.department_id = ?"
        sub_params.append(int(dept_id))
    subjects_list = query_db(sub_sql, sub_params)
    total_subjects_count = len(subjects_list)
    avg_credits = round(sum(s["credits"] for s in subjects_list) / len(subjects_list), 1) if subjects_list else 0.0

    sc_sql = "SELECT sc.* FROM student_classes sc JOIN majors m ON sc.major_id = m.id WHERE 1=1"
    sc_params = []
    if dept_id and dept_id.isdigit():
        sc_sql += " AND m.department_id = ?"
        sc_params.append(int(dept_id))
    if major_id and major_id.isdigit():
        sc_sql += " AND sc.major_id = ?"
        sc_params.append(int(major_id))
    total_classes_count = len(query_db(sc_sql, sc_params))

    cr_sql = "SELECT c.* FROM courses c JOIN subjects sub ON c.subject_id = sub.id WHERE 1=1"
    cr_params = []
    if academic_year:
        cr_sql += " AND c.academic_year = ?"
        cr_params.append(academic_year)
    if semester:
        cr_sql += " AND c.semester LIKE ?"
        cr_params.append(f"%{semester}%")
    if dept_id and dept_id.isdigit():
        cr_sql += " AND sub.department_id = ?"
        cr_params.append(int(dept_id))
    total_courses_count = len(query_db(cr_sql, cr_params))

    total_grades_count = len(filtered_grades)
    if total_grades_count > 0:
        valid_scores = [g["total_score"] for g in filtered_grades if g["total_score"] is not None]
        avg_gpa = round(sum(valid_scores) / len(valid_scores), 2) if valid_scores else 0.0
        passed_count = sum(1 for g in filtered_grades if g["total_score"] is not None and g["total_score"] >= 5.0)
        failed_count = sum(1 for g in filtered_grades if g["total_score"] is not None and g["total_score"] < 5.0)
        pass_rate = round((passed_count / total_grades_count) * 100, 1)
        fail_rate = round((failed_count / total_grades_count) * 100, 1)
        rank_excellent = sum(1 for g in filtered_grades if g["total_score"] is not None and g["total_score"] >= 8.5)
        rank_good = sum(1 for g in filtered_grades if g["total_score"] is not None and 7.0 <= g["total_score"] < 8.5)
        rank_fair = sum(1 for g in filtered_grades if g["total_score"] is not None and 5.5 <= g["total_score"] < 7.0)
        rank_average = sum(1 for g in filtered_grades if g["total_score"] is not None and 4.0 <= g["total_score"] < 5.5)
        rank_poor = sum(1 for g in filtered_grades if g["total_score"] is not None and g["total_score"] < 4.0)
    else:
        avg_gpa = pass_rate = fail_rate = 0.0
        passed_count = failed_count = rank_excellent = rank_good = rank_fair = rank_average = rank_poor = 0

    chart1_labels = [d["name"] for d in departments]
    chart1_data = [query_db("SELECT COUNT(*) as c FROM students WHERE department_id = ?", (d["id"],), one=True)["c"] for d in departments]
    chart2_labels = [m["name"] for m in majors]
    chart2_data = [query_db("SELECT COUNT(*) as c FROM students WHERE major_id = ?", (m["id"],), one=True)["c"] for m in majors]
    chart3_labels = [y["code"] for y in academic_years]
    chart3_data = [query_db("SELECT COUNT(DISTINCT e.student_id) as c FROM enrollments e JOIN courses c ON e.course_id = c.id WHERE c.academic_year = ?", (y["code"],), one=True)["c"] for y in academic_years]
    chart4_labels = [d["name"] for d in departments]
    chart4_data = [query_db("SELECT COUNT(*) as c FROM teachers WHERE department_id = ?", (d["id"],), one=True)["c"] for d in departments]
    chart5_labels = chart1_labels
    chart5_data = chart1_data
    chart6_labels = chart1_labels
    chart6_data = [query_db("SELECT COUNT(*) as c FROM student_classes sc JOIN majors m ON sc.major_id = m.id WHERE m.department_id = ?", (d["id"],), one=True)["c"] for d in departments]
    chart7_labels = [s["name"] for s in semesters]
    chart7_data = [query_db("SELECT COUNT(DISTINCT e.student_id) as c FROM enrollments e JOIN courses c ON e.course_id = c.id WHERE c.semester LIKE ?", (f"%{s['name']}%",), one=True)["c"] for s in semesters]

    return dict(
        academic_years=academic_years,
        semesters=semesters,
        departments=departments,
        majors=majors,
        current_year=academic_year,
        current_semester=semester,
        current_dept=dept_id,
        current_major=major_id,
        filtered_grades=filtered_grades,
        total_students_count=total_students_count,
        total_teachers_count=total_teachers_count,
        total_subjects_count=total_subjects_count,
        avg_credits=avg_credits,
        total_classes_count=total_classes_count,
        total_courses_count=total_courses_count,
        total_grades_count=total_grades_count,
        avg_gpa=avg_gpa,
        passed_count=passed_count,
        failed_count=failed_count,
        pass_rate=pass_rate,
        fail_rate=fail_rate,
        rank_excellent=rank_excellent,
        rank_good=rank_good,
        rank_fair=rank_fair,
        rank_average=rank_average,
        rank_poor=rank_poor,
        chart1_labels=chart1_labels,
        chart1_data=chart1_data,
        chart2_labels=chart2_labels,
        chart2_data=chart2_data,
        chart3_labels=chart3_labels,
        chart3_data=chart3_data,
        chart4_labels=chart4_labels,
        chart4_data=chart4_data,
        chart5_labels=chart5_labels,
        chart5_data=chart5_data,
        chart6_labels=chart6_labels,
        chart6_data=chart6_data,
        chart7_labels=chart7_labels,
        chart7_data=chart7_data,
    )
