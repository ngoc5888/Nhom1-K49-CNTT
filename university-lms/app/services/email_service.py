import logging
import os
import smtplib
from email.message import EmailMessage
from flask import current_app, has_app_context
from database import execute_db, query_db

logger = logging.getLogger(__name__)


def send_email(to_email, subject, body_text):
    """
    Send an email via SMTP when configured; otherwise store in in-memory app outbox
    (useful for offline development and automated test assertions without leaking secrets to HTTP).
    """
    mail_server = os.environ.get("MAIL_SERVER", "").strip()
    sender = os.environ.get("MAIL_DEFAULT_SENDER", "noreply@lms.university.edu.vn").strip()

    if mail_server:
        port = int(os.environ.get("MAIL_PORT", 587))
        use_tls = os.environ.get("MAIL_USE_TLS", "1") == "1"
        username = os.environ.get("MAIL_USERNAME", "").strip()
        password = os.environ.get("MAIL_PASSWORD", "")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.set_content(body_text)

        try:
            with smtplib.SMTP(mail_server, port, timeout=10) as server:
                if use_tls:
                    server.starttls()
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
            return True
        except Exception as exc:
            logger.error("SMTP send_email failed: %s", type(exc).__name__)
            return False

    if has_app_context():
        outbox = current_app.extensions.setdefault("mail_outbox", [])
        outbox.append(
            {
                "to": to_email,
                "sender": sender,
                "subject": subject,
                "body": body_text,
            }
        )
    logger.info(
        "Email queued to outbox (SMTP not configured) for recipient domain: %s",
        to_email.split("@")[-1] if "@" in to_email else "unknown",
    )
    return True


def send_password_reset_email(to_email, full_name, reset_url, expire_minutes=30):
    """Send password reset instructions with one-time timed link."""
    subject = "[University LMS] Yêu cầu đặt lại mật khẩu tài khoản"
    body = (
        f"Xin chào {full_name},\n\n"
        "Chúng tôi nhận được yêu cầu đặt lại mật khẩu cho tài khoản của bạn trên hệ thống University LMS.\n"
        f"Vui lòng mở liên kết một lần dưới đây (hiệu lực trong {expire_minutes} phút):\n"
        f"{reset_url}\n\n"
        "Nếu bạn không thực hiện yêu cầu này, vui lòng bỏ qua email này. Mật khẩu hiện tại của bạn vẫn an toàn.\n"
    )
    return send_email(to_email, subject, body)


def send_deadline_reminder_email(to_email, full_name, course_name, item_title, due_date):
    """Send assignment/exam reminder notification email immediately."""
    subject = f"[University LMS] Nhắc nhở hạn nộp - {course_name}"
    body = (
        f"Xin chào {full_name},\n\n"
        f"Học phần: {course_name}\n"
        f"Nội dung: {item_title}\n"
        f"Hạn chót: {due_date}\n\n"
        "Vui lòng đăng nhập hệ thống LMS để hoàn thành đúng thời hạn.\n"
    )
    return send_email(to_email, subject, body)


def enqueue_email(to_email, subject, body_text, category="general", dedup_key=None):
    """Queue an outbound email into `email_queue` (idempotent when `dedup_key` is provided)."""
    if not to_email:
        return None
    if dedup_key:
        existing = query_db("SELECT id FROM email_queue WHERE dedup_key = ?", (dedup_key,), one=True)
        if existing:
            return existing["id"]
    return execute_db(
        """
        INSERT INTO email_queue (to_email, subject, body_text, category, dedup_key, status)
        VALUES (?, ?, ?, ?, ?, 'pending')
        """,
        (to_email, subject, body_text, category, dedup_key),
    )


def enqueue_new_assignment_emails(assignment_id):
    """Enqueue email notifications to all active students enrolled in an assignment's course."""
    assign = query_db(
        """
        SELECT a.id, a.title, a.due_date, c.id as course_id, c.name as course_name, c.code as course_code
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        WHERE a.id = ?
        """,
        (assignment_id,),
        one=True,
    )
    if not assign:
        return 0
    students = query_db(
        """
        SELECT u.id, u.email, u.full_name
        FROM enrollments e
        JOIN users u ON e.student_id = u.id
        WHERE e.course_id = ? AND u.is_active = 1
        """,
        (assign["course_id"],),
    )
    queued = 0
    for st in students:
        dedup = f"new_assign_{assign['id']}_{st['id']}"
        subject = f"[University LMS] Bài tập mới: {assign['title']} ({assign['course_code']})"
        body = (
            f"Xin chào {st['full_name']},\n\n"
            f"Giảng viên vừa giao bài tập mới '{assign['title']}' trong học phần {assign['course_name']}.\n"
            f"Hạn nộp: {assign['due_date']}\n"
            "Vui lòng đăng nhập hệ thống LMS để xem đề và nộp bài.\n"
        )
        enqueue_email(st["email"], subject, body, category="new_assignment", dedup_key=dedup)
        queued += 1
    return queued


