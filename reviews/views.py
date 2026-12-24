import csv
import json
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.models import User
from accounts.utils import get_ta_invite_token, get_teacher_invite_token

from .converters import generate_pdf_preview, render_docx_to_safe_html
from .drive_archive import (
    archive_submission_to_drive,
    is_drive_archive_configured,
    open_version_file,
)
from .exporters import export_annotated_docx, export_annotated_pdf
from .gdocs_importer import import_google_doc_comments_for_version
from .forms import (
    AddCoAuthorForm,
    AssignReviewersForm,
    ReviewFeedbackForm,
    RevisionUploadForm,
    SubmissionCommentForm,
    SubmissionCreateForm,
)
from .models import (
    ActivityLog,
    AnnotationReply,
    PdfAnnotation,
    PortalNotification,
    ReviewFeedback,
    Submission,
    SubmissionComment,
    SubmissionVersion,
)
from .notifications import (
    notify_coauthor_added,
    notify_coordinator_reviewer_decision,
    notify_paper_approved,
    notify_paper_submitted,
    notify_review_submitted,
    notify_revision_uploaded,
    notify_student_comments_updated,
    notify_student_upload_confirmed,
    notify_teacher_assigned,
)
from .roster import EXPECTED_SCHOLAR_ROSTER, normalize_person_name


def _can_view_submission(user, submission):
    if user.is_coordinator or user.is_ta:
        return True
    if submission.is_author(user):
        return True
    if user.is_teacher and submission.assigned_teachers.filter(id=user.id).exists():
        return True
    return False


def _maybe_notify_student_of_comment_update(request, submission, version, is_internal):
    """
    If a reviewer/admin/TA adds public comments/highlights after Needs Revision is already active,
    notify the scholar (throttled to at most once every 60 minutes per submission to avoid spam).
    """
    if is_internal:
        return
    if not (request.user.is_teacher or request.user.is_coordinator or request.user.is_ta):
        return
    if submission.status != Submission.Status.REVISIONS_REQUESTED:
        return
    cutoff = timezone.now() - timedelta(minutes=60)
    recently_sent = ActivityLog.objects.filter(
        submission=submission,
        action="Notified Scholar of Updated Comments",
        created_at__gte=cutoff,
    ).exists()
    if recently_sent:
        return
    ActivityLog.objects.create(
        submission=submission,
        actor=request.user,
        action="Notified Scholar of Updated Comments",
        details=f"Sent updated feedback alert for v{version.version_number if version else 1}",
    )
    notify_student_comments_updated(submission, version, request=request)


def _author_label_for(submission, author, viewer):
    if not author:
        return ""
    if (
        submission.review_visibility == Submission.Visibility.SINGLE_BLIND
        and not viewer.is_coordinator
        and author.is_teacher
        and author.id != viewer.id
    ):
        return submission.reviewer_label_for(author, viewer)
    return author.full_name


def _serialize_reply(reply, submission, viewer):
    author_label = (
        reply.external_author_name
        if reply.external_author_name
        else _author_label_for(submission, reply.author, viewer)
    )
    return {
        "id": reply.id,
        "author_label": author_label,
        "body": reply.body,
        "created_at": timezone.localtime(reply.created_at).strftime("%d %b %Y, %H:%M"),
        "can_delete": viewer.is_coordinator or reply.author_id == viewer.id,
    }


def _serialize_annotation(ann, submission, viewer):
    replies = [
        _serialize_reply(r, submission, viewer)
        for r in ann.replies.select_related("author").all()
    ]
    author_label = (
        ann.external_author_name
        if ann.external_author_name
        else _author_label_for(submission, ann.author, viewer)
    )
    return {
        "id": ann.id,
        "version_number": ann.version.version_number,
        "annotation_type": ann.annotation_type,
        "color": ann.color,
        "page_number": ann.page_number,
        "selected_text": ann.selected_text,
        "rects": ann.rects_json or [],
        "body": ann.body,
        "is_internal": ann.is_internal,
        "is_resolved": ann.is_resolved,
        "is_imported_from_previous_review": ann.is_imported_from_previous_review,
        "resolved_by_label": _author_label_for(submission, ann.resolved_by, viewer) if ann.resolved_by else "",
        "resolved_at": timezone.localtime(ann.resolved_at).strftime("%d %b %Y, %H:%M") if ann.resolved_at else None,
        "author_label": author_label,
        "can_edit": viewer.is_coordinator or ann.author_id == viewer.id,
        "can_delete": viewer.is_coordinator or ann.author_id == viewer.id,
        "created_at": timezone.localtime(ann.created_at).strftime("%d %b %Y, %H:%M"),
        "replies": replies,
    }


def _sanitize_rects(raw_rects):
    if not isinstance(raw_rects, list) or not raw_rects or len(raw_rects) > 200:
        return None
    cleaned = []
    for r in raw_rects:
        if not isinstance(r, dict):
            return None
        try:
            x = max(0.0, min(1.0, float(r.get("x", 0))))
            y = max(0.0, min(1.0, float(r.get("y", 0))))
            w = max(0.0, min(1.0, float(r.get("w", 0))))
            h = max(0.0, min(1.0, float(r.get("h", 0))))
        except (TypeError, ValueError):
            return None
        cleaned.append({"x": round(x, 5), "y": round(y, 5), "w": round(w, 5), "h": round(h, 5)})
    return cleaned


