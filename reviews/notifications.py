import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db.models import Q
from django.urls import reverse

from accounts.models import User

from .models import PortalNotification

logger = logging.getLogger(__name__)

_EMAIL_FOOTER = "\nRegards,\nCentral Sanskrit University — Setubandha IKS Journal Portal\n"


def _build_url(path, request=None):
    if request is not None:
        return request.build_absolute_uri(path)
    base = getattr(settings, "SITE_URL", "http://127.0.0.1:8000").rstrip("/")
    return f"{base}{path}"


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


def _create_portal_alerts(users, title, message, action_url="", submission=None, level=PortalNotification.Level.INFO):
    active_users = [u for u in users if u and u.is_active]
    if not active_users:
        return
    # Supersede older unread alerts for the same (recipient, submission) so dashboards stay clutter-free
    # and never display stale/contradictory tallies when a reviewer updates a decision.
    if submission is not None:
        PortalNotification.objects.filter(
            recipient__in=active_users,
            submission=submission,
            is_read=False,
        ).update(is_read=True)
    objs = [
        PortalNotification(
            recipient=u,
            submission=submission,
            title=title[:180],
            message=message,
            action_url=action_url[:300],
            level=level,
        )
        for u in active_users
    ]
    PortalNotification.objects.bulk_create(objs)


def _active_coordinators():
    return list(
        User.objects.filter(is_active=True)
        .filter(Q(role=User.Role.COORDINATOR) | Q(is_superuser=True))
        .distinct()
    )


def _active_authors(submission):
    authors = []
    seen = set()
    for u in [submission.student, *list(submission.co_authors.filter(is_active=True))]:
        if u and u.is_active and u.id not in seen:
            authors.append(u)
            seen.add(u.id)
    return authors


def notify_paper_submitted(submission, version, request=None):
    coordinators = _active_coordinators()
    detail_path = reverse("reviews:submission_detail", args=[submission.pk])
    detail_url = _build_url(f"{detail_path}?as=coordinator", request)
    assign_url = _build_url(f"{reverse('reviews:assign_reviewers', args=[submission.pk])}?as=coordinator", request)
    _safe_send(
        subject=f"[Setubandha Journal] New {submission.get_submission_type_display()} Submitted: {submission.title}",
        message=(
            f"Namaste Coordinator,\n\n"
            f"A new {submission.get_submission_type_display()} (v{version.version_number}) has been submitted:\n"
            f"Title: {submission.title}\n"
            f"Scholar: {submission.student.full_name} ({submission.student.enrollment_id or submission.student.email})\n"
            f"IKS Domain: {submission.iks_domain or 'N/A'}\n\n"
            f"Open submission to review directly:\n{detail_url}\n\n"
            f"Or assign a reviewer:\n{assign_url}\n"
            f"{_EMAIL_FOOTER}"
        ),
        recipients=[c.email for c in coordinators],
    )
    _create_portal_alerts(
        coordinators,
        title=f"New {submission.get_submission_type_display()} Submitted",
        message=f"{submission.student.full_name} submitted '{submission.title}' (v{version.version_number}).",
        action_url=detail_path,
        submission=submission,
        level=PortalNotification.Level.INFO,
    )


def notify_teacher_assigned(submission, teachers, request=None):
    detail_path = reverse("reviews:submission_detail", args=[submission.pk])
    detail_url = _build_url(f"{detail_path}?as=teacher", request)
    for teacher in teachers:
        _safe_send(
            subject=f"[Setubandha Journal] Assigned for Review: {submission.title}",
            message=(
                f"Namaste {teacher.full_name},\n\n"
                f"You have been assigned to review the following {submission.get_submission_type_display()}:\n"
                f"Title: {submission.title}\n"
                f"Scholar: {submission.student.full_name} ({submission.student.enrollment_id or submission.student.email})\n"
                f"IKS Domain: {submission.iks_domain or 'N/A'}\n\n"
                f"Open the document to highlight, comment, and submit your decision:\n{detail_url}\n"
                f"{_EMAIL_FOOTER}"
            ),
            recipients=[teacher.email],
        )
    _create_portal_alerts(
        teachers,
        title="Assigned for Review",
        message=f"You have been assigned to review '{submission.title}' by {submission.student.full_name}.",
        action_url=detail_path,
        submission=submission,
        level=PortalNotification.Level.INFO,
    )


def notify_student_upload_confirmed(submission, version, request=None):
    """Email confirmation only — intentionally does NOT create a dashboard popup alert."""
    if not getattr(settings, "EMAIL_SEND_UPLOAD_CONFIRMATIONS", False):
        return
    detail_url = _build_url(
        f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={version.version_number}&as=student",
        request,
    )
    kind = "initial submission" if version.version_number == 1 else f"revision (v{version.version_number})"
    authors = _active_authors(submission)
    greeting = authors[0].full_name if len(authors) == 1 else "Scholars"
    _safe_send(
        subject=f"[Setubandha Journal] Upload Confirmed (v{version.version_number}): {submission.title}",
        message=(
            f"Namaste {greeting},\n\n"
            f"This is to confirm that your {kind} for your {submission.get_submission_type_display()} "
            f"'{submission.title}' (v{version.version_number}) has been successfully uploaded and recorded.\n\n"
            f"View your submission and track review progress:\n{detail_url}\n"
            f"{_EMAIL_FOOTER}"
        ),
        recipients=[a.email for a in authors],
    )