def enqueue_grade_published_email(student_id, course_id, grade_summary, item_key="grade"):
    """Enqueue an email notification when a teacher publishes/updates a student's grade."""
    row = query_db(
        """
        SELECT u.email, u.full_name, c.name as course_name, c.code as course_code
        FROM users u, courses c
        WHERE u.id = ? AND c.id = ? AND u.is_active = 1
        """,
        (student_id, course_id),
        one=True,
    )
    if not row:
        return None
    subject = f"[University LMS] Cập nhật điểm - {row['course_name']} ({row['course_code']})"
    body = (
        f"Xin chào {row['full_name']},\n\n"
        f"Kết quả học tập của bạn tại học phần {row['course_name']} vừa được cập nhật:\n"
        f"{grade_summary}\n\n"
        "Vui lòng đăng nhập cổng LMS để xem chi tiết.\n"
    )
    return enqueue_email(row["email"], subject, body, category=f"grade_{item_key}")


def enqueue_upcoming_deadline_reminders(hours_ahead=48):
    """
    Scan assignments due within `hours_ahead` hours for enrolled students who haven't submitted yet,
    and enqueue deduplicated reminder emails.
    """
    upcoming = query_db(
        """
        SELECT a.id as assignment_id, a.title, a.due_date, c.name as course_name,
               u.id as student_id, u.email, u.full_name
        FROM assignments a
        JOIN courses c ON a.course_id = c.id
        JOIN enrollments e ON e.course_id = c.id
        JOIN users u ON e.student_id = u.id
        WHERE u.is_active = 1
          AND datetime(a.due_date) > datetime('now', 'localtime')
          AND datetime(a.due_date) <= datetime('now', 'localtime', ? || ' hours')
          AND NOT EXISTS (
              SELECT 1 FROM submissions s WHERE s.assignment_id = a.id AND s.student_id = u.id
          )
        """,
        (str(int(hours_ahead)),),
    )
    queued = 0
    for item in upcoming:
        dedup = f"deadline_assign_{item['assignment_id']}_{item['student_id']}"
        subject = f"[University LMS] Nhắc nhở sắp hết hạn - {item['course_name']}"
        body = (
            f"Xin chào {item['full_name']},\n\n"
            f"Bài tập '{item['title']}' ({item['course_name']}) sắp hết hạn vào {item['due_date']}.\n"
            "Vui lòng hoàn thành và nộp bài trên LMS trước thời hạn.\n"
        )
        res = enqueue_email(item["email"], subject, body, category="deadline_reminder", dedup_key=dedup)
        if res:
            queued += 1
    return queued


def process_email_queue(limit=50):
    """Dispatch pending emails from `email_queue` via SMTP or dev outbox."""
    pending = query_db(
        "SELECT * FROM email_queue WHERE status = 'pending' AND attempts < 5 ORDER BY id ASC LIMIT ?",
        (limit,),
    )
    sent_count = 0
    failed_count = 0
    for row in pending:
        ok = send_email(row["to_email"], row["subject"], row["body_text"])
        if ok:
            execute_db(
                """
                UPDATE email_queue
                SET status = 'sent', attempts = attempts + 1, sent_at = CURRENT_TIMESTAMP, last_error = ''
                WHERE id = ?
                """,
                (row["id"],),
            )
            sent_count += 1
        else:
            new_attempts = int(row["attempts"] or 0) + 1
            new_status = "failed" if new_attempts >= 5 else "pending"
            execute_db(
                """
                UPDATE email_queue
                SET status = ?, attempts = ?, last_error = 'SMTP delivery failed'
                WHERE id = ?
                """,
                (new_status, new_attempts, row["id"]),
            )
            failed_count += 1
    return {"processed": len(pending), "sent": sent_count, "failed": failed_count}
