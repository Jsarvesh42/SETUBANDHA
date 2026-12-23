from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("register/", views.register_student_view, name="register"),
    path("register/verify/", views.register_verify_otp_view, name="register_verify"),
    path("register/resend/", views.register_resend_otp_view, name="register_resend"),
    path("reviewer-invite/verify/", views.register_teacher_verify_otp_view, name="register_teacher_verify"),
    path("reviewer-invite/resend/", views.register_teacher_resend_otp_view, name="register_teacher_resend"),
    path("reviewer-invite/<str:token>/", views.register_teacher_view, name="register_teacher"),
    path("ta-invite/verify/", views.register_ta_verify_otp_view, name="register_ta_verify"),
    path("ta-invite/resend/", views.register_ta_resend_otp_view, name="register_ta_resend"),
    path("ta-invite/<str:token>/", views.register_ta_view, name="register_ta"),
    path("otp-login/", views.otp_request_view, name="otp_request"),
    path("otp-verify/", views.otp_verify_view, name="otp_verify"),
    path("forgot-password/", views.forgot_password_request_view, name="forgot_password"),
    path("forgot-password/verify/", views.forgot_password_verify_view, name="forgot_password_verify"),
    path("forgot-password/resend/", views.forgot_password_resend_view, name="forgot_password_resend"),
    path("set-password/", views.set_password_view, name="set_password"),
    path("change-password/", views.change_password_view, name="change_password"),
    path("profile/", views.account_details_view, name="profile"),
    path("profile/verify-email/", views.verify_email_change_view, name="verify_email_change"),
    path("profile/resend-email-otp/", views.resend_email_change_otp_view, name="resend_email_change_otp"),
    path("profile/delete/", views.delete_account_view, name="delete_account"),
    path("logout/", views.logout_view, name="logout"),
    path("import-students/", views.import_students_view, name="import_students"),
    path("add-teacher/", views.add_teacher_view, name="add_teacher"),
]
