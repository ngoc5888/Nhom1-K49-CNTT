# 🎓 University LMS — Smart Learning Ecosystem

> **Hệ thống Quản lý Học tập Trực tuyến & Học tập Thông minh Chuẩn Đại học**  
> Nền tảng Python Flask phân quyền 3 cấp (**Admin – Giảng viên – Sinh viên**), bảo mật theo tiêu chuẩn OWASP (CSRF, TOTP 2FA, Rate Limiting, Password Reset Token, Secure Upload, RBAC theo dữ liệu), tích hợp Learning Analytics, AI Gateway RAG, Ngân hàng câu hỏi & Ma trận đề thi (Moodle XML/GIFT), Lịch thông minh, Diễn đàn, E-Portfolio & Open Badges.

---

## 📌 Mục Lục
1. [Yêu cầu & Cài đặt](#-yêu-cầu--cài-đặt)
2. [Cấu hình Bảo mật (.env)](#-cấu-hình-bảo-mật-env)
3. [Tài khoản Kiểm thử](#-tài-khoản-kiểm-thử)
4. [Kiến trúc & Bảo mật đã nâng cấp](#-kiến-trúc--bảo-mật-đã-nâng-cấp)
5. [Cấu trúc Thư mục](#-cấu-trúc-thư-mục)
6. [Kiểm thử Tự động & CI](#-kiểm-thử-tự-động--ci)
7. [Triển khai LAN & Production](#-triển-khai-lan--production)

---

## 🚀 Yêu cầu & Cài đặt

- **Python 3.10+** (đã kiểm thử trên Python 3.13)
- Chạy từ thư mục gốc repository:

```bash
pip install -r requirements.txt
python run.py
```

Hệ thống tự động khởi tạo cơ sở dữ liệu `lms.db` (qua `app/seed.py`) và chạy migration có phiên bản (`app/migrations/`) nếu chưa tồn tại.

---

## 🔐 Cấu hình Bảo mật (`.env`)

Sao chép `.env.example` thành `.env` trước khi chạy:

```bash
cp .env.example .env
```

Sinh khóa `SECRET_KEY` ngẫu nhiên:
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

> [!IMPORTANT]
> Không bao giờ commit file `.env`, `instance/.secret_key`, hoặc file `.db` lên Git. Khi không thiết lập biến môi trường `SECRET_KEY`, ứng dụng tự sinh khóa ngẫu nhiên lưu vào `instance/.secret_key` (đã nằm trong `.gitignore`).

---

## 🔑 Tài khoản Kiểm thử

| Vai trò | Email đăng nhập | Mật khẩu | Ghi chú |
| :--- | :--- | :--- | :--- |
| **Quản trị viên (Admin)** | `admin@example.com` | `admin123` | Hỗ trợ bật TOTP 2FA tại `/profile` |
| **Giảng viên (Teacher)** | `teacher@example.com` | `teacher123` | Phụ trách lớp học phần được phân công |
| **Sinh viên (Student)** | `student@example.com` | `student123` | Đăng nhập bằng Email hoặc Mã SV |

---

## 🛡️ Kiến trúc & Bảo mật đã nâng cấp

1. **Khôi phục mật khẩu an toàn:** `/forgot-password` tạo token ngẫu nhiên dùng một lần (băm SHA-256 trong `password_reset_tokens`, hết hạn sau 30 phút), gửi qua `email_service`, thông báo trung tính không làm lộ tài khoản.
2. **Bảo vệ phiên & Xác thực:** `SECRET_KEY` sinh ngẫu nhiên (không hardcode), cookie `HttpOnly` + `SameSite=Lax`, hỗ trợ TOTP 2FA (`/2fa/verify`), chống brute-force đăng nhập với `Flask-Limiter`.
3. **Chống CSRF toàn diện:** Bật `Flask-WTF CSRFProtect` cho mọi form `POST` và `fetch` API; các thao tác đổi trạng thái/xóa tài khoản Admin chỉ chấp nhận `POST`.
4. **Phân quyền theo dữ liệu & Toàn vẹn điểm (`grade_audit`):** Mọi thao tác giảng viên (sửa điểm 0–10, chấm bài, tạo bài tập, upload học liệu, ngân hàng câu hỏi, ma trận đề, rubric) đều kiểm tra `courses.teacher_id == current_user.id` (403 Forbidden nếu vi phạm). Mọi lần sửa điểm ghi vết cũ/mới vào `grade_audit`.
5. **Thi trực tuyến đúng quy chế (`exam_attempts`):** Kiểm tra sinh viên thuộc lớp học phần, kiểm tra khung giờ `start_time`–`end_time`, lưu thời điểm bắt đầu/hết hạn phía server (từ chối nộp quá giờ), xáo trộn thứ tự câu hỏi và đáp án theo từng sinh viên, `UNIQUE(exam_id, student_id)`.
6. **Upload tệp an toàn ngoài `/static`:** Lưu trong thư mục `uploads/` ngoài `static/` với `secure_filename` + tiền tố UUID, chặn tuyệt đối `.html`, `.js`, `.svg`, tệp thực thi; phục vụ tải về qua `/files/...` với kiểm tra phân quyền, `Content-Disposition: attachment` và `X-Content-Type-Options: nosniff`.
7. **Nộp bài có hạn chót & Lịch sử phiên bản:** Kiểm tra `due_date`/`allow_late`, tự động lưu lịch sử các phiên bản nộp bài trong `process_submissions_history`.
8. **Tích hợp & Chuẩn hóa (P2 & P3):**
   - **AI RAG & Chấm nháp:** Trích xuất PDF (`pypdf`) / Word (`python-docx`) + vector embedding tìm kiếm theo ngữ nghĩa, che dữ liệu cá nhân (PII), và AI chấm nháp Rubric (`ai_rubric_drafts`) chỉ công bố sau khi giảng viên duyệt.
   - **Ngân hàng câu hỏi & Ma trận:** Hỗ trợ nhập/xuất **Moodle XML** và **GIFT**, lắp ghép đề thi 40 câu theo ma trận.
   - **Cộng tác & Hàng đợi Email:** Hàng đợi `email_queue` gửi thông báo bài tập mới, điểm mới, nhắc hạn (`flask process-email-queue`), cùng Lịch iCal và Diễn đàn.
   - **SSO Trường học:** Đăng nhập một lần OAuth2/OIDC (Google Workspace / Microsoft 365) giới hạn theo tên miền trường (`SSO_ALLOWED_DOMAINS`).
   - **Chuẩn quốc tế:** **LTI 1.3 Platform + Sample Tool** (`/.well-known/jwks.json`), **Open Badges 3.0** kèm chữ ký số RS256 xác minh ngoài hệ thống (`/badges/verify/<id>`), **IMS QTI 2.1**, **xAPI**.
   - **Học liệu tương tác & Vận hành:** Theo dõi `%` video/H5P (`material_progress`), phòng học **Jitsi / BigBlueButton** điểm danh tự động (`live_sessions`/`live_attendance`), CSS **Tailwind build cục bộ** (không CDN), **PWA** (`/static/manifest.json`, `/sw.js`), **WCAG 2.2** skip-link & `aria-label`, và đóng gói **Docker + Gunicorn + Nginx + PostgreSQL**.

---

## 📁 Cấu trúc Thư mục

```text
university-lms/
├── .github/workflows/ci.yml        # GitHub Actions CI (pyflakes + pytest)
├── .gitignore
├── .env.example
├── requirements.txt
├── pytest.ini
├── package.json                    # Cấu hình biên dịch Tailwind CSS cục bộ
├── tailwind.config.js
├── Dockerfile
├── docker-compose.yml              # Stack Production: PostgreSQL + Gunicorn + Nginx + Backup
├── nginx/nginx.conf
├── run.py                          # Điểm khởi chạy dev (FLASK_DEBUG mặc định tắt)
├── wsgi.py                         # Entrypoint production cho Gunicorn / WSGI
├── app/
│   ├── __init__.py                 # Application Factory, Security Headers, CSRF, Limiter, CLI
│   ├── extensions.py               # CSRFProtect & Limiter instances
│   ├── forms.py                    # WTForms & Input Validators (0-10, integer bounds)
│   ├── auth.py                     # Session auth & RBAC decorators
│   ├── database.py                 # SQLite helper hỗ trợ override CSDL kiểm thử
│   ├── seed.py                     # Khởi tạo dữ liệu mẫu
│   ├── backup_recovery.py          # Sao lưu & khôi phục an toàn (có giữ lại N bản gần nhất)
│   ├── migrations/                 # Hệ thống migration đánh số (001, 002) & rollback
│   ├── routes/                     # Blueprints: auth, student, teacher, admin, common, api
│   ├── services/                   # Tách tầng nghiệp vụ (auth, grade, exam, file, sso, lti, ...)
│   ├── static/                     # tailwind.min.css, manifest.json, sw.js, icons/ (không chứa upload)
│   └── templates/
├── documentation/                  # Báo cáo phân tích, nâng cấp và DATABASE_SCHEMA_ERD.md
└── tests/                          # Bộ kiểm thử pytest độc lập trên CSDL tạm
    ├── conftest.py
    ├── test_app.py
    ├── test_p2_p3_roadmap.py
    └── test_security_exploits.py
```

---

## 🧪 Kiểm thử Tự động & CI

1. **Phân tích tĩnh (Static Analysis):**
   ```bash
   python -m pyflakes run.py wsgi.py app tests
   ```

2. **Chạy toàn bộ bộ kiểm thử `pytest` (CSDL tạm, an toàn 100%):**
   ```bash
   pytest -v
   ```

3. **Kiểm tra hồi quy & nghiệp vụ trên bản sao tạm:**
   ```bash
   python app/verify_system.py
   python app/test_phase7_acceptance.py
   ```

---

## 🌐 Triển khai LAN & Production

- **Mạng LAN:** `python run.py` lắng nghe trên `0.0.0.0:5000` (tự động hiển thị IP LAN) với `debug=False`. Mở cổng 5000 qua `open_firewall_port5000.bat` nếu dùng Windows Firewall.
- **Production (Docker Compose — Một lệnh khởi chạy):**
  ```bash
  docker compose up -d --build
  ```
  Bao gồm dịch vụ **PostgreSQL 16**, **Gunicorn WSGI (`wsgi:app`)**, **Nginx Reverse Proxy** và dịch vụ **Backup + Email Queue định kỳ**.
- **Biên dịch Tailwind CSS cục bộ khi chỉnh sửa giao diện:**
  ```bash
  npm install && npm run build:css
  ```
- **Tác vụ vận hành CLI:**
  ```bash
  python -m flask --app app process-email-queue
  python -m flask --app app backup-db
  ```
