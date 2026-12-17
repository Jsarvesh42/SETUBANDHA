import csv

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from .forms import (
    AssignReviewersForm,
    ReviewFeedbackForm,
    RevisionUploadForm,
    SubmissionCommentForm,
    SubmissionCreateForm,
)
from .models import ActivityLog, ReviewFeedback, Submission, SubmissionComment, SubmissionVersion
from .notifications import (
    notify_review_submitted,
    notify_revision_uploaded,
    notify_teacher_assigned,
)


def _can_view_submission(user, submission):
    if user.is_coordinator:
        return True
    if submission.student_id == user.id:
        return True
    if user.is_teacher and submission.assigned_teachers.filter(id=user.id).exists():
        return True
    return False


@login_required
def dashboard_view(request):
    user = request.user
    status_filter = request.GET.get("status", "").strip()
    needs_action = request.GET.get("needs_action", "").strip() == "1"
    query = request.GET.get("q", "").strip()

    if user.is_coordinator:
        base_qs = Submission.objects.select_related("student").prefetch_related("assigned_teachers", "versions")
        action_statuses = [Submission.Status.SUBMITTED, Submission.Status.RESUBMITTED]
    elif user.is_teacher:
        base_qs = user.assigned_submissions.select_related("student").prefetch_related("assigned_teachers", "versions")
        action_statuses = [Submission.Status.UNDER_REVIEW, Submission.Status.RESUBMITTED]
    else:
        base_qs = user.submissions.select_related("student").prefetch_related("assigned_teachers", "versions")
        action_statuses = [Submission.Status.REVISIONS_REQUESTED]

    counts = {
        "total": base_qs.count(),
        "needs_action": base_qs.filter(status__in=action_statuses).count(),
        "under_review": base_qs.filter(status=Submission.Status.UNDER_REVIEW).count(),
        "revisions": base_qs.filter(status=Submission.Status.REVISIONS_REQUESTED).count(),
        "approved": base_qs.filter(status=Submission.Status.APPROVED).count(),
    }

    submissions = base_qs
    if needs_action:
        submissions = submissions.filter(status__in=action_statuses)
    elif status_filter:
        submissions = submissions.filter(status=status_filter)

    if query:
        submissions = submissions.filter(
            Q(title__icontains=query)
            | Q(iks_domain__icontains=query)
            | Q(student__full_name__icontains=query)
            | Q(student__enrollment_id__icontains=query)
        )

    return render(
        request,
        "reviews/dashboard.html",
        {
            "submissions": submissions,
            "counts": counts,
            "status_choices": Submission.Status.choices,
            "status_filter": status_filter,
            "needs_action": needs_action,
            "query": query,
        },
    )


@login_required
def submission_create_view(request):
    if not (request.user.is_student or request.user.is_coordinator):
        raise PermissionDenied("Only scholars can submit papers.")

    form = SubmissionCreateForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        submission = form.save(commit=False)
        submission.student = request.user
        submission.status = Submission.Status.SUBMITTED
        submission.save()

        SubmissionVersion.objects.create(
            submission=submission,
            version_number=1,
            pdf_file=form.cleaned_data["pdf_file"],
            google_docs_url=form.cleaned_data.get("google_docs_url", ""),
            uploaded_by=request.user,
        )
        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action="Submitted Paper (v1)",
            details=f"Title: {submission.title}",
        )
        messages.success(request, "Paper submitted (v1) successfully!")
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(request, "reviews/submission_create.html", {"form": form})