@login_required
def dashboard_view(request):
    user = request.user
    status_filter = request.GET.get("status", "").strip()
    type_filter = request.GET.get("type", "").strip()
    needs_action = request.GET.get("needs_action", "").strip() == "1"
    query = request.GET.get("q", "").strip()
    is_staff_view = user.is_coordinator or user.is_teacher or user.is_ta
    active_tab = request.GET.get("tab", "").strip().lower()
    if is_staff_view and status_filter == Submission.Status.APPROVED:
        active_tab = "approved"
        status_filter = ""
    if not is_staff_view or active_tab != "approved":
        active_tab = "active"

    if user.is_coordinator or user.is_ta:
        base_qs = Submission.objects.select_related("student").prefetch_related(
            "co_authors", "assigned_teachers", "versions", "reviews", "pdf_annotations__author", "comments__author"
        )
        action_statuses = [Submission.Status.SUBMITTED, Submission.Status.RESUBMITTED]
    elif user.is_teacher:
        base_qs = user.assigned_submissions.select_related("student").prefetch_related(
            "co_authors", "assigned_teachers", "versions", "reviews", "pdf_annotations__author", "comments__author"
        )
        action_statuses = [Submission.Status.UNDER_REVIEW, Submission.Status.RESUBMITTED]
    else:
        base_qs = (
            Submission.objects.filter(Q(student=user) | Q(co_authors=user))
            .distinct()
            .select_related("student")
            .prefetch_related("co_authors", "assigned_teachers", "versions", "reviews")
        )
        action_statuses = [Submission.Status.REVISIONS_REQUESTED]

    active_qs = base_qs.exclude(status=Submission.Status.APPROVED) if is_staff_view else base_qs
    approved_count = base_qs.filter(status=Submission.Status.APPROVED).count()

    counts = {
        "total": active_qs.count(),
        "needs_action": active_qs.filter(status__in=action_statuses).count(),
        "under_review": active_qs.filter(status=Submission.Status.UNDER_REVIEW).count(),
        "revisions": active_qs.filter(status=Submission.Status.REVISIONS_REQUESTED).count(),
        "approved": approved_count,
    }

    if is_staff_view and active_tab == "approved":
        submissions = base_qs.filter(status=Submission.Status.APPROVED)
        needs_action = False
        status_filter = ""
    else:
        submissions = active_qs
        if needs_action:
            submissions = submissions.filter(status__in=action_statuses)
        elif status_filter:
            submissions = submissions.filter(status=status_filter)

    if type_filter in {c[0] for c in Submission.SubmissionType.choices}:
        submissions = submissions.filter(submission_type=type_filter)
    else:
        type_filter = ""

    if query:
        submissions = submissions.filter(
            Q(title__icontains=query)
            | Q(iks_domain__icontains=query)
            | Q(student__full_name__icontains=query)
            | Q(student__enrollment_id__icontains=query)
            | Q(co_authors__full_name__icontains=query)
            | Q(co_authors__enrollment_id__icontains=query)
        ).distinct()

    submission_rows = []
    for sub in submissions:
        versions_list = list(sub.versions.all())
        latest_ver = versions_list[0] if versions_list else None
        assigned_teachers_list = list(sub.assigned_teachers.all())
        assigned_ids = {t.id for t in assigned_teachers_list}
        latest_reviews = [r for r in sub.reviews.all() if latest_ver and r.version_id == latest_ver.id]
        assigned_latest_reviews = [r for r in latest_reviews if r.reviewer_id in assigned_ids]
        reviewed_teacher_ids = {r.reviewer_id for r in assigned_latest_reviews}
        approved_by_reviewers_count = sum(
            1 for r in assigned_latest_reviews if r.recommendation == ReviewFeedback.Recommendation.APPROVE
        )
        needs_rev_by_reviewers_count = sum(
            1 for r in assigned_latest_reviews if r.recommendation == ReviewFeedback.Recommendation.NEEDS_REVIEW
        )
        reviewed_all_ids = {r.reviewer_id for r in latest_reviews}
        user_reviewed_latest = user.id in reviewed_all_ids

        has_ongoing_review = False
        if (
            is_staff_view
            and latest_ver
            and sub.status not in {Submission.Status.APPROVED, Submission.Status.REJECTED}
        ):
            latest_ann_authors = {
                a.author_id
                for a in sub.pdf_annotations.all()
                if a.version_id == latest_ver.id
                and not a.is_imported_from_previous_review
                and (a.author.is_teacher or a.author.is_coordinator)
            }
            latest_comment_authors = {
                c.author_id
                for c in sub.comments.all()
                if c.version_id == latest_ver.id and (c.author.is_teacher or c.author.is_coordinator)
            }
            staff_commented_ids = latest_ann_authors | latest_comment_authors
            if user.is_teacher:
                has_ongoing_review = (user.id in staff_commented_ids) and not user_reviewed_latest
            elif user.is_coordinator:
                has_ongoing_review = bool(staff_commented_ids - reviewed_all_ids)

        co_authors_list = list(sub.co_authors.all())
        submission_rows.append(
            {
                "submission": sub,
                "latest_version": latest_ver,
                "co_authors": co_authors_list,
                "is_coauthor": (not is_staff_view and sub.student_id != user.id),
                "assigned_teachers": assigned_teachers_list,
                "assigned_count": len(assigned_ids),
                "reviewed_latest_count": len(reviewed_teacher_ids),
                "approved_by_reviewers_count": approved_by_reviewers_count,
                "needs_rev_by_reviewers_count": needs_rev_by_reviewers_count,
                "user_reviewed_latest": user_reviewed_latest,
                "has_ongoing_review": has_ongoing_review,
            }
        )

    teacher_invite_url = ""
    ta_invite_url = ""
    if user.is_coordinator:
        teacher_invite_url = request.build_absolute_uri(
            reverse("accounts:register_teacher", args=[get_teacher_invite_token()])
        )
        ta_invite_url = request.build_absolute_uri(
            reverse("accounts:register_ta", args=[get_ta_invite_token()])
        )

    unread_qs = PortalNotification.objects.filter(recipient=user, is_read=False)
    if type_filter:
        unread_qs = unread_qs.filter(Q(submission__isnull=True) | Q(submission__submission_type=type_filter))
    unread_notifications = list(unread_qs[:5])

    return render(
        request,
        "reviews/dashboard.html",
        {
            "submission_rows": submission_rows,
            "counts": counts,
            "status_choices": Submission.Status.choices,
            "type_choices": Submission.SubmissionType.choices,
            "status_filter": status_filter,
            "type_filter": type_filter,
            "needs_action": needs_action,
            "query": query,
            "is_staff_view": is_staff_view,
            "active_tab": active_tab,
            "teacher_invite_url": teacher_invite_url,
            "ta_invite_url": ta_invite_url,
            "unread_notifications": unread_notifications,
        },
    )


@login_required
def submission_create_view(request):
    if not request.user.is_student:
        raise PermissionDenied("Only scholars can submit papers.")

    form = SubmissionCreateForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        submission = form.save(commit=False)
        submission.student = request.user
        submission.status = Submission.Status.SUBMITTED
        submission.save()

        co_authors = form.get_resolved_coauthors()
        if co_authors:
            submission.co_authors.set(co_authors)

        version = SubmissionVersion.objects.create(
            submission=submission,
            version_number=1,
            pdf_file=form.cleaned_data["pdf_file"],
            google_docs_url=form.cleaned_data.get("google_docs_url", ""),
            uploaded_by=request.user,
        )
        generate_pdf_preview(version)
        gdoc_note = ""
        if version.google_docs_url and not getattr(settings, "IS_TESTING", False):
            try:
                res = import_google_doc_comments_for_version(version, actor=request.user)
                if res["imported"]:
                    gdoc_note = f" Extracted {res['imported']} comment(s) from the linked Google Doc."
            except Exception:
                pass
        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action=f"Submitted {submission.get_submission_type_display()} (v1)",
            details=(
                f"Title: {submission.title}"
                + (f" | Co-Authors: {', '.join(u.full_name for u in co_authors)}" if co_authors else "")
            ),
        )
        notify_paper_submitted(submission, version, request=request)
        notify_student_upload_confirmed(submission, version, request=request)
        if co_authors:
            notify_coauthor_added(submission, co_authors, added_by=request.user, request=request)
        messages.success(
            request,
            f"{submission.get_submission_type_display()} submitted (v1) successfully!{gdoc_note}",
        )
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(request, "reviews/submission_create.html", {"form": form})


