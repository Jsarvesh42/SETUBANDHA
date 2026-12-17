import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def _safe_send(subject, message, recipients):
    recipients = [r for r in recipients if r]
    if not recipients:
        return
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
            fail_silently=False,
        )
    except Exception:
        logger.exception("Failed to send notification email: %s", subject)


def notify_teacher_assigned(submission, teachers):
    for teacher in teachers:
        _safe_send(
            subject=f"[Setubandha Journal] Paper Assigned for Review: {submission.title}",
            message=(
                f"Namaste {teacher.full_name},\n\n"
                f"You have been assigned to review the following paper:\n"
                f"Title: {submission.title}\n"
                f"Scholar: {submission.student.full_name} ({submission.student.enrollment_id or submission.student.email})\n"
                f"IKS Domain: {submission.iks_domain or 'N/A'}\n\n"
                f"Please log in to the Setubandha Journal Portal to read the PDF and submit your feedback."
            ),
            recipients=[teacher.email],
        )


def notify_review_submitted(submission, feedback):
    _safe_send(
        subject=f"[Setubandha Journal] Review Update on '{submission.title}'",
        message=(
            f"Namaste {submission.student.full_name},\n\n"
            f"New review feedback has been posted on version v{feedback.version.version_number} "
            f"of your paper '{submission.title}'.\n"
            f"Current Status: {submission.get_status_display()}\n"
            f"Recommendation: {feedback.get_recommendation_display()}\n\n"
            f"Please log in to the Setubandha Journal Portal to view the full comments."
        ),
        recipients=[submission.student.email],
    )


def notify_revision_uploaded(submission, version):
    emails = list(submission.assigned_teachers.values_list("email", flat=True))
    _safe_send(
        subject=f"[Setubandha Journal] Revision v{version.version_number} Uploaded: {submission.title}",
        message=(
            f"Namaste,\n\n"
            f"{submission.student.full_name} has uploaded revision v{version.version_number} "
            f"for '{submission.title}'.\n\n"
            f"Please log in to the Setubandha Journal Portal to review the updated PDF and response."
        ),
        recipients=emails,
    )
