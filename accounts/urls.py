from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("otp-login/", views.otp_request_view, name="otp_request"),
    path("otp-verify/", views.otp_verify_view, name="otp_verify"),
    path("set-password/", views.set_password_view, name="set_password"),
    path("change-password/", views.change_password_view, name="change_password"),
    path("logout/", views.logout_view, name="logout"),
    path("import-students/", views.import_students_view, name="import_students"),
    path("add-teacher/", views.add_teacher_view, name="add_teacher"),
]
