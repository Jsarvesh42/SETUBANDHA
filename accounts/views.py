from django.contrib import messages
from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from .backends import find_user_by_identifier
from .forms import (
    AccountDetailsForm,
    DeleteStudentAccountForm,
    ForgotPasswordResetForm,
    OTPRequestForm,
    OTPVerifyForm,
    PasswordLoginForm,
    SetInitialPasswordForm,
    StudentCSVImportForm,
    StudentRegistrationForm,
    StyledPasswordChangeForm,
    TARegistrationForm,
    TeacherCreateForm,
    TeacherRegistrationForm,
)
from .models import EmailOTP, User
from .utils import (
    import_students_from_csv,
    is_valid_ta_invite_token,
    is_valid_teacher_invite_token,
    send_email_change_otp,
    send_otp_email,
    send_password_reset_otp_email,
    send_registration_otp_email,
)


def _require_coordinator(user):
    if not user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")


def _can_self_delete_account(user):
    return bool(
        user
        and user.is_authenticated
        and user.is_student
        and not user.is_coordinator
        and not user.is_staff
        and not user.is_superuser
    )


def _profile_context(request, form, delete_form=None):
    can_delete = _can_self_delete_account(request.user)
    return {
        "form": form,
        "pending_email": request.session.get("pending_email_change", ""),
        "can_delete_account": can_delete,
        "delete_form": (
            delete_form
            if delete_form is not None
            else (DeleteStudentAccountForm(request.user) if can_delete else None)
        ),
        "owned_submissions_count": request.user.submissions.count() if can_delete else 0,
    }


def login_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    next_url = (request.POST.get("next") or request.GET.get("next") or "").strip()
    initial_id = request.GET.get("identifier", "").strip()
    pw_form = PasswordLoginForm(request.POST or None, initial={"identifier": initial_id} if initial_id else None)
    otp_form = OTPRequestForm(initial={"identifier": initial_id} if initial_id else None)

    if request.method == "POST":
        if pw_form.is_valid():
            identifier = pw_form.cleaned_data["identifier"]
            password = pw_form.cleaned_data["password"]
            candidate = find_user_by_identifier(identifier)

            if candidate and not candidate.is_active:
                messages.warning(
                    request,
                    "Your email address is not verified yet. Please complete registration to get a verification OTP.",
                )
                return redirect("accounts:register")

            if candidate and candidate.must_set_password and not candidate.has_usable_password():
                messages.warning(
                    request,
                    "First-time login detected. Please use 'Email OTP' to verify your email and set a password.",
                )
                return redirect("accounts:otp_request")

            user = authenticate(request, username=identifier, password=password)
            if user is not None:
                login(request, user)
                if user.must_set_password:
                    return redirect("accounts:set_password")
                if next_url and url_has_allowed_host_and_scheme(
                    next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
                ):
                    return redirect(next_url)
                return redirect("reviews:dashboard")
            if candidate is None:
                messages.error(
                    request,
                    "No account found for that email or Enrollment ID. First time here? Click 'Create a Student Account' below to register.",
                )
            else:
                messages.error(request, "Invalid Enrollment ID / Email or password.")

    return render(
        request,
        "accounts/login.html",
        {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "password", "next": next_url},
    )