def notify_coauthor_added(submission, added_coauthors, added_by, request=None):
    """Notify newly added co-authors via email and dashboard pop-up alert."""
    active = [u for u in added_coauthors if u and u.is_active]
    if not active:
        return
    detail_path = reverse("reviews:submission_detail", args=[submission.pk])
    detail_url = _build_url(f"{detail_path}?as=student", request)
    for co in active:
        _safe_send(
            subject=f"[Setubandha Journal] Added as Co-Author: {submission.title}",
            message=(
                f"Namaste {co.full_name},\n\n"
                f"{added_by.full_name} has added you as a co-author on the "
                f"{submission.get_submission_type_display()} '{submission.title}'.\n\n"
                f"This paper is now accessible from your Student Dashboard:\n{detail_url}\n"
                f"{_EMAIL_FOOTER}"
            ),
            recipients=[co.email],
        )
    _create_portal_alerts(
        active,
        title="Added as Co-Author",
        message=f"{added_by.full_name} added you as a co-author on '{submission.title}'.",
        action_url=detail_path,
        submission=submission,
        level=PortalNotification.Level.INFO,
    )


def notify_paper_approved(submission, version=None, request=None):
    ver_num = (
        version.version_number
        if version
        else (submission.latest_version.version_number if submission.latest_version else None)
    )
    detail_path = reverse("reviews:submission_detail", args=[submission.pk])
    action_path = f"{detail_path}?v={ver_num}" if ver_num else detail_path
    ver_q = f"?v={ver_num}&as=student" if ver_num else "?as=student"
    detail_url = _build_url(f"{detail_path}{ver_q}", request)
    ver_label = f" (v{ver_num})" if ver_num else ""
    authors = _active_authors(submission)
    greeting = authors[0].full_name if len(authors) == 1 else "Scholars"
    _safe_send(
        subject=f"[Setubandha Journal] Submission Approved: {submission.title}",
        message=(
            f"Namaste {greeting},\n\n"
            f"We are pleased to inform you that your {submission.get_submission_type_display()} "
            f"'{submission.title}'{ver_label} has been approved.\n\n"
            f"You can view your approved submission and comments here:\n{detail_url}\n"
            f"{_EMAIL_FOOTER}"
        ),
        recipients=[a.email for a in authors],
    )
    _create_portal_alerts(
        authors,
        title="Congratulations! Submission Approved",
        message=f"Your {submission.get_submission_type_display()} '{submission.title}'{ver_label} has been approved.",
        action_url=action_path,
        submission=submission,
        level=PortalNotification.Level.SUCCESS,
    )


def notify_coordinator_reviewer_decision(
    submission, feedback, approved_count, needs_rev_count, total_assigned, request=None
):
    coordinators = _active_coordinators()
    detail_path = f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={feedback.version.version_number}"
    detail_url = _build_url(f"{detail_path}&as=coordinator", request)
    tally_parts = []
    if approved_count:
        tally_parts.append(f"{approved_count}/{total_assigned} Approved")
    if needs_rev_count:
        tally_parts.append(f"{needs_rev_count}/{total_assigned} Needs Revision")
    tally = ", ".join(tally_parts) or "Updated"

    _safe_send(
        subject=f"[Setubandha Journal] Reviewer Decision ({feedback.get_recommendation_display()}): {submission.title}",
        message=(
            f"Namaste Coordinator,\n\n"
            f"{feedback.reviewer.full_name} submitted a decision on v{feedback.version.version_number} "
            f"of '{submission.title}':\n"
            f"Decision: {feedback.get_recommendation_display()}\n"
            f"Reviewer Tally: {tally}\n\n"
            f"Open the submission to review feedback and issue the final decision:\n{detail_url}\n"
            f"{_EMAIL_FOOTER}"
        ),
        recipients=[c.email for c in coordinators],
    )
    level = (
        PortalNotification.Level.SUCCESS
        if feedback.recommendation == feedback.Recommendation.APPROVE
        else PortalNotification.Level.WARNING
    )
    _create_portal_alerts(
        coordinators,
        title=f"Reviewer Decision: {feedback.get_recommendation_display()}",
        message=f"{feedback.reviewer.full_name} marked '{submission.title}' (v{feedback.version.version_number}) as {feedback.get_recommendation_display()} ({tally}).",
        action_url=detail_path,
        submission=submission,
        level=level,
    )


