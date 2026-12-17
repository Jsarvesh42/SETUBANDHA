from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.urls import reverse

from .backends import find_user_by_identifier
from .forms import (
    OTPRequestForm,
    OTPVerifyForm,
    PasswordLoginForm,
    SetInitialPasswordForm,
    StudentCSVImportForm,
    StyledPasswordChangeForm,
    TeacherCreateForm,
)
from .models import EmailOTP, User
from .utils import import_students_from_csv, send_otp_email


def _require_coordinator(user):
    if not user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")


def _get_portal_mode(request):
    portal = (
        request.POST.get("portal")
        or request.GET.get("portal")
        or request.COOKIES.get("setubandha_portal")
        or "student"
    ).strip().lower()
    return "staff" if portal == "staff" else "student"


def _portal_mismatch_context(user, portal, identifier=""):
    if not user:
        return None
    if portal == "student" and user.role != User.Role.STUDENT:
        target_portal = "staff"
        msg = "This is a Faculty / Coordinator account. Switch to Staff Login to continue."
        label = "Switch to Staff Login →"
    elif portal == "staff" and user.role == User.Role.STUDENT:
        target_portal = "student"
        msg = "Scholar accounts must sign in through Student Login."
        label = "Switch to Student Login →"
    else:
        return None

    query = urlencode({"portal": target_portal, "identifier": identifier})
    return {
        "mismatch_message": msg,
        "mismatch_switch_url": f"{reverse('accounts:login')}?{query}",
        "mismatch_switch_label": label,
    }


def login_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    portal = _get_portal_mode(request)
    initial_id = request.GET.get("identifier", "").strip()
    pw_form = PasswordLoginForm(request.POST or None, initial={"identifier": initial_id} if initial_id else None)
    otp_form = OTPRequestForm(initial={"identifier": initial_id} if initial_id else None)

    if request.method == "POST":
        if pw_form.is_valid():
            identifier = pw_form.cleaned_data["identifier"]
            password = pw_form.cleaned_data["password"]
            candidate = find_user_by_identifier(identifier)
            mismatch = _portal_mismatch_context(candidate, portal, identifier)
            if mismatch:
                return render(
                    request,
                    "accounts/login.html",
                    {
                        "pw_form": pw_form,
                        "otp_form": otp_form,
                        "active_tab": "password",
                        "portal": portal,
                        **mismatch,
                    },
                )

            if candidate and candidate.must_set_password and not candidate.has_usable_password():
                messages.warning(
                    request,
                    "First-time login detected. Please use 'Login with Email OTP' to verify your email and set a password.",
                )
                return redirect(f"{reverse('accounts:otp_request')}?portal={portal}")

            user = authenticate(request, username=identifier, password=password)
            if user is not None:
                login(request, user)
                resp = redirect("accounts:set_password" if user.must_set_password else "reviews:dashboard")
                resp.set_cookie("setubandha_portal", portal, max_age=30 * 24 * 3600, samesite="Lax")
                return resp
            messages.error(request, "Invalid Enrollment ID / Email or password.")

    return render(
        request,
        "accounts/login.html",
        {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "password", "portal": portal},
    )


