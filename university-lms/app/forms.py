import math
from wtforms import Form, StringField, PasswordField, FloatField, IntegerField, TextAreaField, SelectField
from wtforms.validators import DataRequired, Length, NumberRange, Optional, Regexp


def parse_bounded_float(raw_value, field_name="Giá trị", min_val=0.0, max_val=10.0, default=None):
    """Safely parse and bound-check a floating point form field without throwing ValueError."""
    if raw_value is None or (isinstance(raw_value, str) and raw_value.strip() == ""):
        if default is not None:
            return default, None
        return None, f"{field_name} không được để trống."
    try:
        val = float(str(raw_value).strip())
    except (ValueError, TypeError):
        return None, f"{field_name} phải là số hợp lệ."
    if math.isnan(val) or math.isinf(val):
        return None, f"{field_name} không hợp lệ."
    if val < min_val or val > max_val:
        return None, f"{field_name} phải nằm trong khoảng từ {min_val:g} đến {max_val:g}."
    return val, None


def parse_bounded_int(raw_value, field_name="Giá trị", min_val=0, max_val=100000, default=None):
    """Safely parse and bound-check an integer form field without throwing ValueError."""
    if raw_value is None or (isinstance(raw_value, str) and raw_value.strip() == ""):
        if default is not None:
            return default, None
        return None, f"{field_name} không được để trống."
    try:
        val = int(str(raw_value).strip())
    except (ValueError, TypeError):
        return None, f"{field_name} phải là số nguyên hợp lệ."
    if val < min_val or val > max_val:
        return None, f"{field_name} phải nằm trong khoảng từ {min_val} đến {max_val}."
    return val, None


class LoginForm(Form):
    email = StringField("Email / Mã SV", validators=[DataRequired("Vui lòng nhập Email hoặc Mã sinh viên.")])
    password = PasswordField("Mật khẩu", validators=[DataRequired("Vui lòng nhập mật khẩu.")])


class ForgotPasswordForm(Form):
    email = StringField("Email", validators=[
        DataRequired("Vui lòng nhập địa chỉ Email."),
        Regexp(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", message="Địa chỉ Email không hợp lệ."),
    ])


class ResetPasswordForm(Form):
    new_password = PasswordField("Mật khẩu mới", validators=[
        DataRequired("Vui lòng nhập mật khẩu mới."),
        Length(min=6, max=128, message="Mật khẩu mới phải từ 6 đến 128 ký tự."),
    ])
    confirm_password = PasswordField("Xác nhận mật khẩu", validators=[
        DataRequired("Vui lòng xác nhận mật khẩu mới."),
    ])


class GradeUpdateForm(Form):
    course_id = IntegerField("Lớp học phần", validators=[DataRequired(), NumberRange(min=1)])
    student_id = IntegerField("Sinh viên", validators=[DataRequired(), NumberRange(min=1)])
    a1_score = FloatField("Điểm A1", validators=[NumberRange(min=0.0, max=10.0, message="Điểm A1 phải từ 0 đến 10.")])
    a2_score = FloatField("Điểm A2", validators=[NumberRange(min=0.0, max=10.0, message="Điểm A2 phải từ 0 đến 10.")])
    a3_score = FloatField("Điểm A3", validators=[NumberRange(min=0.0, max=10.0, message="Điểm A3 phải từ 0 đến 10.")])


class SubmissionGradeForm(Form):
    score = FloatField("Điểm số", validators=[
        DataRequired("Vui lòng nhập điểm số."),
        NumberRange(min=0.0, max=10.0, message="Điểm chấm bài phải từ 0 đến 10."),
    ])
    feedback = TextAreaField("Nhận xét", validators=[Optional(), Length(max=2000)])


class CreateExamForm(Form):
    course_id = IntegerField("Lớp học phần", validators=[DataRequired("Vui lòng chọn lớp học phần."), NumberRange(min=1)])
    title = StringField("Tiêu đề", validators=[DataRequired("Vui lòng nhập tiêu đề."), Length(min=2, max=200)])
    description = TextAreaField("Mô tả", validators=[Optional(), Length(max=2000)])
    duration_minutes = IntegerField("Thời lượng (phút)", validators=[
        DataRequired("Vui lòng nhập thời gian làm bài."),
        NumberRange(min=1, max=300, message="Thời lượng thi phải từ 1 đến 300 phút."),
    ])


class AddQuestionForm(Form):
    question_text = TextAreaField("Nội dung câu hỏi", validators=[DataRequired("Vui lòng nhập nội dung câu hỏi.")])
    question_type = SelectField("Loại câu hỏi", choices=[("single", "Một đáp án"), ("multiple", "Nhiều đáp án"), ("true_false", "Đúng/Sai")], default="single")
    points = FloatField("Điểm", validators=[NumberRange(min=0.1, max=100.0, message="Điểm câu hỏi phải từ 0.1 đến 100.")], default=2.0)
    correct_option = IntegerField("Đáp án đúng", validators=[NumberRange(min=0, max=3, message="Chỉ số đáp án phải từ 0 đến 3.")], default=0)