@login_required
def submission_detail_view(request, pk):
    submission = get_object_or_404(
        Submission.objects.select_related("student").prefetch_related(
            "versions",
            "co_authors",
            "assigned_teachers",
            "reviews__reviewer",
            "reviews__version",
            "comments__author",
            "comments__version",
            "activity_logs__actor",
        ),
        pk=pk,
    )
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")

    # Auto-dismiss unread portal alerts for this submission once opened
    PortalNotification.objects.filter(
        recipient=request.user, submission=submission, is_read=False
    ).update(is_read=True)

    versions = submission.versions.all()
    selected_vid = request.GET.get("v")
    active_version = (
        versions.filter(version_number=selected_vid).first() if selected_vid else versions.first()
    )

    reviews_display = []
    for fb in submission.reviews.all():
        reviews_display.append(
            {
                "feedback": fb,
                "reviewer_label": submission.reviewer_label_for(fb.reviewer, request.user),
                "can_see_confidential": request.user.is_coordinator or fb.reviewer_id == request.user.id,
            }
        )

    is_editorial_staff = request.user.is_teacher or request.user.is_coordinator or request.user.is_ta

    comments_display = []
    for c in submission.comments.all():
        if c.is_internal and not is_editorial_staff:
            continue
        if (
            submission.review_visibility == Submission.Visibility.SINGLE_BLIND
            and not request.user.is_coordinator
            and c.author.is_teacher
            and c.author_id != request.user.id
        ):
            author_label = submission.reviewer_label_for(c.author, request.user)
        else:
            author_label = c.author.full_name
        comments_display.append(
            {
                "comment": c,
                "author_label": author_label,
                "can_delete": c.author_id == request.user.id,
            }
        )

    logs_display = []
    for log in submission.activity_logs.all():
        if log.action.endswith("(Internal)") and not is_editorial_staff:
            continue
        actor_label = _author_label_for(submission, log.actor, request.user) if log.actor else ""
        logs_display.append({"log": log, "actor_label": actor_label})

    can_review = (
        request.user.is_coordinator
        or (request.user.is_teacher and submission.assigned_teachers.filter(id=request.user.id).exists())
    )
    is_finalized = submission.status in {Submission.Status.APPROVED, Submission.Status.REJECTED}
    can_upload_revision = submission.is_author(request.user) and not is_finalized
    can_manage_coauthors = (request.user.id == submission.student_id) or request.user.is_coordinator
    co_authors = list(submission.co_authors.all())

    latest_version = versions.first()
    my_latest_review = (
        ReviewFeedback.objects.filter(
            submission=submission, version=latest_version, reviewer=request.user
        ).first()
        if (can_review and latest_version)
        else None
    )
    assigned_ids = {t.id for t in submission.assigned_teachers.all()}
    assigned_latest_reviews = (
        [
            fb
            for fb in submission.reviews.all()
            if latest_version and fb.version_id == latest_version.id and fb.reviewer_id in assigned_ids
        ]
        if latest_version
        else []
    )
    reviewed_latest_ids = {fb.reviewer_id for fb in assigned_latest_reviews}
    approved_by_reviewers_count = sum(
        1 for fb in assigned_latest_reviews if fb.recommendation == ReviewFeedback.Recommendation.APPROVE
    )
    needs_rev_by_reviewers_count = sum(
        1 for fb in assigned_latest_reviews if fb.recommendation == ReviewFeedback.Recommendation.NEEDS_REVIEW
    )

    annotations_count = 0
    docx_html = ""
    if active_version:
        ann_qs = PdfAnnotation.objects.filter(submission=submission, version=active_version)
        if not is_editorial_staff:
            ann_qs = ann_qs.filter(is_internal=False)
        annotations_count = ann_qs.count()
        if not active_version.has_pdf_preview and active_version.is_docx:
            docx_html = render_docx_to_safe_html(active_version)

    return render(
        request,
        "reviews/submission_detail.html",
        {
            "submission": submission,
            "versions": versions,
            "active_version": active_version,
            "docx_html": docx_html,
            "reviews_display": reviews_display,
            "comments_display": comments_display,
            "annotations_count": annotations_count,
            "logs_display": logs_display,
            "comment_form": SubmissionCommentForm(),
            "review_form": ReviewFeedbackForm(),
            "can_review": can_review,
            "can_use_faculty_comment_tools": is_editorial_staff,
            "is_finalized": is_finalized,
            "can_upload_revision": can_upload_revision,
            "can_delete_submission": (request.user.id == submission.student_id),
            "can_manage_coauthors": can_manage_coauthors,
            "co_authors": co_authors,
            "add_coauthor_form": AddCoAuthorForm(submission=submission),
            "my_latest_review": my_latest_review,
            "assigned_count": len(assigned_ids),
            "reviewed_latest_count": len(reviewed_latest_ids),
            "approved_by_reviewers_count": approved_by_reviewers_count,
            "needs_rev_by_reviewers_count": needs_rev_by_reviewers_count,
            "can_archive_to_drive": (
                request.user.is_coordinator
                and submission.status == Submission.Status.APPROVED
                and is_drive_archive_configured()
                and any(bool(v.pdf_file and v.pdf_file.name) for v in versions)
            ),
        },
    )


@login_required
def add_comment_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")

    if request.method == "POST":
        form = SubmissionCommentForm(request.POST)
        if form.is_valid():
            comment = form.save(commit=False)
            comment.submission = submission
            comment.author = request.user
            version_num = request.POST.get("version_number")
            if version_num:
                comment.version = submission.versions.filter(version_number=version_num).first()
            if not comment.version:
                comment.version = submission.latest_version
            if not (request.user.is_teacher or request.user.is_coordinator or request.user.is_ta):
                comment.is_internal = False
            comment.save()

            ActivityLog.objects.create(
                submission=submission,
                actor=request.user,
                action="Added Portal Comment" + (" (Internal)" if comment.is_internal else ""),
                details=(f"[{comment.page_ref}] " if comment.page_ref else "") + comment.body[:180],
            )
            _maybe_notify_student_of_comment_update(request, submission, comment.version, comment.is_internal)
            messages.success(request, "Comment posted.")
        else:
            messages.error(request, "Please enter a valid comment.")

    v = request.POST.get("version_number")
    url = reverse("reviews:submission_detail", args=[submission.pk])
    return redirect(f"{url}?v={v}" if v else url)


@login_required
@require_http_methods(["POST"])
def delete_comment_view(request, pk, comment_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")

    comment = get_object_or_404(SubmissionComment, pk=comment_id, submission=submission)
    if comment.author_id != request.user.id:
        raise PermissionDenied("You can only delete general comments that you posted.")

    v_num = request.POST.get("version_number") or (comment.version.version_number if comment.version else "")
    is_internal = comment.is_internal
    comment.delete()

    ActivityLog.objects.create(
        submission=submission,
        actor=request.user,
        action="Deleted Portal Comment" + (" (Internal)" if is_internal else ""),
    )
    messages.success(request, "Comment deleted.")
    detail_url = reverse("reviews:submission_detail", args=[submission.pk])
    return redirect(f"{detail_url}?v={v_num}" if v_num else detail_url)


@login_required
def upload_revision_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    if not submission.is_author(request.user):
        raise PermissionDenied("Only an author of this submission can upload a revision.")

    if submission.status in {Submission.Status.APPROVED, Submission.Status.REJECTED}:
        raise PermissionDenied("This submission has been finalized and can no longer be revised.")

    latest = submission.latest_version
    form = RevisionUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        next_num = (latest.version_number + 1) if latest else 1
        version = SubmissionVersion.objects.create(
            submission=submission,
            version_number=next_num,
            pdf_file=form.cleaned_data["pdf_file"],
            google_docs_url=form.cleaned_data.get("google_docs_url", ""),
            response_to_reviewers=form.cleaned_data["response_to_reviewers"],
            uploaded_by=request.user,
        )
        generate_pdf_preview(version)
        gdoc_note = ""
        if version.google_docs_url and not getattr(settings, "IS_TESTING", False):
            try:
                res = import_google_doc_comments_for_version(version, actor=request.user)
                if res["imported"]:
                    gdoc_note = f" Extracted {res['imported']} comment(s) from the linked Google Doc."
            except Exception:
                pass
        submission.status = Submission.Status.RESUBMITTED
        submission.save(update_fields=["status", "updated_at"])

        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action=f"Uploaded Revision (v{next_num})",
            details=version.response_to_reviewers[:300],
        )
        notify_revision_uploaded(submission, version, request=request)
        notify_student_upload_confirmed(submission, version, request=request)
        PortalNotification.objects.filter(
            recipient=request.user, submission=submission, is_read=False
        ).update(is_read=True)
        messages.success(request, f"Revision v{next_num} uploaded and reviewers notified.{gdoc_note}")
        return redirect("reviews:submission_detail", pk=submission.pk)

    latest_reviews = []
    open_annotations = []
    if latest:
        for fb in submission.reviews.filter(version=latest).select_related("reviewer"):
            latest_reviews.append(
                {
                    "feedback": fb,
                    "reviewer_label": submission.reviewer_label_for(fb.reviewer, request.user),
                }
            )
        ann_qs = PdfAnnotation.objects.filter(
            submission=submission, version=latest, is_resolved=False, is_internal=False
        ).select_related("author")
        for ann in ann_qs:
            open_annotations.append(
                {
                    "annotation": ann,
                    "author_label": _author_label_for(submission, ann.author, request.user),
                }
            )

    return render(
        request,
        "reviews/upload_revision.html",
        {
            "submission": submission,
            "latest_version": latest,
            "latest_reviews": latest_reviews,
            "open_annotations": open_annotations,
            "form": form,
        },
    )