def otp_request_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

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
                {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp"},
            )

        allowed, wait_seconds = EmailOTP.can_send_new(user)
        if not allowed:
            messages.warning(request, f"Please wait {wait_seconds} seconds before requesting another OTP.")
            request.session["otp_user_id"] = user.id
            return redirect("accounts:otp_verify")

        otp, code = EmailOTP.generate_for_user(user)
        try:
            send_otp_email(user, code)
        except Exception as exc:
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            messages.error(request, f"Failed to send OTP email: {exc}")
            return render(
                request,
                "accounts/login.html",
                {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp"},
            )

        request.session["otp_user_id"] = user.id
        messages.success(request, f"A 6-digit OTP has been sent to {user.email}.")
        return redirect("accounts:otp_verify")

    return render(
        request,
        "accounts/login.html",
        {"pw_form": pw_form, "otp_form": otp_form, "active_tab": "otp"},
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


def register_student_view(request):
    form = StudentRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.is_authenticated:
            logout(request)
        email = form.cleaned_data["email"]
        full_name = form.cleaned_data["full_name"].strip()
        enrollment_id = form.cleaned_data["enrollment_id"]
        batch = form.cleaned_data.get("batch", "").strip()
        password = form.cleaned_data["password1"]

        # Reuse an inactive unverified registration for the same email if present
        user = User.objects.filter(email__iexact=email, is_active=False).first()
        if user:
            user.full_name = full_name
            user.enrollment_id = enrollment_id
            user.batch = batch
            user.role = User.Role.STUDENT
            user.must_set_password = False
            user.set_password(password)
            user.save()
        else:
            user = User.objects.create_user(
                email=email,
                full_name=full_name,
                enrollment_id=enrollment_id,
                password=password,
                role=User.Role.STUDENT,
                batch=batch,
                is_active=False,
                must_set_password=False,
            )

        allowed, wait_seconds = EmailOTP.can_send_new(user)
        if not allowed:
            request.session["reg_otp_user_id"] = user.id
            messages.warning(
                request,
                f"A verification code was recently sent. Please wait {wait_seconds} seconds or enter the code from your email.",
            )
            return redirect("accounts:register_verify")

        otp, code = EmailOTP.generate_for_user(user)
        try:
            send_registration_otp_email(user, code)
        except Exception as exc:
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            messages.error(request, f"Could not send verification OTP email: {exc}")
            return render(request, "accounts/register.html", {"form": form})

        request.session["reg_otp_user_id"] = user.id
        messages.success(request, f"We sent a 6-digit verification OTP to {user.email}.")
        return redirect("accounts:register_verify")

    return render(request, "accounts/register.html", {"form": form})


def register_verify_otp_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    user_id = request.session.get("reg_otp_user_id")
    if not user_id:
        messages.info(request, "Please complete the registration form first.")
        return redirect("accounts:register")

    user = User.objects.filter(id=user_id, is_active=False, role=User.Role.STUDENT).first()
    if not user:
        request.session.pop("reg_otp_user_id", None)
        return redirect("accounts:register")

    form = OTPVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active verification code found. Please resend a new OTP.")
            return render(request, "accounts/register_verify.html", {"form": form, "target_email": user.email})

        ok, err = latest_otp.verify(code)
        if ok:
            user.is_active = True
            user.must_set_password = False
            user.save(update_fields=["is_active", "must_set_password"])
            request.session.pop("reg_otp_user_id", None)
            login(request, user, backend="accounts.backends.EnrollmentOrEmailBackend")
            messages.success(request, f"Email verified! Welcome, {user.full_name}.")
            return redirect("reviews:dashboard")

        messages.error(request, err)

    return render(request, "accounts/register_verify.html", {"form": form, "target_email": user.email})


def register_resend_otp_view(request):
    if request.method != "POST":
        return redirect("accounts:register_verify")

    user_id = request.session.get("reg_otp_user_id")
    user = User.objects.filter(id=user_id, is_active=False, role=User.Role.STUDENT).first() if user_id else None
    if not user:
        messages.info(request, "Please complete the registration form first.")
        return redirect("accounts:register")

    allowed, wait_seconds = EmailOTP.can_send_new(user)
    if not allowed:
        messages.warning(request, f"Please wait {wait_seconds} seconds before requesting a new OTP.")
        return redirect("accounts:register_verify")

    otp, code = EmailOTP.generate_for_user(user)
    try:
        send_registration_otp_email(user, code)
    except Exception as exc:
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        messages.error(request, f"Could not send verification OTP email: {exc}")
        return redirect("accounts:register_verify")

    messages.success(request, f"A new 6-digit verification OTP has been sent to {user.email}.")
    return redirect("accounts:register_verify")


def register_teacher_view(request, token):
    if not is_valid_teacher_invite_token(token):
        raise Http404("Invalid reviewer invite link.")

    form = TeacherRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.is_authenticated:
            logout(request)
        email = form.cleaned_data["email"]
        full_name = form.cleaned_data["full_name"].strip()
        domain = form.cleaned_data.get("department_or_domain", "").strip()
        password = form.cleaned_data["password1"]

        user = User.objects.filter(email__iexact=email, is_active=False).first()
        if user:
            user.full_name = full_name
            user.department_or_domain = domain
            user.role = User.Role.TEACHER
            user.must_set_password = False
            user.set_password(password)
            user.save()
        else:
            user = User.objects.create_user(
                email=email,
                full_name=full_name,
                password=password,
                role=User.Role.TEACHER,
                department_or_domain=domain,
                is_active=False,
                must_set_password=False,
            )

        allowed, wait_seconds = EmailOTP.can_send_new(user)
        if not allowed:
            request.session["reg_teacher_otp_user_id"] = user.id
            request.session["reg_teacher_token"] = token
            messages.warning(
                request,
                f"A verification code was recently sent. Please wait {wait_seconds} seconds or enter the code from your email.",
            )
            return redirect("accounts:register_teacher_verify")

        otp, code = EmailOTP.generate_for_user(user)
        try:
            send_registration_otp_email(user, code)
        except Exception as exc:
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            messages.error(request, f"Could not send verification OTP email: {exc}")
            return render(request, "accounts/register_teacher.html", {"form": form, "token": token})

        request.session["reg_teacher_otp_user_id"] = user.id
        request.session["reg_teacher_token"] = token
        messages.success(request, f"We sent a 6-digit verification OTP to {user.email}.")
        return redirect("accounts:register_teacher_verify")

    return render(request, "accounts/register_teacher.html", {"form": form, "token": token})


def register_teacher_verify_otp_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    user_id = request.session.get("reg_teacher_otp_user_id")
    token = request.session.get("reg_teacher_token", "")
    if not user_id or not is_valid_teacher_invite_token(token):
        messages.info(request, "Your reviewer verification session has expired. Please sign in or reopen your invite link.")
        return redirect("accounts:login")

    user = User.objects.filter(id=user_id, is_active=False, role=User.Role.TEACHER).first()
    if not user:
        request.session.pop("reg_teacher_otp_user_id", None)
        return redirect("accounts:register_teacher", token=token)

    form = OTPVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active verification code found. Please resend a new OTP.")
            return render(
                request,
                "accounts/register_teacher_verify.html",
                {"form": form, "target_email": user.email, "token": token},
            )

        ok, err = latest_otp.verify(code)
        if ok:
            user.is_active = True
            user.must_set_password = False
            user.save(update_fields=["is_active", "must_set_password"])
            request.session.pop("reg_teacher_otp_user_id", None)
            request.session.pop("reg_teacher_token", None)
            login(request, user, backend="accounts.backends.EnrollmentOrEmailBackend")
            messages.success(request, f"Email verified! Welcome, {user.full_name}.")
            return redirect("reviews:dashboard")

        messages.error(request, err)

    return render(
        request,
        "accounts/register_teacher_verify.html",
        {"form": form, "target_email": user.email, "token": token},
    )


def register_teacher_resend_otp_view(request):
    if request.method != "POST":
        return redirect("accounts:register_teacher_verify")

    user_id = request.session.get("reg_teacher_otp_user_id")
    token = request.session.get("reg_teacher_token", "")
    user = (
        User.objects.filter(id=user_id, is_active=False, role=User.Role.TEACHER).first()
        if (user_id and is_valid_teacher_invite_token(token))
        else None
    )
    if not user:
        messages.info(request, "Your reviewer verification session has expired. Please reopen your invite link.")
        return redirect("accounts:login")

    allowed, wait_seconds = EmailOTP.can_send_new(user)
    if not allowed:
        messages.warning(request, f"Please wait {wait_seconds} seconds before requesting a new OTP.")
        return redirect("accounts:register_teacher_verify")

    otp, code = EmailOTP.generate_for_user(user)
    try:
        send_registration_otp_email(user, code)
    except Exception as exc:
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        messages.error(request, f"Could not send verification OTP email: {exc}")
        return redirect("accounts:register_teacher_verify")

    messages.success(request, f"A new 6-digit verification OTP has been sent to {user.email}.")
    return redirect("accounts:register_teacher_verify")


def register_ta_view(request, token):
    if not is_valid_ta_invite_token(token):
        raise Http404("Invalid TA invite link.")

    form = TARegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if request.user.is_authenticated:
            logout(request)
        email = form.cleaned_data["email"]
        full_name = form.cleaned_data["full_name"].strip()
        domain = form.cleaned_data.get("department_or_domain", "").strip()
        password = form.cleaned_data["password1"]

        user = User.objects.filter(email__iexact=email, is_active=False).first()
        if user:
            user.full_name = full_name
            user.department_or_domain = domain
            user.role = User.Role.TA
            user.must_set_password = False
            user.set_password(password)
            user.save()
        else:
            user = User.objects.create_user(
                email=email,
                full_name=full_name,
                password=password,
                role=User.Role.TA,
                department_or_domain=domain,
                is_active=False,
                must_set_password=False,
            )

        allowed, wait_seconds = EmailOTP.can_send_new(user)
        if not allowed:
            request.session["reg_ta_otp_user_id"] = user.id
            request.session["reg_ta_token"] = token
            messages.warning(
                request,
                f"A verification code was recently sent. Please wait {wait_seconds} seconds or enter the code from your email.",
            )
            return redirect("accounts:register_ta_verify")

        otp, code = EmailOTP.generate_for_user(user)
        try:
            send_registration_otp_email(user, code)
        except Exception as exc:
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            messages.error(request, f"Could not send verification OTP email: {exc}")
            return render(request, "accounts/register_ta.html", {"form": form, "token": token})

        request.session["reg_ta_otp_user_id"] = user.id
        request.session["reg_ta_token"] = token
        messages.success(request, f"We sent a 6-digit verification OTP to {user.email}.")
        return redirect("accounts:register_ta_verify")

    return render(request, "accounts/register_ta.html", {"form": form, "token": token})


def register_ta_verify_otp_view(request):
    if request.user.is_authenticated:
        return redirect("reviews:dashboard")

    user_id = request.session.get("reg_ta_otp_user_id")
    token = request.session.get("reg_ta_token", "")
    if not user_id or not is_valid_ta_invite_token(token):
        messages.info(request, "Your TA verification session has expired. Please sign in or reopen your invite link.")
        return redirect("accounts:login")

    user = User.objects.filter(id=user_id, is_active=False, role=User.Role.TA).first()
    if not user:
        request.session.pop("reg_ta_otp_user_id", None)
        return redirect("accounts:register_ta", token=token)

    form = OTPVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active verification code found. Please resend a new OTP.")
            return render(
                request,
                "accounts/register_ta_verify.html",
                {"form": form, "target_email": user.email, "token": token},
            )

        ok, err = latest_otp.verify(code)
        if ok:
            user.is_active = True
            user.must_set_password = False
            user.save(update_fields=["is_active", "must_set_password"])
            request.session.pop("reg_ta_otp_user_id", None)
            request.session.pop("reg_ta_token", None)
            login(request, user, backend="accounts.backends.EnrollmentOrEmailBackend")
            messages.success(request, f"Email verified! Welcome, {user.full_name}.")
            return redirect("reviews:dashboard")

        messages.error(request, err)

    return render(
        request,
        "accounts/register_ta_verify.html",
        {"form": form, "target_email": user.email, "token": token},
    )


def register_ta_resend_otp_view(request):
    if request.method != "POST":
        return redirect("accounts:register_ta_verify")

    user_id = request.session.get("reg_ta_otp_user_id")
    token = request.session.get("reg_ta_token", "")
    user = (
        User.objects.filter(id=user_id, is_active=False, role=User.Role.TA).first()
        if (user_id and is_valid_ta_invite_token(token))
        else None
    )
    if not user:
        messages.info(request, "Your TA verification session has expired. Please reopen your invite link.")
        return redirect("accounts:login")

    allowed, wait_seconds = EmailOTP.can_send_new(user)
    if not allowed:
        messages.warning(request, f"Please wait {wait_seconds} seconds before requesting a new OTP.")
        return redirect("accounts:register_ta_verify")

    otp, code = EmailOTP.generate_for_user(user)
    try:
        send_registration_otp_email(user, code)
    except Exception as exc:
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        messages.error(request, f"Could not send verification OTP email: {exc}")
        return redirect("accounts:register_ta_verify")

    messages.success(request, f"A new 6-digit verification OTP has been sent to {user.email}.")
    return redirect("accounts:register_ta_verify")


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
def account_details_view(request):
    user = request.user
    form = AccountDetailsForm(user, request.POST or None)

    if request.method == "POST" and form.is_valid():
        changed_fields = []
        new_name = form.cleaned_data["full_name"].strip()
        if new_name != user.full_name:
            user.full_name = new_name
            changed_fields.append("full_name")

        new_domain = (form.cleaned_data.get("department_or_domain") or "").strip()
        if new_domain != user.department_or_domain:
            user.department_or_domain = new_domain
            changed_fields.append("department_or_domain")

        if user.is_student:
            new_eid = form.cleaned_data.get("enrollment_id")
            if new_eid != user.enrollment_id:
                user.enrollment_id = new_eid
                changed_fields.append("enrollment_id")
            new_batch = (form.cleaned_data.get("batch") or "").strip()
            if new_batch != user.batch:
                user.batch = new_batch
                changed_fields.append("batch")

        if changed_fields:
            user.save(update_fields=changed_fields)

        new_email = form.cleaned_data["email"]
        if new_email.lower() != user.email.lower():
            allowed, wait_seconds = EmailOTP.can_send_new(user)
            if not allowed:
                request.session["pending_email_change"] = new_email
                messages.warning(
                    request,
                    f"Other details saved. A verification OTP was recently sent — please wait {wait_seconds} seconds or enter the code.",
                )
                return redirect("accounts:verify_email_change")

            otp, code = EmailOTP.generate_for_user(user)
            try:
                send_email_change_otp(user, new_email, code)
            except Exception as exc:
                otp.is_used = True
                otp.save(update_fields=["is_used"])
                messages.error(request, f"Could not send verification OTP to {new_email}: {exc}")
                return render(request, "accounts/profile.html", _profile_context(request, form))

            request.session["pending_email_change"] = new_email
            if changed_fields:
                messages.success(
                    request,
                    f"Profile details saved. Enter the 6-digit OTP sent to {new_email} to confirm your email change.",
                )
            else:
                messages.info(request, f"A 6-digit verification OTP has been sent to {new_email}.")
            return redirect("accounts:verify_email_change")

        if changed_fields:
            messages.success(request, "Your account details have been updated.")
        else:
            messages.info(request, "No changes were made.")
        return redirect("accounts:profile")

    return render(
        request,
        "accounts/profile.html",
        _profile_context(request, form),
    )


@login_required
@require_http_methods(["POST"])
def delete_account_view(request):
    if not _can_self_delete_account(request.user):
        raise PermissionDenied("Only student accounts can be deleted from Account Details.")

    delete_form = DeleteStudentAccountForm(request.user, request.POST)
    if not delete_form.is_valid():
        return render(
            request,
            "accounts/profile.html",
            _profile_context(request, AccountDetailsForm(request.user), delete_form=delete_form),
        )

    user = request.user
    from reviews.models import SubmissionVersion

    for ver in SubmissionVersion.objects.filter(submission__student=user):
        if ver.pdf_file and ver.pdf_file.name:
            try:
                ver.pdf_file.delete(save=False)
            except Exception:
                pass
        if ver.preview_pdf and ver.preview_pdf.name:
            try:
                ver.preview_pdf.delete(save=False)
            except Exception:
                pass

    logout(request)
    user.delete()
    messages.success(request, "Your scholar account and any submissions you created have been permanently deleted.")
    return redirect("accounts:login")


@login_required
def verify_email_change_view(request):
    pending_email = request.session.get("pending_email_change", "").strip().lower()
    if not pending_email:
        messages.info(request, "No pending email change found.")
        return redirect("accounts:profile")

    form = OTPVerifyForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if User.objects.filter(email__iexact=pending_email).exclude(pk=request.user.pk).exists():
            request.session.pop("pending_email_change", None)
            messages.error(request, "That email address is already in use by another account.")
            return redirect("accounts:profile")

        code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=request.user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active verification code found. Please resend a new OTP.")
            return render(
                request,
                "accounts/verify_email_change.html",
                {"form": form, "pending_email": pending_email},
            )

        ok, err = latest_otp.verify(code)
        if ok:
            request.user.email = pending_email
            request.user.save(update_fields=["email"])
            request.session.pop("pending_email_change", None)
            messages.success(request, f"Email address verified and updated to {pending_email}.")
            return redirect("accounts:profile")

        messages.error(request, err)

    return render(
        request,
        "accounts/verify_email_change.html",
        {"form": form, "pending_email": pending_email},
    )


@login_required
def resend_email_change_otp_view(request):
    if request.method != "POST":
        return redirect("accounts:verify_email_change")

    pending_email = request.session.get("pending_email_change", "").strip().lower()
    if not pending_email:
        messages.info(request, "No pending email change found.")
        return redirect("accounts:profile")

    allowed, wait_seconds = EmailOTP.can_send_new(request.user)
    if not allowed:
        messages.warning(request, f"Please wait {wait_seconds} seconds before requesting a new OTP.")
        return redirect("accounts:verify_email_change")

    otp, code = EmailOTP.generate_for_user(request.user)
    try:
        send_email_change_otp(request.user, pending_email, code)
    except Exception as exc:
        otp.is_used = True
        otp.save(update_fields=["is_used"])
        messages.error(request, f"Could not send verification OTP: {exc}")
        return redirect("accounts:verify_email_change")

    messages.success(request, f"A new 6-digit verification OTP has been sent to {pending_email}.")
    return redirect("accounts:verify_email_change")


@login_required
def logout_view(request):
    next_url = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if request.method == "POST":
        logout(request)
        messages.info(request, "You have been logged out.")
        if next_url and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            from urllib.parse import urlencode
            from django.urls import reverse

            return redirect(f"{reverse('accounts:login')}?{urlencode({'next': next_url})}")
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


def forgot_password_request_view(request):
    """Step 1 of Forgot Password: works for all active accounts (Student, Teacher, Coordinator)."""
    if request.user.is_authenticated:
        return redirect("accounts:change_password")

    form = OTPRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        identifier = form.cleaned_data["identifier"]
        user = find_user_by_identifier(identifier)
        if not user or not user.is_active:
            messages.error(
                request,
                "No active account found for that Enrollment ID or Email address.",
            )
        else:
            allowed, wait_sec = EmailOTP.can_send_new(user)
            if not allowed:
                messages.warning(
                    request,
                    f"An OTP was just sent. Please wait {wait_sec} seconds before requesting another.",
                )
            else:
                otp, code = EmailOTP.generate_for_user(user)
                try:
                    send_password_reset_otp_email(user, code)
                except Exception as exc:
                    otp.is_used = True
                    otp.save(update_fields=["is_used"])
                    messages.error(request, f"Could not send password reset OTP email: {exc}")
                    return render(request, "accounts/forgot_password.html", {"form": form})
                request.session["pw_reset_user_id"] = user.id
                messages.success(
                    request,
                    f"A 6-digit password reset OTP has been sent to {user.email}.",
                )
                return redirect("accounts:forgot_password_verify")

    return render(request, "accounts/forgot_password.html", {"form": form})


def forgot_password_verify_view(request):
    """Step 2 of Forgot Password: verify 6-digit OTP and set a new password."""
    if request.user.is_authenticated:
        return redirect("accounts:change_password")

    user_id = request.session.get("pw_reset_user_id")
    if not user_id:
        messages.info(request, "Please enter your email or Enrollment ID to request a password reset OTP.")
        return redirect("accounts:forgot_password")

    user = User.objects.filter(pk=user_id, is_active=True).first()
    if not user:
        request.session.pop("pw_reset_user_id", None)
        return redirect("accounts:forgot_password")

    form = ForgotPasswordResetForm(user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        otp_code = form.cleaned_data["otp_code"]
        latest_otp = EmailOTP.objects.filter(user=user, is_used=False).first()
        if not latest_otp:
            messages.error(request, "No active OTP found. Please request a new one.")
            return redirect("accounts:forgot_password")

        ok, err = latest_otp.verify(otp_code)
        if not ok:
            form.add_error("otp_code", err)
        else:
            user.set_password(form.cleaned_data["new_password1"])
            user.must_set_password = False
            user.save(update_fields=["password", "must_set_password"])
            request.session.pop("pw_reset_user_id", None)
            messages.success(
                request,
                "Your password has been reset. You can now sign in with your new password.",
            )
            return redirect("accounts:login")

    return render(
        request,
        "accounts/forgot_password_verify.html",
        {"form": form, "target_email": user.email},
    )


def forgot_password_resend_view(request):
    if request.method != "POST":
        return redirect("accounts:forgot_password_verify")

    user_id = request.session.get("pw_reset_user_id")
    user = User.objects.filter(pk=user_id, is_active=True).first() if user_id else None
    if not user:
        return redirect("accounts:forgot_password")

    allowed, wait_sec = EmailOTP.can_send_new(user)
    if not allowed:
        messages.warning(request, f"Please wait {wait_sec} seconds before requesting a new OTP.")
    else:
        otp, code = EmailOTP.generate_for_user(user)
        try:
            send_password_reset_otp_email(user, code)
            messages.success(request, f"A new 6-digit password reset OTP has been sent to {user.email}.")
        except Exception as exc:
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            messages.error(request, f"Could not send password reset OTP email: {exc}")

    return redirect("accounts:forgot_password_verify")


def csrf_failure_view(request, reason=""):
    """Friendly recovery page when a browser submits a stale CSRF token (e.g., via Back button or old tab)."""
    return render(request, "403_csrf.html", {"reason": reason}, status=403)
