# Báo cáo Kiểm thử & Đảm bảo Chất lượng (QA Testing Report)

**Phụ trách kiểm thử:** `237480201021-dotcom`  
**Dự án:** University LMS (`Nhom1-K49-CNTT/university-lms`)

---

## 1. Mục tiêu & Nguyên tắc kiểm thử

- **Cô lập dữ liệu tuyệt đối:** Toàn bộ bộ kiểm thử `pytest` sử dụng fixture `tmp_path` (`tests/conftest.py`) để tạo cơ sở dữ liệu SQLite và thư mục upload tạm cho từng test case. Chạy test **không bao giờ ghi hay làm biến đổi `lms.db` thật**.
- **Tự động hóa CI/CD:** Tích hợp GitHub Actions tại gốc repository (`.github/workflows/ci.yml`) tự động chạy phân tích tĩnh (`pyflakes`) và toàn bộ bộ kiểm thử `pytest` kèm báo cáo độ phủ (`pytest-cov`) trên mỗi `push` và `pull_request` vào `main`.
- **Kiểm chứng đầy đủ 5 nhóm lỗ hổng bảo mật** theo biên bản đánh giá kỹ thuật + mở rộng kiểm thử phân quyền (RBAC), REST API v1, quy trình quản trị (Admin) và quy trình dạy–học (Teacher/Student).

---

## 2. Hướng dẫn chạy kiểm thử cục bộ

```powershell
cd university-lms
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt pytest-cov

# 1. Phân tích tĩnh (0 cảnh báo)
python -m pyflakes run.py wsgi.py app tests

# 2. Chạy toàn bộ bộ test tự động kèm báo cáo độ phủ
python -m pytest -v --cov=app --cov-report=term
```

---

## 3. Ma trận bộ kiểm thử (Test Suite Matrix)

| File kiểm thử | Phạm vi kiểm thử | Số test case |
| :--- | :--- | :---: |
| `tests/test_app.py` | Smoke test trang chủ, trang đăng nhập, `/api/v1/system/health` | 3 |
| `tests/test_security_exploits.py` | Kiểm chứng 5 lỗ hổng bảo mật: Quên mật khẩu (token 1 lần + hết hạn), giả mạo cookie `SECRET_KEY`, 2FA TOTP, IDOR sửa điểm & kiểm tra miền `0–10`, upload tệp độc hại (`poc.html`, `.js`, `.svg`), IDOR thi lớp khác + timer + đảo câu hỏi, CSRF, rate-limit `429`, nộp muộn, Moodle XML/GIFT | 11 |
| `tests/test_p2_p3_roadmap.py` | RAG PDF/DOCX + PII scrubbing, AI Rubric Draft (phải GV duyệt), ma trận 40 câu & cảnh báo sớm, hàng đợi email, School SSO, LTI 1.3 + Open Badges 3.0, H5P/Jitsi, Tailwind cục bộ & PWA | 8 |
| `tests/test_rbac_matrix.py` | Ma trận phân quyền RBAC trên 30+ route (khách ẩn danh -> `/login`, sinh viên bị chặn `/admin/*` và `/teacher/*`, giảng viên bị chặn `/admin/*` và `/student/*`) + kiểm tra chế độ Bảo trì & Khóa hệ thống | 33 |
| `tests/test_admin_workflows.py` | Vòng đời CRUD tài khoản (validation trùng email, lệch mật khẩu, sửa, khóa/mở khóa, chống tự khóa/tự xóa, xóa mềm GV đang dạy lớp), quản lý đào tạo (Khoa/Ngành/Môn), broadcast thông báo, báo cáo/thống kê/export | 2 |
| `tests/test_api_v1.py` | Toàn bộ REST API `/api/v1/*`: `401` chưa đăng nhập, `403` sai quyền/khác lớp, phân trang & tìm kiếm khóa học theo role, audit logs, cập nhật cấu hình hệ thống | 2 |
| `tests/test_student_teacher_e2e.py` | Quy trình E2E sinh viên & giảng viên: toàn bộ trang chính, Smart Calendar + xuất `.ics`, diễn đàn thảo luận (tạo chủ đề, bình luận, upvote, phân quyền ghim bài), tạo đề thi & thêm câu hỏi | 2 |
| **Tổng cộng** | **Toàn bộ hệ thống (cô lập DB tạm)** | **61** |

---

## 4. Kết quả đối chiếu trước & sau khi mở rộng QA

| Chỉ số | Trước mở rộng QA | Sau mở rộng QA | Ghi chú |
| :--- | :---: | :---: | :--- |
| Cảnh báo `pyflakes` | 0 | **0** | Không có import/biến thừa hay lỗi cú pháp |
| Tổng số test `pytest` | 22 | **61** | Tăng +39 test case (+177%) |
| Độ phủ `app/routes/admin_routes.py` | 27% | **78%** | +51% |
| Độ phủ `app/routes/api_routes.py` | 37% | **98%** | +61% |
| Độ phủ `app/services/admin_service.py` | 7% | **75%** | +68% |
| Độ phủ `app/services/adaptive_service.py` | 5% | **63%** | +58% |
| Độ phủ `app/services/analytics_service.py` | 34% | **77%** | +43% |
| Độ phủ tổng toàn `app/` | 39% | **53%+** | Đã bao gồm các script legacy `app/test_phase*.py` |
| GitHub Actions CI tại gốc repo | Chưa chạy (nằm sai thư mục) | **Đã kích hoạt** | `.github/workflows/ci.yml` ở root repo |

---

## 5. Xác minh 5 lỗ hổng bảo mật từ biên bản đánh giá

1. **Quên mật khẩu (`POST /forgot-password`)**: Đã xác minh không reset mật khẩu admin về `demo123`, không rò rỉ email tồn tại, sử dụng token một lần có thời hạn (`test_forgot_password_does_not_reset_admin_or_leak_existence`, `test_password_reset_token_one_time_and_expiry`).
2. **Giả mạo phiên (`SECRET_KEY`)**: Đã xác minh cookie ký bằng khóa cũ bị từ chối truy cập `/admin/users` (`test_hardcoded_secret_key_session_forgery_rejected`).
3. **IDOR sửa điểm & kiểm tra miền điểm**: Đã xác minh giáo viên khác lớp bị chặn `403`, điểm `100` / `-2` / chuỗi rỗng bị chặn `400`, và mọi lần sửa điểm hợp lệ đều ghi vết `grade_audit` (`test_teacher_cannot_modify_other_teacher_course_and_grade_bounds`).
4. **Upload tệp độc hại (`poc.html`)**: Đã xác minh `.html`, `.js`, `.svg` bị chặn `400`; tệp hợp lệ lưu ngoài `/static/` và tải về với `Content-Disposition: attachment` + `X-Content-Type-Options: nosniff` (`test_malicious_html_upload_blocked_and_submissions_protected`).
5. **IDOR thi lớp khác (`GET /student/exam/<id>/take`)**: Đã tạo fixture có đề thi thuộc lớp chưa ghi danh và xác minh truy cập/nộp bài đều bị chặn `403` (`test_exam_enrollment_timer_expiry_and_shuffling`).