@login_required
def submit_review_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    is_assigned_teacher = (
        request.user.is_teacher and submission.assigned_teachers.filter(id=request.user.id).exists()
    )
    if not (is_assigned_teacher or request.user.is_coordinator):
        raise PermissionDenied("Only assigned reviewers or coordinators can submit reviews.")

    if (
        submission.status in {Submission.Status.APPROVED, Submission.Status.REJECTED}
        and not request.user.is_coordinator
    ):
        raise PermissionDenied("This submission has been finalized and reviews are locked.")

    latest = submission.latest_version
    if not latest:
        messages.error(request, "Cannot review a submission with no uploaded PDF.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    existing_review = ReviewFeedback.objects.filter(
        submission=submission, version=latest, reviewer=request.user
    ).first()

    form = ReviewFeedbackForm(request.POST or None, instance=existing_review)
    if request.method == "POST" and form.is_valid():
        is_update = existing_review is not None
        feedback = form.save(commit=False)
        feedback.submission = submission
        feedback.version = latest
        feedback.reviewer = request.user
        feedback.save()

        rec_to_status = {
            ReviewFeedback.Recommendation.APPROVE: Submission.Status.APPROVED,
            ReviewFeedback.Recommendation.NEEDS_REVIEW: Submission.Status.REVISIONS_REQUESTED,
        }

        if request.user.is_coordinator:
            # Admin / Coordinator issues the final status decision to the scholar
            submission.status = rec_to_status.get(feedback.recommendation, Submission.Status.UNDER_REVIEW)
            submission.save(update_fields=["status", "updated_at"])
            ActivityLog.objects.create(
                submission=submission,
                actor=request.user,
                action=f"{'Updated' if is_update else 'Submitted'} Final Decision on v{latest.version_number}",
                details=f"Decision: {feedback.get_recommendation_display()}",
            )
            notify_review_submitted(submission, feedback, request=request)
            if submission.status == Submission.Status.APPROVED:
                author_ids = {submission.student_id} | set(submission.co_authors.values_list("id", flat=True))
                PortalNotification.objects.filter(
                    submission=submission, is_read=False
                ).exclude(recipient_id__in=author_ids).update(is_read=True)
                archive_submission_to_drive(submission, actor=request.user)
            else:
                PortalNotification.objects.filter(
                    recipient=request.user, submission=submission, is_read=False
                ).update(is_read=True)
            status_msg = (
                "Final decision updated and scholar notified."
                if is_update
                else "Final decision submitted and scholar notified."
            )
        else:
            # Teacher / Reviewer decision is forwarded to Admin with live tally badges
            assigned_ids = set(submission.assigned_teachers.values_list("id", flat=True))
            assigned_reviews = list(
                ReviewFeedback.objects.filter(
                    submission=submission, version=latest, reviewer_id__in=assigned_ids
                )
            )
            approved_count = sum(
                1 for r in assigned_reviews if r.recommendation == ReviewFeedback.Recommendation.APPROVE
            )
            needs_rev_count = sum(
                1 for r in assigned_reviews if r.recommendation == ReviewFeedback.Recommendation.NEEDS_REVIEW
            )
            total_assigned = max(1, len(assigned_ids))

            if needs_rev_count > 0:
                submission.status = Submission.Status.REVISIONS_REQUESTED
            else:
                submission.status = Submission.Status.UNDER_REVIEW
            submission.save(update_fields=["status", "updated_at"])

            if feedback.recommendation == ReviewFeedback.Recommendation.NEEDS_REVIEW:
                ActivityLog.objects.create(
                    submission=submission,
                    actor=request.user,
                    action=f"{'Updated' if is_update else 'Submitted'} Reviewer Decision on v{latest.version_number}",
                    details="Decision: Needs Revision (Sent to Scholar & Admin)",
                )
                notify_coordinator_reviewer_decision(
                    submission,
                    feedback,
                    approved_count=approved_count,
                    needs_rev_count=needs_rev_count,
                    total_assigned=total_assigned,
                    request=request,
                )
                notify_review_submitted(submission, feedback, request=request)
                status_msg = (
                    f"Decision {'updated' if is_update else 'submitted'} (Needs Revision) — "
                    "sent to both the Scholar and Admin."
                )
            else:
                ActivityLog.objects.create(
                    submission=submission,
                    actor=request.user,
                    action=f"{'Updated' if is_update else 'Submitted'} Reviewer Decision on v{latest.version_number}",
                    details=f"Decision: {feedback.get_recommendation_display()} (Forwarded to Admin)",
                )
                notify_coordinator_reviewer_decision(
                    submission,
                    feedback,
                    approved_count=approved_count,
                    needs_rev_count=needs_rev_count,
                    total_assigned=total_assigned,
                    request=request,
                )
                status_msg = (
                    f"Decision {'updated' if is_update else 'submitted'} ({feedback.get_recommendation_display()}) "
                    "and forwarded to the Admin."
                )

            PortalNotification.objects.filter(
                recipient=request.user, submission=submission, is_read=False
            ).update(is_read=True)

        messages.success(request, status_msg)
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(
        request,
        "reviews/submit_review.html",
        {
            "submission": submission,
            "latest_version": latest,
            "existing_review": existing_review,
            "form": form,
        },
    )