@login_required
def submission_detail_view(request, pk):
    submission = get_object_or_404(
        Submission.objects.select_related("student").prefetch_related(
            "versions",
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

    comments_display = []
    for c in submission.comments.all():
        if c.is_internal and not (request.user.is_teacher or request.user.is_coordinator):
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
        comments_display.append({"comment": c, "author_label": author_label})

    logs_display = []
    for log in submission.activity_logs.all():
        if log.action == "Added Portal Comment (Internal)" and not (
            request.user.is_teacher or request.user.is_coordinator
        ):
            continue
        actor_label = ""
        if log.actor:
            if (
                submission.review_visibility == Submission.Visibility.SINGLE_BLIND
                and not request.user.is_coordinator
                and log.actor.is_teacher
                and log.actor != request.user
            ):
                actor_label = submission.reviewer_label_for(log.actor, request.user)
            else:
                actor_label = log.actor.full_name
        logs_display.append({"log": log, "actor_label": actor_label})

    can_review = (
        request.user.is_coordinator
        or (request.user.is_teacher and submission.assigned_teachers.filter(id=request.user.id).exists())
    )

    return render(
        request,
        "reviews/submission_detail.html",
        {
            "submission": submission,
            "versions": versions,
            "active_version": active_version,
            "reviews_display": reviews_display,
            "comments_display": comments_display,
            "logs_display": logs_display,
            "comment_form": SubmissionCommentForm(),
            "review_form": ReviewFeedbackForm(),
            "can_review": can_review,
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
            if not (request.user.is_teacher or request.user.is_coordinator):
                comment.is_internal = False
            comment.save()

            ActivityLog.objects.create(
                submission=submission,
                actor=request.user,
                action="Added Portal Comment" + (" (Internal)" if comment.is_internal else ""),
                details=(f"[{comment.page_ref}] " if comment.page_ref else "") + comment.body[:180],
            )
            messages.success(request, "Comment posted.")
        else:
            messages.error(request, "Please enter a valid comment.")

    v = request.POST.get("version_number")
    url = redirect("reviews:submission_detail", pk=submission.pk).url
    return redirect(f"{url}?v={v}" if v else url)


@login_required
def upload_revision_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    if submission.student_id != request.user.id and not request.user.is_coordinator:
        raise PermissionDenied("Only the submitting scholar can upload a revision.")

    form = RevisionUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        latest = submission.latest_version
        next_num = (latest.version_number + 1) if latest else 1
        version = SubmissionVersion.objects.create(
            submission=submission,
            version_number=next_num,
            pdf_file=form.cleaned_data["pdf_file"],
            google_docs_url=form.cleaned_data.get("google_docs_url", ""),
            response_to_reviewers=form.cleaned_data["response_to_reviewers"],
            uploaded_by=request.user,
        )
        submission.status = Submission.Status.RESUBMITTED
        submission.save(update_fields=["status", "updated_at"])

        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action=f"Uploaded Revision (v{next_num})",
            details=version.response_to_reviewers[:300],
        )
        notify_revision_uploaded(submission, version)
        messages.success(request, f"Revision v{next_num} uploaded and reviewers notified.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(request, "reviews/upload_revision.html", {"submission": submission, "form": form})


@login_required
def submit_review_view(request, pk):
    submission = get_object_or_404(Submission, pk=pk)
    is_assigned_teacher = (
        request.user.is_teacher and submission.assigned_teachers.filter(id=request.user.id).exists()
    )
    if not (is_assigned_teacher or request.user.is_coordinator):
        raise PermissionDenied("Only assigned reviewers or coordinators can submit reviews.")

    latest = submission.latest_version
    if not latest:
        messages.error(request, "Cannot review a submission with no uploaded PDF.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    form = ReviewFeedbackForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        feedback = form.save(commit=False)
        feedback.submission = submission
        feedback.version = latest
        feedback.reviewer = request.user
        feedback.save()

        rec_to_status = {
            ReviewFeedback.Recommendation.APPROVE: Submission.Status.APPROVED,
            ReviewFeedback.Recommendation.MINOR_REVISIONS: Submission.Status.REVISIONS_REQUESTED,
            ReviewFeedback.Recommendation.MAJOR_REVISIONS: Submission.Status.REVISIONS_REQUESTED,
            ReviewFeedback.Recommendation.REJECT: Submission.Status.REJECTED,
        }
        submission.status = rec_to_status.get(feedback.recommendation, Submission.Status.UNDER_REVIEW)
        submission.save(update_fields=["status", "updated_at"])

        ActivityLog.objects.create(
            submission=submission,
            actor=request.user,
            action=f"Submitted Review on v{latest.version_number}",
            details=f"Recommendation: {feedback.get_recommendation_display()}",
        )
        notify_review_submitted(submission, feedback)
        messages.success(request, "Review submitted and scholar notified.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(
        request,
        "reviews/submit_review.html",
        {"submission": submission, "latest_version": latest, "form": form},
    )


@login_required
def assign_reviewers_view(request, pk):
    if not request.user.is_coordinator:
        raise PermissionDenied("Coordinator access required.")

    submission = get_object_or_404(Submission, pk=pk)
    previous_teacher_ids = set(submission.assigned_teachers.values_list("id", flat=True))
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
            notify_teacher_assigned(submission, newly_assigned)

        messages.success(request, "Reviewer assignment updated.")
        return redirect("reviews:submission_detail", pk=submission.pk)

    return render(request, "reviews/assign_reviewers.html", {"submission": submission, "form": form})


@login_required
def download_version_pdf_view(request, pk, version_id):
    submission = get_object_or_404(Submission, pk=pk)
    if not _can_view_submission(request.user, submission):
        raise PermissionDenied("You do not have access to this file.")
    version = get_object_or_404(SubmissionVersion, pk=version_id, submission=submission)
    response = FileResponse(version.pdf_file.open("rb"), content_type="application/pdf")
    filename = f"sub_{submission.id}_v{version.version_number}.pdf"
    disposition = "attachment" if request.GET.get("download") == "1" else "inline"
    response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    return response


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
            "Title",
            "IKS Domain",
            "Scholar Name",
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
        .prefetch_related("assigned_teachers", "versions", "reviews")
        .order_by("-updated_at")
    )
    for sub in submissions:
        latest = sub.latest_version
        reviewers = ", ".join(t.full_name for t in sub.assigned_teachers.all())
        writer.writerow(
            [
                sub.id,
                sub.title,
                sub.iks_domain,
                sub.student.full_name,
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
