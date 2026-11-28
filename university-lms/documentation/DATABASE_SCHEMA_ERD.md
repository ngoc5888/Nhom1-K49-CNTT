# Đặc Tả Cơ Sở Dữ Liệu & Sơ Đồ ERD — University LMS

Tài liệu mô tả cấu trúc quan hệ chuẩn hóa của hệ thống **University LMS (65 bảng)** bao gồm phân hệ lõi đào tạo, phân hệ Smart Learning / AI / Analytics / Portfolio và các bảng bảo mật – toàn vẹn dữ liệu từ Migration `001`.

---

## 1. Sơ Đồ Quan Hệ Thực Thể (Mermaid ERD — Cốt Lõi & Bảo Mật)

```mermaid
erDiagram
    departments ||--o{ majors : "has"
    majors ||--o{ student_classes : "contains"
    departments ||--o{ subjects : "offers"
    departments ||--o{ teachers : "employs"
    users ||--o| students : "profile"
    users ||--o| teachers : "profile"
    users ||--o{ password_reset_tokens : "resets"
    users ||--o| user_2fa : "secures"
    student_classes ||--o{ students : "groups"

    subjects ||--o{ courses : "instantiates"
    users ||--o{ courses : "teaches"
    courses ||--o{ enrollments : "registers"
    users ||--o{ enrollments : "attends"

    courses ||--o{ materials : "provides"
    courses ||--o{ assignments : "assigns"
    assignments ||--o{ submissions : "receives"
    assignments ||--o{ process_submissions_history : "versions"
    submissions ||--o{ rubric_evaluations : "graded_by"

    courses ||--o{ exams : "conducts"
    exams ||--o{ questions : "contains"
    exams ||--o{ exam_attempts : "tracks_time"
    exams ||--o{ exam_results : "records_score"

    courses ||--o{ grades : "summarizes"
    grades ||--o{ grade_audit : "audits"
    users ||--o{ audit_logs : "performs"
```

---

## 2. Phân Biệt Các Thực Thể Đào Tạo Trọng Yếu

| Thực thể | Bảng | Ý nghĩa & Quan hệ |
| :--- | :--- | :--- |
| **Lớp sinh hoạt** | `student_classes` | Lớp hành chính cố định theo khóa/ngành (VD: `K49 CNTT`), liên kết với `students.student_class_id`. |
| **Lớp học phần** | `courses` | Lớp giảng dạy một môn học cụ thể trong học kỳ/năm học do đúng 1 giảng viên (`courses.teacher_id`) phụ trách. |
| **Đăng ký học phần** | `enrollments` | Quan hệ N-N giữa Sinh viên (`users.id`) và Lớp học phần (`courses.id`). Là căn cứ kiểm tra quyền RBAC của sinh viên. |
| **Giảng viên phụ trách** | `courses.teacher_id` | Khóa ngoại gắn quyền sở hữu lớp học phần. Mọi route sửa điểm, chấm bài, học liệu, đề thi đều đối chiếu `courses.teacher_id = current_user.id`. |

---

## 3. Các Bảng Bảo Mật & Kiểm Soát Toàn Vẹn (Migration `001`)

| STT | Tên bảng | Mô tả & Cột chính |
| :---: | :--- | :--- |
| 1 | `schema_migrations` | Theo dõi phiên bản migration đã áp dụng (`version`, `name`, `applied_at`). |
| 2 | `password_reset_tokens` | Token đặt lại mật khẩu băm SHA-256 (`user_id`, `token_hash`, `expires_at`, `used_at`), dùng một lần, hết hạn sau 30 phút. |
| 3 | `user_2fa` | Lưu khóa bí mật TOTP RFC-6238 cho xác thực 2 bước (`user_id`, `secret`, `is_enabled`, `enabled_at`). |
| 4 | `grade_audit` | Nhật ký bất biến ghi lại mọi thay đổi điểm số (`course_id`, `student_id`, `teacher_id`, `action`, `old_values_json`, `new_values_json`, `old_total`, `new_total`, `created_at`). |
| 5 | `exam_attempts` | Ghi nhận phiên làm bài thi phía server (`exam_id`, `student_id`, `started_at`, `expires_at`, `question_order_json`, `option_order_json`, `status`), ràng buộc `UNIQUE(exam_id, student_id)`. |

---

## 4. Nhóm Các Bảng Hệ Sinh Thái Đầy Đủ (65 Bảng)

- **Lõi đào tạo (21 bảng):** `users`, `departments`, `majors`, `student_classes`, `students`, `teachers`, `subjects`, `courses`, `enrollments`, `materials`, `assignments`, `submissions`, `exams`, `questions`, `exam_results`, `grades`, `notifications`, `academic_years`, `semesters`, `system_settings`, `announcements`.
- **Nền tảng & Bảo mật (8 bảng):** `audit_logs`, `learning_activities`, `login_history`, `schema_migrations`, `password_reset_tokens`, `user_2fa`, `grade_audit`, `exam_attempts`.
- **Phân tích & AI (5 bảng):** `student_interventions`, `ai_conversations`, `ai_messages`, `ai_document_chunks`, `ai_usage_logs`.
- **Học tập thích ứng & Tự học (5 bảng):** `course_topics`, `student_topic_progress`, `study_notes`, `study_flashcards`, `study_sessions`.
- **Khảo thí thông minh & Lập trình (12 bảng):** `question_bank`, `assessment_matrices`, `matrix_items`, `adaptive_test_sessions`, `adaptive_test_answers`, `process_submissions_history`, `rubrics`, `rubric_criteria`, `rubric_evaluations`, `coding_problems`, `coding_test_cases`, `coding_submissions`.
- **Năng lực, E-Portfolio & Huy hiệu (7 bảng):** `competencies`, `competency_mappings`, `student_competencies`, `student_portfolios`, `portfolio_items`, `digital_badges`, `student_badges`.
- **Cộng tác hệ sinh thái (7 bảng):** `calendar_events`, `course_discussions`, `discussion_comments`, `course_groups`, `group_members`, `group_tasks`, `group_resources`.
- **Nâng cấp P2 & P3 — Migration `002` (7 bảng + cột bổ sung):**
  - `ai_rubric_drafts`: lưu điểm/nhận xét nháp từ AI (trạng thái `draft`, chỉ cập nhật `submissions.score` khi giảng viên duyệt `approved`).
  - `email_queue`: hàng đợi gửi email tự động (`new_assignment`, `grade_*`, `deadline_reminder` chống trùng qua `dedup_key`).
  - `lti_tools`, `lti_nonces`: đăng ký công cụ LTI 1.3 theo lớp và lưu nonce một lần chống replay.
  - `material_progress`: theo dõi `%` xem video, H5P score và trạng thái hoàn thành theo sinh viên.
  - `live_sessions`, `live_attendance`: lịch phòng học Jitsi / BigBlueButton và điểm danh tự động.
  - Cột bổ sung: `ai_document_chunks.embedding_json`, `student_interventions.ml_risk_score` / `outcome_accurate` / `advisor_closed_at`, `users.sso_provider` / `sso_subject`, `materials.content_type` / `h5p_embed_url` / `duration_seconds`.
