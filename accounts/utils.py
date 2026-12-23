import csv
import hashlib
import hmac
import io

from django.conf import settings
from django.core.mail import send_mail

from .models import User


def get_teacher_invite_token():
    """Return the configured reviewer invite token (or a stable HMAC derived from SECRET_KEY)."""
    configured = getattr(settings, "TEACHER_INVITE_TOKEN", "")
    if configured:
        return configured
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        b"setubandha-teacher-invite-v1",
        hashlib.sha256,
    ).hexdigest()
    return digest[:24]


def is_valid_teacher_invite_token(token):
    if not token:
        return False
    return hmac.compare_digest(str(token), get_teacher_invite_token())


def get_ta_invite_token():
    """Return the configured TA invite token (or a stable HMAC derived from SECRET_KEY)."""
    configured = getattr(settings, "TA_INVITE_TOKEN", "")
    if configured:
        return configured
    digest = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        b"setubandha-ta-invite-v1",
        hashlib.sha256,
    ).hexdigest()
    return digest[:24]


def is_valid_ta_invite_token(token):
    if not token:
        return False
    return hmac.compare_digest(str(token), get_ta_invite_token())


def send_otp_email(user, otp_code):
    """Send a 6-digit login OTP to the user's registered email address."""
    subject = "Setubandha IKS Journal Portal — Your Login OTP"
    message = (
        f"Namaste {user.full_name},\n\n"
        f"Your one-time login code (OTP) for the Setubandha IKS Journal Review Portal is:\n\n"
        f"    {otp_code}\n\n"
        f"This code is valid for 10 minutes. If you did not request this, please ignore this email.\n\n"
        f"Central Sanskrit University — Setubandha Integrated M.Sc.–Ph.D. (IKS)"
    )
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def send_registration_otp_email(user, otp_code):
    """Send a 6-digit email verification OTP for new scholar, TA, or reviewer registration."""
    if user.role == User.Role.TEACHER:
        role_word = "faculty reviewer"
    elif user.role == User.Role.TA:
        role_word = "TA"
    else:
        role_word = "scholar"
    subject = "Setubandha IKS Journal Portal — Verify Your Email (OTP)"
    message = (
        f"Namaste {user.full_name},\n\n"
        f"Thank you for registering on the Setubandha IKS Journal Review Portal.\n"
        f"Your 6-digit email verification OTP is:\n\n"
        f"    {otp_code}\n\n"
        f"Enter this code on the verification page within 10 minutes to activate your {role_word} account.\n"
        f"If you did not sign up, you can safely ignore this email.\n\n"
        f"Central Sanskrit University — Setubandha Integrated M.Sc.–Ph.D. (IKS)"
    )
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def send_email_change_otp(user, new_email, otp_code):
    """Send a 6-digit verification OTP to the user's new email address before changing it."""
    subject = "Setubandha IKS Journal Portal — Verify Your New Email (OTP)"
    message = (
        f"Namaste {user.full_name},\n\n"
        f"You requested to update your account email on the Setubandha IKS Journal Review Portal "
        f"to {new_email}.\n"
        f"Your 6-digit verification OTP is:\n\n"
        f"    {otp_code}\n\n"
        f"Enter this code within 10 minutes to confirm your new email address.\n"
        f"If you did not request this change, you can safely ignore this email.\n\n"
        f"Central Sanskrit University — Setubandha Integrated M.Sc.–Ph.D. (IKS)"
    )
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[new_email],
        fail_silently=False,
    )


def send_password_reset_otp_email(user, otp_code):
    """Send a 6-digit password reset OTP to any account's registered email address."""
    subject = "Setubandha IKS Journal Portal — Password Reset OTP"
    message = (
        f"Namaste {user.full_name},\n\n"
        f"We received a request to reset the password for your Setubandha IKS Journal Review Portal account.\n"
        f"Your 6-digit password reset OTP is:\n\n"
        f"    {otp_code}\n\n"
        f"Enter this code on the password reset page within 10 minutes to choose a new password.\n"
        f"If you did not request a password reset, you can safely ignore this email.\n\n"
        f"Central Sanskrit University — Setubandha Integrated M.Sc.–Ph.D. (IKS)"
    )
    send_mail(
        subject=subject,
        message=message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def _pick_field(row_lower, candidates):
    for key in candidates:
        if key in row_lower and row_lower[key]:
            return row_lower[key].strip()
    return ""


def import_students_from_csv(file_obj):
    """
    Import or update Scholar accounts from a CSV file (e.g., exported from Google Sheets).
    Returns dict with counts: {'created': int, 'updated': int, 'skipped': int, 'errors': list[str]}.
    """
    raw = file_obj.read()
    if isinstance(raw, bytes):
        text = raw.decode("utf-8-sig")
    else:
        text = raw

    reader = csv.DictReader(io.StringIO(text))
    created = 0
    updated = 0
    skipped = 0
    errors = []

    for idx, row in enumerate(reader, start=2):
        row_lower = {str(k).strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
        email = _pick_field(
            row_lower,
            ["email", "email address", "csu email", "csu email address", "registered email", "mail"],
        ).lower()
        enrollment_id = _pick_field(
            row_lower,
            ["enrollment_id", "enrollment id", "enrollment no", "enrollment number", "enrolment id", "id"],
        )
        full_name = _pick_field(
            row_lower,
            ["full_name", "full name", "name", "student name", "scholar name"],
        )
        batch = _pick_field(row_lower, ["batch", "semester", "cohort", "year"])
        domain = _pick_field(row_lower, ["department_or_domain", "domain", "iks domain", "shastra", "specialization"])

        if not email:
            skipped += 1
            errors.append(f"Row {idx}: Missing email address.")
            continue

        if not full_name:
            full_name = email.split("@")[0]

        existing = User.objects.filter(email__iexact=email).first()
        if not existing and enrollment_id:
            existing = User.objects.filter(enrollment_id__iexact=enrollment_id).first()

        if existing:
            changed = False
            if enrollment_id and existing.enrollment_id != enrollment_id:
                existing.enrollment_id = enrollment_id
                changed = True
            if full_name and existing.full_name != full_name:
                existing.full_name = full_name
                changed = True
            if batch and existing.batch != batch:
                existing.batch = batch
                changed = True
            if domain and existing.department_or_domain != domain:
                existing.department_or_domain = domain
                changed = True
            if changed:
                existing.save()
                updated += 1
            else:
                skipped += 1
        else:
            User.objects.create_user(
                email=email,
                full_name=full_name,
                enrollment_id=enrollment_id or None,
                role=User.Role.STUDENT,
                batch=batch,
                department_or_domain=domain,
                must_set_password=True,
            )
            created += 1

    return {"created": created, "updated": updated, "skipped": skipped, "errors": errors}