@login_required
def assign_reviewers_view(request, pk):
    if not request.user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")

    submission = get_object_or_404(Submission, pk=pk)
    previous_teacher_ids = set(submission.assigned_teachers.values_list("id", flat=True))
    previous_status = submission.status
    form = AssignReviewersForm(request.POST or None, instance=submission)

    if request.method == "POST" and form.is_valid():
        submission = form.save()
        current_teachers = list(submission.assigned_teachers.all())
        newly_assigned = [t for t in current_teachers if t.id not in previous_teacher_ids]

        if current_teachers and submission.status == Submission.Status.SUBMITTED:
            submission.status = Submission.Status.UNDER_REVIEW
            submission.save(update_fields=["status", "updated_at"])

        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action="Updated Reviewers / Settings",
            details=f"Assigned reviewers: {len(current_teachers)} | Visibility: {submission.get_review_visibility_display()} | Status: {submission.get_status_display()}",
        )
        if newly_assigned:
            notify_teacher_assigned(submission, newly_assigned, request=request)
        if previous_status != Submission.Status.APPROVED and submission.status == Submission.Status.APPROVED:
            notify_paper_approved(submission, version=submission.latest_version, request=request)
            author_ids = {submission.student_id} | set(submission.co_authors.values_list("id", flat=True))
            PortalNotification.objects.filter(
                submission=submission, is_read=False
            ).exclude(recipient_id__in=author_ids).update(is_read=True)
            archive_submission_to_drive(submission, actor=request.user)
        else:
            PortalNotification.objects.filter(
                recipient=request.user, submission=submission, is_read=False
            ).update(is_read=True)

        messages.success(request, "Reviewer assignment updated.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(request, "reviews/assign_reviewers.html", {"submission": submission, "form": form})


@login_required
@require_http_methods(["GET"])
def search_students_api_view(request):
    """Search active registered student accounts by name (or enrollment ID) for co-author selection."""
    q = (request.GET.get("q") or "").strip()
    exclude_sub_id = (request.GET.get("exclude_submission") or "").strip()

    qs = User.objects.filter(role=User.Role.STUDENT, is_active=True)
    if request.user.is_student:
        qs = qs.exclude(id=request.user.id)

    if exclude_sub_id.isdigit():
        sub = Submission.objects.filter(pk=int(exclude_sub_id)).first()
        if sub and (sub.student_id == request.user.id or request.user.is_coordinator):
            exclude_ids = {sub.student_id} | set(sub.co_authors.values_list("id", flat=True))
            qs = qs.exclude(id__in=exclude_ids)

    if q:
        qs = qs.filter(Q(full_name__icontains=q) | Q(enrollment_id__icontains=q))

    students = [
        {
            "id": u.id,
            "full_name": u.full_name,
            "enrollment_id": u.enrollment_id or "",
            "batch": u.batch or "",
        }
        for u in qs.order_by("full_name")[:15]
    ]
    return JsonResponse({"students": students})


@login_required
@require_http_methods(["POST"])
def add_coauthor_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    if request.user.id != submission.student_id and not request.user.is_coordinator:
        raise PermissionDenied("Only the primary author or coordinator can manage co-authors.")

    candidates = []
    student_id_raw = (request.POST.get("student_id") or "").strip()
    if student_id_raw.isdigit():
        student_obj = User.objects.filter(
            pk=int(student_id_raw), role=User.Role.STUDENT, is_active=True
        ).exclude(pk=submission.student_id).first()
        if not student_obj:
            messages.error(request, "Selected student account was not found.")
            return redirect("reviews:submission_detail", pk=submission.pk)
        candidates = [student_obj]
    else:
        form = AddCoAuthorForm(request.POST, submission=submission)
        if not form.is_valid():
            for err_list in form.errors.values():
                for err in err_list:
                    messages.error(request, err)
            return redirect("reviews:submission_detail", pk=submission.pk)
        candidates = form.cleaned_data["identifier"]

    existing_ids = set(submission.co_authors.values_list("id", flat=True))
    newly_added = [u for u in candidates if u.id not in existing_ids]
    if newly_added:
        submission.co_authors.add(*newly_added)
        names = ", ".join(u.full_name for u in newly_added)
        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action="Added Co-Author",
            details=f"Added: {names}",
        )
        notify_coauthor_added(submission, newly_added, added_by=request.user, request=request)
        messages.success(
            request,
            f"Added co-author(s): {names}. They now have access to this submission from their Student Dashboard.",
        )
    else:
        messages.info(request, "That scholar is already listed as a co-author on this submission.")

    return redirect("reviews:submission_detail", pk=submission.pk)


@login_required
@require_http_methods(["POST"])
def remove_coauthor_view(request, pk, user_id):
    submission = get_object_or_404(Submission, pk=pk)
    if request.user.id != submission.student_id and not request.user.is_coordinator:
        raise PermissionDenied("Only the primary author or coordinator can manage co-authors.")

    coauthor = submission.co_authors.filter(pk=user_id).first()
    if coauthor:
        submission.co_authors.remove(coauthor)
        PortalNotification.objects.filter(
            recipient=coauthor, submission=submission, is_read=False
        ).update(is_read=True)
        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action="Removed Co-Author",
            details=f"Removed: {coauthor.full_name}",
        )
        messages.success(request, f"Removed {coauthor.full_name} from co-authors.")
    return redirect("reviews:submission_detail", pk=submission.pk)


@login_required
@require_http_methods(["POST"])
def delete_submission_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    if request.user.id != submission.student_id:
        raise PermissionDenied("Only the submitting scholar can delete this submission.")

    title = submission.title
    # Delete stored manuscript and preview files from Neon Object Storage / local disk first
    for ver in submission.versions.all():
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

    # Cascades to versions, reviews, annotations, replies, comments, activity logs, and dashboard alerts
    submission.delete()
    messages.success(request, f"Deleted '{title}' permanently from the portal.")
    return redirect("reviews:dashboard")


@login_required
def download_version_pdf_view(request, pk, version_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this file.")
    version = get_object_or_404(SubmissionVersion, pk=version_id, submission=submission)
    want_download = request.GET.get("download") == "1"

    mime_by_ext = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".doc": "application/msword",
    }

    if not want_download and not version.is_pdf and version.has_pdf_preview:
        response = FileResponse(open_version_file(version, preview=True), content_type="application/pdf")
        filename = f"sub_{submission.id}_v{version.version_number}_preview.pdf"
        response["Content-Disposition"] = f'inline; filename="{filename}"'
        return response

    ext = version.file_ext
    content_type = mime_by_ext.get(ext, "application/octet-stream")
    response = FileResponse(open_version_file(version, preview=False), content_type=content_type)
    filename = f"sub_{submission.id}_v{version.version_number}{ext}"
    disposition = "attachment" if (want_download or ext != ".pdf") else "inline"
    response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    return response