def notify_review_submitted(submission, feedback, request=None):
    if submission.status == submission.Status.APPROVED:
        notify_paper_approved(submission, version=feedback.version, request=request)
        return

    detail_path = f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={feedback.version.version_number}"
    detail_url = _build_url(f"{detail_path}&as=student", request)
    revise_url = _build_url(f"{reverse('reviews:upload_revision', args=[submission.pk])}?as=student", request)

    next_action = f"View the review and highlighted comments:\n{detail_url}\n"
    if submission.status == submission.Status.REVISIONS_REQUESTED:
        next_action += f"\nWhen ready, upload your revised version here:\n{revise_url}\n"

    authors = _active_authors(submission)
    greeting = authors[0].full_name if len(authors) == 1 else "Scholars"
    _safe_send(
        subject=f"[Setubandha Journal] Review Update on '{submission.title}'",
        message=(
            f"Namaste {greeting},\n\n"
            f"A review decision has been posted on version v{feedback.version.version_number} "
            f"of your {submission.get_submission_type_display()} '{submission.title}'.\n"
            f"Decision: {feedback.get_recommendation_display()}\n"
            f"Current Status: {submission.get_status_display()}\n\n"
            f"{next_action}"
            f"{_EMAIL_FOOTER}"
        ),
        recipients=[a.email for a in authors],
    )
    _create_portal_alerts(
        authors,
        title=f"Revision Requested (v{feedback.version.version_number})",
        message=f"Your submission '{submission.title}' needs revision. Open it to view the highlighted comments.",
        action_url=detail_path,
        submission=submission,
        level=PortalNotification.Level.WARNING,
    )


def notify_revision_uploaded(submission, version, request=None):
    teachers = list(submission.assigned_teachers.filter(is_active=True))
    coordinators = _active_coordinators()
    detail_path = f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={version.version_number}"

    response_excerpt = (version.response_to_reviewers or "").strip()
    response_block = (
        f"\nScholar's Response to Reviewers:\n{response_excerpt[:400]}\n" if response_excerpt else ""
    )

    if teachers:
        teacher_url = _build_url(f"{detail_path}&as=teacher", request)
        _safe_send(
            subject=f"[Setubandha Journal] Revision v{version.version_number} Uploaded: {submission.title}",
            message=(
                f"Namaste Reviewer,\n\n"
                f"{submission.student.full_name} has uploaded revision v{version.version_number} "
                f"for '{submission.title}'.\n"
                f"{response_block}\n"
                f"Open v{version.version_number} to review the revised document and submit your decision:\n{teacher_url}\n"
                f"{_EMAIL_FOOTER}"
            ),
            recipients=[t.email for t in teachers],
        )
        _create_portal_alerts(
            teachers,
            title=f"Revision v{version.version_number} Uploaded",
            message=f"{submission.student.full_name} uploaded v{version.version_number} of '{submission.title}'.",
            action_url=detail_path,
            submission=submission,
            level=PortalNotification.Level.INFO,
        )

    teacher_ids = {t.id for t in teachers}
    coord_only = [c for c in coordinators if c.id not in teacher_ids]
    if coord_only:
        coord_url = _build_url(f"{detail_path}&as=coordinator", request)
        _safe_send(
            subject=f"[Setubandha Journal] Revision v{version.version_number} Uploaded: {submission.title}",
            message=(
                f"Namaste Coordinator,\n\n"
                f"{submission.student.full_name} has uploaded revision v{version.version_number} "
                f"for '{submission.title}'.\n"
                f"{response_block}\n"
                f"Open v{version.version_number} to track or review the revision:\n{coord_url}\n"
                f"{_EMAIL_FOOTER}"
            ),
            recipients=[c.email for c in coord_only],
        )
        _create_portal_alerts(
            coord_only,
            title=f"Revision v{version.version_number} Uploaded",
            message=f"{submission.student.full_name} uploaded v{version.version_number} of '{submission.title}'.",
            action_url=detail_path,
            submission=submission,
            level=PortalNotification.Level.INFO,
        )


def notify_student_comments_updated(submission, version, request=None):
    """Notify scholar when a reviewer or coordinator adds more comments/highlights after Needs Revision."""
    ver_num = (
        version.version_number
        if version
        else (submission.latest_version.version_number if submission.latest_version else 1)
    )
    detail_path = f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={ver_num}"
    detail_url = _build_url(f"{detail_path}&as=student", request)
    revise_url = _build_url(f"{reverse('reviews:upload_revision', args=[submission.pk])}?as=student", request)
    authors = _active_authors(submission)
    greeting = authors[0].full_name if len(authors) == 1 else "Scholars"
    if getattr(settings, "EMAIL_SEND_COMMENT_UPDATE_EMAILS", False):
        _safe_send(
            subject=f"[Setubandha Journal] Updated Comments on v{ver_num}: {submission.title}",
            message=(
                f"Namaste {greeting},\n\n"
                f"Additional highlights or comments have been added to version v{ver_num} "
                f"of your {submission.get_submission_type_display()} '{submission.title}'.\n\n"
                f"View the updated feedback:\n{detail_url}\n\n"
                f"Upload your revised version when ready:\n{revise_url}\n"
                f"{_EMAIL_FOOTER}"
            ),
            recipients=[a.email for a in authors],
        )
    _create_portal_alerts(
        authors,
        title=f"Updated Comments on v{ver_num}",
        message=f"Additional highlights or comments were added to '{submission.title}' (v{ver_num}).",
        action_url=detail_path,
        submission=submission,
        level=PortalNotification.Level.WARNING,
    )
