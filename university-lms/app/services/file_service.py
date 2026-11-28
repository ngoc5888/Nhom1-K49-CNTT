import os
import uuid
from flask import abort, current_app, send_from_directory
from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx",
    ".txt", ".md", ".csv", ".zip", ".rar", ".7z",
    ".py", ".c", ".cpp", ".java", ".sql",
    ".png", ".jpg", ".jpeg", ".gif", ".mp4", ".webm",
}

FORBIDDEN_EXTENSIONS = {
    ".html", ".htm", ".xhtml", ".js", ".mjs", ".svg",
    ".php", ".asp", ".aspx", ".jsp", ".cgi",
    ".exe", ".dll", ".bat", ".cmd", ".sh", ".ps1", ".vbs", ".msi",
}


def get_extension(filename):
    if not filename or "." not in filename:
        return ""
    return os.path.splitext(filename)[1].lower()


def is_allowed_file(filename):
    ext = get_extension(filename)
    if not ext or ext in FORBIDDEN_EXTENSIONS:
        return False
    return ext in ALLOWED_EXTENSIONS


def save_uploaded_file(file_storage, subdir="general", prefix="file"):
    """
    Validate and securely store an uploaded file OUTSIDE static/ using UUID + secure_filename.
    Returns (stored_rel_path, size_label, error_msg).
    """
    if not file_storage or not file_storage.filename:
        return None, None, None

    orig_name = file_storage.filename
    if not is_allowed_file(orig_name):
        return (
            None,
            None,
            "Định dạng tệp không được phép tải lên! Không chấp nhận tệp thực thi hoặc HTML/JS/SVG.",
        )

    safe_name = secure_filename(orig_name)
    if not safe_name:
        ext = get_extension(orig_name)
        safe_name = f"upload{ext}"

    unique_name = f"{prefix}_{uuid.uuid4().hex}_{safe_name}"
    upload_root = current_app.config["UPLOAD_FOLDER"]
    target_dir = os.path.join(upload_root, subdir)
    os.makedirs(target_dir, exist_ok=True)

    full_path = os.path.join(target_dir, unique_name)
    file_storage.save(full_path)

    size_bytes = os.path.getsize(full_path)
    if size_bytes >= 1024 * 1024:
        size_label = f"{round(size_bytes / (1024 * 1024), 1)} MB"
    else:
        size_label = f"{round(size_bytes / 1024, 1)} KB"

    rel_path = f"{subdir}/{unique_name}"
    return rel_path, size_label, None


def serve_protected_file(stored_path, download_name=None):
    """
    Safely serve a file stored in UPLOAD_FOLDER as an attachment with X-Content-Type-Options: nosniff
    and prevent any path traversal or inline HTML execution.
    """
    if not stored_path:
        abort(404)

    upload_root = os.path.abspath(current_app.config["UPLOAD_FOLDER"])
    # Support legacy seed sample paths gracefully or serve real uploads
    clean_rel = stored_path.lstrip("/")
    if clean_rel.startswith("static/uploads/"):
        # Legacy seeded metadata path (check static fallback ONLY if file physically exists and safe)
        static_candidate = os.path.abspath(os.path.join(current_app.root_path, clean_rel))
        static_uploads = os.path.abspath(os.path.join(current_app.root_path, "static", "uploads"))
        if static_candidate.startswith(static_uploads + os.sep) and os.path.isfile(static_candidate):
            resp = send_from_directory(
                os.path.dirname(static_candidate),
                os.path.basename(static_candidate),
                as_attachment=True,
                download_name=download_name or os.path.basename(static_candidate),
            )
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Content-Security-Policy"] = "default-src 'none'"
            return resp
        abort(404)

    normalized = os.path.normpath(clean_rel)
    if normalized.startswith("..") or os.path.isabs(normalized):
        abort(403)

    target_abs = os.path.abspath(os.path.join(upload_root, normalized))
    if not target_abs.startswith(upload_root + os.sep) or not os.path.isfile(target_abs):
        abort(404)

    resp = send_from_directory(
        os.path.dirname(target_abs),
        os.path.basename(target_abs),
        as_attachment=True,
        download_name=download_name or os.path.basename(target_abs),
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Content-Security-Policy"] = "default-src 'none'"
    return resp