def otp_request_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    portal = _get_portal_mode(request)
    otp_form = OTPRequestForm(request.POST or None)
    pw_form = PasswordLoginForm()

    if request.method == "POST" and otp_form.is_valid():
        identifier = otp_form.cleaned_data["identifier"]
        user = find_user_by_identifier(identifier)
        if not user or not user.is_active:
            messages.error(
                request,
                "No active account found for that Enrollment ID or Email. Please contact your coordinator.",
            )
            return render(
                request,
                "accounts/login.html",
                {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp", "portal": portal},
            )

        mismatch = _portal_mismatch_context(user, portal, identifier)
        if mismatch:
            return render(
                request,
                "accounts/login.html",
                {
                    "pw_form": pw_form,
                    "otp_form": otp_form,
                    "active_tab": "otp",
                    "portal": portal,
                    **mismatch,
                },
            )

        allowed, wait_seconds = EmailOTP.can_send_new(user)
        if not allowed:
            messages.warning(request, f"Please wait {wait_seconds} seconds before requesting another OTP.")
            request.session["otp_user_id"] = user.id
            return redirect("accounts:otp_verify")

        _, code = EmailOTP.generate_for_user(user)
        try:
            send_otp_email(user, code)
        except Exception as exc:
            messages.error(request, f"Failed to send OTP email: {exc}")
            return render(
                request,
                "accounts/login.html",
                {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp", "portal": portal},
            )

        request.session["otp_user_id"] = user.id
        messages.success(request, f"A 6-digit OTP has been sent to {user.email}.")
        resp = redirect("accounts:otp_verify")
        resp.set_cookie("setubandha_portal", portal, max_age=30 * 24 * 3600, samesite="Lax")
        return resp

    return render(
        request,
        "accounts/login.html",
        {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp", "portal": portal},
    )


def otp_verify_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    user_id = request.session.get("otp_user_id")
    if not user_id:
        messages.info(request, "Please request an Email OTP first.")
        return redirect("accounts:otp_request")

    user = User.objects.filter(id=user_id, is_active=True).first()
    if not user:
        request.session.pop("otp_user_id", None)
        return redirect("accounts:otp_request")

    form = OTPVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active OTP found. Please request a new one.")
            return redirect("accounts:otp_request")

        ok, err = latest_otp.verify(code)
        if ok:
            request.session.pop("otp_user_id", None)
            login(request, user, backend="accounts.backends.EnrollmentOrEmailBackend")
            if user.must_set_password:
                messages.info(request, "Welcome! Please set your password to complete first-time setup.")
                return redirect("accounts:set_password")
            messages.success(request, f"Logged in as {user.full_name}.")
            return redirect("reviews:dashboard")

        messages.error(request, err)

    return render(request, "accounts/otp_verify.html", {"form": form, "target_email": user.email})


@login_required
def set_password_view(request):
    form = SetInitialPasswordForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save(commit=False)
        user.must_set_password = False
        user.save()
        update_session_auth_hash(request, user)
        messages.success(request, "Your password has been set. You can now log in with your password or Email OTP.")
        return redirect("reviews:dashboard")
    return render(request, "accounts/set_password.html", {"form": form})


@login_required
def change_password_view(request):
    form = StyledPasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "Your password has been updated.")
        return redirect("reviews:dashboard")
    return render(request, "accounts/change_password.html", {"form": form})


@login_required
def logout_view(request):
    if request.method == "POST":
        logout(request)
        messages.info(request, "You have been logged out.")
    return redirect("accounts:login")


@login_required
def import_students_view(request):
    _require_coordinator(request.user)
    form = StudentCSVImportForm(request.POST or None, request.FILES or None)
    summary = None
    if request.method == "POST" and form.is_valid():
        summary = import_students_from_csv(form.cleaned_data["csv_file"])
        messages.success(
            request,
            f"Import finished: {summary['created']} created, {summary['updated']} updated, {summary['skipped']} skipped.",
        )

    students = User.objects.filter(role=User.Role.STUDENT).order_by("enrollment_id", "full_name")
    return render(
        request,
        "accounts/import_students.html",
        {"form": form, "summary": summary, "students": students},
    )


@login_required
def add_teacher_view(request):
    _require_coordinator(request.user)
    form = TeacherCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        teacher = form.save()
        messages.success(
            request,
            f"Teacher {teacher.full_name} ({teacher.email}) added. They can log in via Email OTP.",
        )
        return redirect("accounts:add_teacher")

    teachers = User.objects.filter(role=User.Role.TEACHER).order_by("full_name")
    return render(
        request,
        "accounts/add_teacher.html",
        {"form": form, "teachers": teachers},
    )