@login_required
@require_http_methods(["POST"])
def archive_submission_drive_view(request, pk):
    if not request.user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")
    submission = get_object_or_404(Submission, pk=pk)
    if submission.status != Submission.Status.APPROVED:
        messages.warning(request, "Only approved submissions can be archived to Google Drive.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    archived, total = archive_submission_to_drive(submission, actor=request.user)
    if archived > 0:
        messages.success(
            request,
            f"Archived {archived}/{total} version file(s) to Google Drive and freed Neon storage.",
        )
    else:
        messages.error(
            request,
            "Could not archive to Google Drive. Ensure the updated Google Apps Script with Drive permissions is deployed.",
        )
    return redirect("reviews:submission_detail", pk=submission.pk)


@login_required
@require_http_methods(["POST"])
def import_gdoc_comments_view(request, pk, version_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")
    version = get_object_or_404(SubmissionVersion, pk=version_id, submission=submission)
    if not version.google_docs_url:
        messages.warning(request, "No Google Docs link is attached to this version.")
        return redirect(f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={version.version_number}")

    try:
        res = import_google_doc_comments_for_version(version, actor=request.user)
        if res["imported"] or res["replies_imported"]:
            messages.success(
                request,
                f"Extracted {res['imported']} comment(s) and {res['replies_imported']} reply(ies) "
                f"from the linked Google Doc into the PDF editor.",
            )
        elif res["total_found"] == 0:
            messages.info(request, "No comments were found in the linked Google Doc.")
        else:
            messages.info(request, "All comments from the linked Google Doc are already imported.")
    except Exception as exc:
        messages.error(request, str(exc))

    return redirect(f"{reverse('reviews:submission_detail', args=[submission.pk])}?v={version.version_number}")


@login_required
def export_annotated_version_view(request, pk, version_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this file.")
    version = get_object_or_404(SubmissionVersion, pk=version_id, submission=submission)
    fmt = request.GET.get("format", "pdf").strip().lower()
    is_faculty = request.user.is_teacher or request.user.is_coordinator or request.user.is_ta

    ann_qs = (
        PdfAnnotation.objects.filter(submission=submission, version=version)
        .select_related("author", "resolved_by", "version")
        .prefetch_related("replies__author")
    )
    if not is_faculty:
        ann_qs = ann_qs.filter(is_internal=False)
    serialized = [_serialize_annotation(ann, submission, request.user) for ann in ann_qs]

    if fmt == "docx":
        if not version.is_docx and not version.has_pdf_preview:
            messages.error(request, "Word (.docx) comment export is not available for this file.")
            return redirect("reviews:submission_detail", pk=submission.pk)
        data = export_annotated_docx(version, serialized)
        resp = HttpResponse(
            data,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        resp["Content-Disposition"] = f'attachment; filename="sub_{submission.id}_v{version.version_number}_commented.docx"'
        return resp

    if not version.has_pdf_preview:
        messages.error(request, "PDF comment export is not available for this file.")
        return redirect("reviews:submission_detail", pk=submission.pk)
    data = export_annotated_pdf(version, serialized)
    resp = HttpResponse(data, content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="sub_{submission.id}_v{version.version_number}_commented.pdf"'
    return resp


@login_required
@require_http_methods(["POST"])
def dismiss_notification_view(request, notif_id):
    notif = get_object_or_404(PortalNotification, pk=notif_id, recipient=request.user)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=["is_read"])
    return JsonResponse({"ok": True, "id": notif.id})


@login_required
@require_http_methods(["POST"])
def dismiss_all_notifications_view(request):
    PortalNotification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    return JsonResponse({"ok": True})


@login_required
@require_http_methods(["GET", "POST"])
def version_annotations_api_view(request, pk, version_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")
    version = get_object_or_404(SubmissionVersion, pk=version_id, submission=submission)
    is_faculty = request.user.is_teacher or request.user.is_coordinator or request.user.is_ta

    if request.method == "GET":
        qs = (
            PdfAnnotation.objects.filter(submission=submission, version=version)
            .select_related("author", "resolved_by", "version")
            .prefetch_related("replies__author")
        )
        if not is_faculty:
            qs = qs.filter(is_internal=False)
        data = [_serialize_annotation(ann, submission, request.user) for ann in qs]
        return JsonResponse({"annotations": data})

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    annotation_type = str(payload.get("annotation_type", PdfAnnotation.AnnotationType.HIGHLIGHT)).strip()
    valid_types = {c[0] for c in PdfAnnotation.AnnotationType.choices}
    if annotation_type not in valid_types:
        return JsonResponse({"error": "Invalid annotation type."}, status=400)

    color = str(payload.get("color", PdfAnnotation.Color.YELLOW)).strip()
    valid_colors = {c[0] for c in PdfAnnotation.Color.choices}
    if color not in valid_colors:
        return JsonResponse({"error": "Invalid highlight color."}, status=400)

    try:
        page_number = int(payload.get("page_number", 1))
    except (TypeError, ValueError):
        return JsonResponse({"error": "Invalid page number."}, status=400)
    if page_number < 1 or page_number > 10000:
        return JsonResponse({"error": "Page number out of range."}, status=400)

    rects = _sanitize_rects(payload.get("rects"))
    if rects is None:
        return JsonResponse({"error": "Valid highlight coordinates are required."}, status=400)

    selected_text = str(payload.get("selected_text", "") or "").strip()[:4000]
    body = str(payload.get("body", "") or "").strip()[:4000]
    if annotation_type == PdfAnnotation.AnnotationType.PIN and not body:
        return JsonResponse({"error": "Please enter a note for the pin."}, status=400)

    is_internal = bool(payload.get("is_internal", False)) if is_faculty else False

    ann = PdfAnnotation.objects.create(
        submission=submission,
        version=version,
        author=request.user,
        annotation_type=annotation_type,
        color=color,
        page_number=page_number,
        selected_text=selected_text,
        rects_json=rects,
        body=body,
        is_internal=is_internal,
    )

    snippet = body or selected_text or ann.get_annotation_type_display()
    ActivityLog.objects.create(
        submission=submission,
        actor=request.user,
        action="Added PDF Annotation" + (" (Internal)" if is_internal else ""),
        details=f"[v{version.version_number}, p.{page_number}] {snippet[:180]}",
    )
    _maybe_notify_student_of_comment_update(request, submission, version, is_internal)
    return JsonResponse({"annotation": _serialize_annotation(ann, submission, request.user)}, status=201)


@login_required
@require_http_methods(["PATCH", "DELETE"])
def annotation_detail_api_view(request, pk, annotation_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")

    ann = get_object_or_404(
        PdfAnnotation.objects.select_related("author", "resolved_by", "version"),
        pk=annotation_id,
        submission=submission,
    )
    is_faculty = request.user.is_teacher or request.user.is_coordinator or request.user.is_ta
    if ann.is_internal and not is_faculty:
        raise PermissionDenied("You do not have access to this internal note.")

    can_modify = request.user.is_coordinator or ann.author_id == request.user.id

    if request.method == "DELETE":
        if not can_modify:
            raise PermissionDenied("Only the author or a coordinator can delete this annotation.")
        ann_id = ann.id
        ann.delete()
        return JsonResponse({"deleted": True, "id": ann_id})

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    updated_fields = []
    if "is_resolved" in payload:
        new_resolved = bool(payload["is_resolved"])
        if new_resolved != ann.is_resolved:
            ann.is_resolved = new_resolved
            ann.resolved_by = request.user if new_resolved else None
            ann.resolved_at = timezone.now() if new_resolved else None
            updated_fields.extend(["is_resolved", "resolved_by", "resolved_at"])
            action_verb = "Resolved" if new_resolved else "Reopened"
            ActivityLog.objects.create(
                submission=submission,
                actor=request.user,
                action=f"{action_verb} PDF Annotation" + (" (Internal)" if ann.is_internal else ""),
                details=f"[v{ann.version.version_number}, p.{ann.page_number}] {(ann.body or ann.selected_text)[:160]}",
            )

    content_keys = {"body", "color", "annotation_type", "is_internal"}
    if any(k in payload for k in content_keys):
        if not can_modify:
            raise PermissionDenied("Only the author or a coordinator can edit this annotation.")
        if "body" in payload:
            new_body = str(payload.get("body", "") or "").strip()[:4000]
            if ann.annotation_type == PdfAnnotation.AnnotationType.PIN and not new_body:
                return JsonResponse({"error": "Pin note cannot be empty."}, status=400)
            ann.body = new_body
            updated_fields.append("body")
        if "color" in payload:
            color = str(payload.get("color", "")).strip()
            if color not in {c[0] for c in PdfAnnotation.Color.choices}:
                return JsonResponse({"error": "Invalid color."}, status=400)
            ann.color = color
            updated_fields.append("color")
        if "annotation_type" in payload:
            atype = str(payload.get("annotation_type", "")).strip()
            if atype not in {c[0] for c in PdfAnnotation.AnnotationType.choices}:
                return JsonResponse({"error": "Invalid annotation type."}, status=400)
            ann.annotation_type = atype
            updated_fields.append("annotation_type")
        if "is_internal" in payload and is_faculty:
            ann.is_internal = bool(payload["is_internal"])
            updated_fields.append("is_internal")

    if updated_fields:
        updated_fields.append("updated_at")
        ann.save(update_fields=list(dict.fromkeys(updated_fields)))

    return JsonResponse({"annotation": _serialize_annotation(ann, submission, request.user)})


@login_required
@require_http_methods(["POST"])
def annotation_reply_api_view(request, pk, annotation_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this submission.")

    ann = get_object_or_404(
        PdfAnnotation.objects.select_related("author", "resolved_by", "version"),
        pk=annotation_id,
        submission=submission,
    )
    is_faculty = request.user.is_teacher or request.user.is_coordinator or request.user.is_ta
    if ann.is_internal and not is_faculty:
        raise PermissionDenied("You do not have access to this internal note.")

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "Invalid JSON payload."}, status=400)

    body = str(payload.get("body", "") or "").strip()[:4000]
    if not body:
        return JsonResponse({"error": "Reply text cannot be empty."}, status=400)

    reply = AnnotationReply.objects.create(annotation=ann, author=request.user, body=body)
    ActivityLog.objects.create(
        submission=submission,
        actor=request.user,
        action="Replied to PDF Annotation" + (" (Internal)" if ann.is_internal else ""),
        details=f"[v{ann.version.version_number}, p.{ann.page_number}] {body[:180]}",
    )
    _maybe_notify_student_of_comment_update(request, submission, ann.version, ann.is_internal)
    return JsonResponse(
        {
            "reply": _serialize_reply(reply, submission, request.user),
            "annotation": _serialize_annotation(ann, submission, request.user),
        },
        status=201,
    )


def _deletable_students_qs():
    return User.objects.filter(role=User.Role.STUDENT, is_staff=False, is_superuser=False)


def _purge_student_accounts(users_qs):
    users = list(users_qs)
    if not users:
        return 0, 0
    user_ids = [u.id for u in users]
    owned_subs = Submission.objects.filter(student_id__in=user_ids).count()
    for ver in SubmissionVersion.objects.filter(submission__student_id__in=user_ids):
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
    for u in users:
        u.delete()
    return len(users), owned_subs


@login_required
def student_tracker_view(request):
    if not (request.user.is_ta or request.user.is_coordinator):
        raise PermissionDenied("Only TAs and coordinators can view the student submission tracker.")

    status_filter = request.GET.get("status", "").strip().lower()
    account_filter = request.GET.get("account", "").strip().lower()
    type_filter = request.GET.get("type", "").strip().lower()
    sort_by = request.GET.get("sort", "name").strip().lower()
    query = request.GET.get("q", "").strip()
    want_csv = request.GET.get("export", "").strip().lower() == "csv"

    all_users = list(User.objects.all())
    users_by_email = {u.email.strip().lower(): u for u in all_users if u.email}
    students = [u for u in all_users if u.role == User.Role.STUDENT]

    students_by_norm_name = {}
    for stu in students:
        key = normalize_person_name(stu.full_name)
        if key:
            students_by_norm_name.setdefault(key, []).append(stu)

    all_submissions = list(
        Submission.objects.select_related("student")
        .prefetch_related("co_authors", "versions")
        .order_by("-updated_at")
    )
    active_queue_count = sum(1 for s in all_submissions if s.status != Submission.Status.APPROVED)
    approved_papers_count = sum(1 for s in all_submissions if s.status == Submission.Status.APPROVED)

    papers_by_user_id = {}
    for sub in all_submissions:
        versions_list = list(sub.versions.all())
        latest_ver = versions_list[0] if versions_list else None
        author_entries = [(sub.student_id, False)]
        for co in sub.co_authors.all():
            if co.id != sub.student_id:
                author_entries.append((co.id, True))
        for uid, is_co in author_entries:
            papers_by_user_id.setdefault(uid, []).append(
                {
                    "submission": sub,
                    "latest_version": latest_ver,
                    "is_coauthor": is_co,
                }
            )

    def _build_student_row(stu, roster_email=""):
        papers = list(papers_by_user_id.get(stu.id, []))
        if not stu.is_active and not papers:
            account_status = "unverified"
            account_label = "Pending OTP"
            primary_status = "unverified"
            primary_status_label = "Pending Verification"
            status_keys = {"unverified"}
        elif not papers:
            account_status = "active"
            account_label = "Registered"
            primary_status = "not_submitted"
            primary_status_label = "Not Submitted"
            status_keys = {"not_submitted"}
        else:
            account_status = "active" if stu.is_active else "unverified"
            account_label = "Registered" if stu.is_active else "Pending OTP"
            primary_status = papers[0]["submission"].status
            primary_status_label = papers[0]["submission"].get_status_display()
            status_keys = {"submitted_any"} | {p["submission"].status for p in papers}
        return {
            "user": stu,
            "full_name": stu.full_name,
            "email": stu.email,
            "roster_email": roster_email if (roster_email and roster_email.lower() != stu.email.lower()) else "",
            "enrollment_id": stu.enrollment_id or "",
            "batch": stu.batch or "",
            "account_status": account_status,
            "account_label": account_label,
            "papers": papers,
            "primary_status": primary_status,
            "primary_status_label": primary_status_label,
            "status_keys": status_keys,
            "can_admin_delete": bool(
                request.user.is_coordinator
                and stu.role == User.Role.STUDENT
                and not stu.is_staff
                and not stu.is_superuser
            ),
        }

    all_rows = []
    seen_student_ids = set()

    for roster_name, roster_email in EXPECTED_SCHOLAR_ROSTER:
        email_key = roster_email.strip().lower()
        matched_user = users_by_email.get(email_key)
        if matched_user is None:
            norm = normalize_person_name(roster_name)
            candidates = [u for u in students_by_norm_name.get(norm, []) if u.id not in seen_student_ids]
            if len(candidates) == 1:
                matched_user = candidates[0]

        if matched_user is not None:
            if matched_user.role != User.Role.STUDENT:
                # Skip staff/TA/coordinator accounts that appear in the cohort CSV without student submissions
                if not papers_by_user_id.get(matched_user.id):
                    continue
            if matched_user.id in seen_student_ids:
                continue
            seen_student_ids.add(matched_user.id)
            all_rows.append(_build_student_row(matched_user, roster_email=roster_email))
        else:
            all_rows.append(
                {
                    "user": None,
                    "full_name": roster_name,
                    "email": roster_email,
                    "roster_email": "",
                    "enrollment_id": "",
                    "batch": "",
                    "account_status": "no_account",
                    "account_label": "No Account Yet",
                    "papers": [],
                    "primary_status": "no_account",
                    "primary_status_label": "No Account Yet",
                    "status_keys": {"no_account"},
                    "can_admin_delete": False,
                }
            )

    for stu in students:
        if stu.id not in seen_student_ids:
            seen_student_ids.add(stu.id)
            all_rows.append(_build_student_row(stu))

    counts = {
        "total": len(all_rows),
        "submitted_any": sum(1 for r in all_rows if r["papers"]),
        "not_submitted": sum(1 for r in all_rows if r["primary_status"] == "not_submitted"),
        "no_account": sum(1 for r in all_rows if r["account_status"] == "no_account"),
        "unverified": sum(1 for r in all_rows if r["account_status"] == "unverified"),
        "approved": sum(1 for r in all_rows if Submission.Status.APPROVED in r["status_keys"]),
        "revisions": sum(1 for r in all_rows if Submission.Status.REVISIONS_REQUESTED in r["status_keys"]),
    }

    valid_types = {c[0] for c in Submission.SubmissionType.choices}
    if type_filter not in valid_types:
        type_filter = ""

    filtered_rows = []
    q_lower = query.lower()
    for row in all_rows:
        if account_filter and row["account_status"] != account_filter:
            continue
        if status_filter and status_filter not in row["status_keys"]:
            continue

        papers_for_row = row["papers"]
        if type_filter:
            papers_for_row = [p for p in papers_for_row if p["submission"].submission_type == type_filter]
            if not papers_for_row:
                continue

        if q_lower:
            haystack_parts = [
                row["full_name"],
                row["email"],
                row["roster_email"],
                row["enrollment_id"],
                row["batch"],
            ]
            for p in papers_for_row:
                haystack_parts.append(p["submission"].title)
                haystack_parts.append(p["submission"].iks_domain)
            if not any(q_lower in (part or "").lower() for part in haystack_parts):
                continue

        if papers_for_row is not row["papers"]:
            row = {**row, "papers": papers_for_row}
        filtered_rows.append(row)

    status_rank = {
        "no_account": 0,
        "unverified": 1,
        "not_submitted": 2,
        Submission.Status.REVISIONS_REQUESTED: 3,
        Submission.Status.SUBMITTED: 4,
        Submission.Status.UNDER_REVIEW: 5,
        Submission.Status.RESUBMITTED: 6,
        Submission.Status.APPROVED: 7,
        Submission.Status.REJECTED: 8,
    }
    if sort_by == "status":
        filtered_rows.sort(key=lambda r: (status_rank.get(r["primary_status"], 99), r["full_name"].lower()))
    else:
        sort_by = "name"
        filtered_rows.sort(key=lambda r: r["full_name"].lower())

    if want_csv:
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="setubandha_student_submission_status.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(
            [
                "Student Name",
                "Email",
                "Enrollment ID",
                "Account Status",
                "Submission Status",
                "Submitted Paper(s)",
                "Paper Status(es)",
            ]
        )
        for row in filtered_rows:
            paper_titles = "; ".join(
                f"{p['submission'].title}"
                + (f" (v{p['latest_version'].version_number})" if p["latest_version"] else "")
                + (" [Co-Author]" if p["is_coauthor"] else "")
                for p in row["papers"]
            )
            paper_statuses = "; ".join(p["submission"].get_status_display() for p in row["papers"])
            writer.writerow(
                [
                    row["full_name"],
                    row["email"],
                    row["enrollment_id"],
                    row["account_label"],
                    row["primary_status_label"],
                    paper_titles,
                    paper_statuses,
                ]
            )
        return response

    export_params = request.GET.copy()
    export_params.pop("export", None)

    pending_otp_count = 0
    gmail_students_count = 0
    gmail_owned_submissions_count = 0
    combined_cleanup_count = 0
    combined_owned_submissions_count = 0
    if request.user.is_coordinator:
        deletable_qs = _deletable_students_qs()
        pending_otp_qs = deletable_qs.filter(is_active=False)
        gmail_qs = deletable_qs.filter(email__iendswith="@gmail.com")
        combined_qs = deletable_qs.filter(Q(is_active=False) | Q(email__iendswith="@gmail.com"))
        pending_otp_count = pending_otp_qs.count()
        gmail_students_count = gmail_qs.count()
        gmail_owned_submissions_count = Submission.objects.filter(student__in=gmail_qs).count()
        combined_cleanup_count = combined_qs.count()
        combined_owned_submissions_count = Submission.objects.filter(student__in=combined_qs).count()

    return render(
        request,
        "reviews/student_tracker.html",
        {
            "rows": filtered_rows,
            "counts": counts,
            "active_queue_count": active_queue_count,
            "approved_papers_count": approved_papers_count,
            "status_choices": Submission.Status.choices,
            "type_choices": Submission.SubmissionType.choices,
            "status_filter": status_filter,
            "account_filter": account_filter,
            "type_filter": type_filter,
            "sort_by": sort_by,
            "query": query,
            "export_query": export_params.urlencode(),
            "pending_otp_count": pending_otp_count,
            "gmail_students_count": gmail_students_count,
            "gmail_owned_submissions_count": gmail_owned_submissions_count,
            "combined_cleanup_count": combined_cleanup_count,
            "combined_owned_submissions_count": combined_owned_submissions_count,
        },
    )


@login_required
@require_http_methods(["POST"])
def delete_student_account_admin_view(request, user_id):
    if not request.user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")
    target = get_object_or_404(_deletable_students_qs(), pk=user_id)
    target_name = target.full_name
    target_email = target.email
    _, deleted_subs = _purge_student_accounts(_deletable_students_qs().filter(pk=target.pk))
    sub_note = f" and {deleted_subs} owned submission(s)" if deleted_subs else ""
    messages.success(request, f"Deleted student account {target_name} ({target_email}){sub_note}.")
    return redirect("reviews:student_tracker")


@login_required
@require_http_methods(["POST"])
def bulk_delete_students_admin_view(request):
    if not request.user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")
    action = (request.POST.get("action") or "").strip()
    deletable_qs = _deletable_students_qs()
    if action == "pending_otp":
        qs = deletable_qs.filter(is_active=False)
        label = "Pending OTP"
    elif action == "gmail":
        qs = deletable_qs.filter(email__iendswith="@gmail.com")
        label = "@gmail.com"
    elif action == "pending_otp_and_gmail":
        qs = deletable_qs.filter(Q(is_active=False) | Q(email__iendswith="@gmail.com"))
        label = "Pending OTP and @gmail.com"
    else:
        messages.error(request, "Invalid cleanup action.")
        return redirect("reviews:student_tracker")

    deleted_users, deleted_subs = _purge_student_accounts(qs)
    if deleted_users == 0:
        messages.info(request, f"No {label} student accounts matched for deletion.")
    else:
        sub_note = f" and {deleted_subs} owned submission(s)" if deleted_subs else ""
        messages.success(
            request,
            f"Deleted {deleted_users} {label} student account(s){sub_note}.",
        )
    return redirect("reviews:student_tracker")


@login_required
def export_progress_csv_view(request):
    if not request.user.is_coordinator:
        raise PermissionDenied("Only coordinators can export the progress report.")

    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="setubandha_journal_progress.csv"'
    response.write("\ufeff")  # UTF-8 BOM for Excel Devanagari/IAST compatibility

    writer = csv.writer(response)
    writer.writerow(
        [
            "Submission ID",
            "Type",
            "Title",
            "IKS Domain",
            "Scholar Name",
            "Co-Authors",
            "Enrollment ID",
            "Scholar Email",
            "Batch",
            "Status",
            "Latest Version",
            "Assigned Reviewers",
            "Reviews Count",
            "Last Updated",
        ]
    )

    submissions = (
        Submission.objects.select_related("student")
        .prefetch_related("co_authors", "assigned_teachers", "versions", "reviews")
        .order_by("-updated_at")
    )
    for sub in submissions:
        latest = sub.latest_version
        reviewers = ", ".join(t.full_name for t in sub.assigned_teachers.all())
        co_names = ", ".join(c.full_name for c in sub.co_authors.all())
        writer.writerow(
            [
                sub.id,
                sub.get_submission_type_display(),
                sub.title,
                sub.iks_domain,
                sub.student.full_name,
                co_names,
                sub.student.enrollment_id or "",
                sub.student.email,
                sub.student.batch,
                sub.get_status_display(),
                f"v{latest.version_number}" if latest else "-",
                reviewers or "Unassigned",
                sub.reviews.count(),
                sub.updated_at.strftime("%Y-%m-%d %H:%M"),
            ]
        )
    return response
