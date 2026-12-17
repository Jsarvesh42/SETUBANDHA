import os
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


def validate_pdf_file(value):
    """Ensure uploaded manuscript is a valid PDF (extension, magic bytes, <= 25 MB)."""
    ext = os.path.splitext(value.name)[1].lower()
    if ext != ".pdf":
        raise ValidationError("Only PDF (.pdf) files are accepted.")
    max_bytes = 25 * 1024 * 1024
    if value.size > max_bytes:
        raise ValidationError("PDF file size must not exceed 25 MB.")
    if hasattr(value, "read"):
        pos = value.tell() if hasattr(value, "tell") else 0
        header = value.read(5)
        if hasattr(value, "seek"):
            value.seek(pos)
        if header != b"%PDF-":
            raise ValidationError("Invalid PDF file content. Please upload a genuine PDF document.")


def submission_upload_path(instance, filename):
    """Store PDFs cleanly under media/submissions/<enrollment_or_id>/<submission_id>/v<n>.pdf."""
    student = instance.submission.student
    folder = student.enrollment_id or f"user_{student.id}"
    return f"submissions/{folder}/sub_{instance.submission.id}/v{instance.version_number}.pdf"


class Submission(models.Model):
    """A scholar's journal manuscript tracked across versions and reviews."""

    class Status(models.TextChoices):
        SUBMITTED = "submitted", "Submitted"
        UNDER_REVIEW = "under_review", "Under Review"
        REVISIONS_REQUESTED = "revisions_requested", "Revisions Requested"
        RESUBMITTED = "resubmitted", "Resubmitted"
        APPROVED = "approved", "Approved / Accepted"
        REJECTED = "rejected", "Rejected"

    class Visibility(models.TextChoices):
        SINGLE_BLIND = "single_blind", "Single-Blind (Reviewer identity hidden from Scholar)"
        OPEN = "open", "Open Mentor-Mentee (Names visible)"

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    title = models.CharField(max_length=300)
    abstract = models.TextField(blank=True)
    iks_domain = models.CharField(
        max_length=120,
        blank=True,
        help_text="e.g., Vedanta, Vyakarana, Ayurveda, Jyotisha, Nyaya, Natyashastra",
    )
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.SUBMITTED)
    review_visibility = models.CharField(
        max_length=20,
        choices=Visibility.choices,
        default=Visibility.SINGLE_BLIND,
    )
    assigned_teachers = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="assigned_submissions",
        blank=True,
        limit_choices_to={"role": "teacher"},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"[{self.get_status_display()}] {self.title}"

    @property
    def latest_version(self):
        return self.versions.order_by("-version_number").first()

    def reviewer_label_for(self, reviewer, viewer):
        """Return reviewer display name respecting single-blind vs open visibility."""
        if self.review_visibility == self.Visibility.OPEN or viewer.is_coordinator or viewer == reviewer:
            return reviewer.full_name
        assigned_ids = list(self.assigned_teachers.order_by("id").values_list("id", flat=True))
        if reviewer.id in assigned_ids:
            return f"Reviewer {assigned_ids.index(reviewer.id) + 1}"
        return "Reviewer"


class SubmissionVersion(models.Model):
    """Immutable versioned PDF upload for a Submission."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="versions")
    version_number = models.PositiveIntegerField()
    pdf_file = models.FileField(upload_to=submission_upload_path, validators=[validate_pdf_file])
    google_docs_url = models.URLField(
        blank=True,
        help_text="Optional Google Docs link (e.g., https://docs.google.com/document/d/...)",
    )
    response_to_reviewers = models.TextField(
        blank=True,
        help_text="Point-by-point summary of changes made in this revision.",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="uploaded_versions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version_number"]
        unique_together = ("submission", "version_number")

    def __str__(self):
        return f"{self.submission.title} (v{self.version_number})"


class ReviewFeedback(models.Model):
    """Structured review submitted by a teacher for a specific version."""

    class Recommendation(models.TextChoices):
        APPROVE = "approve", "Approve / Accept"
        MINOR_REVISIONS = "minor_revisions", "Minor Revisions"
        MAJOR_REVISIONS = "major_revisions", "Major Revisions"
        REJECT = "reject", "Reject"

    SCORE_CHOICES = [(i, str(i)) for i in range(1, 6)]

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="reviews")
    version = models.ForeignKey(SubmissionVersion, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="submitted_reviews",
    )
    recommendation = models.CharField(max_length=25, choices=Recommendation.choices)
    methodology_score = models.PositiveSmallIntegerField(choices=SCORE_CHOICES, default=3)
    iks_sources_score = models.PositiveSmallIntegerField(
        choices=SCORE_CHOICES,
        default=3,
        verbose_name="Primary / IKS Sources Score",
    )
    clarity_score = models.PositiveSmallIntegerField(choices=SCORE_CHOICES, default=3)
    comments_for_student = models.TextField()
    confidential_notes_for_coordinator = models.TextField(
        blank=True,
        help_text="Visible only to Coordinators, never shown to the Scholar.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Review by {self.reviewer.full_name} on v{self.version.version_number}"


class ActivityLog(models.Model):
    """Immutable audit trail for every submission action."""

    submission = models.ForeignKey(
        Submission,
        on_delete=models.CASCADE,
        related_name="activity_logs",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=100)
    details = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} | {self.action}"


class SubmissionComment(models.Model):
    """Inline portal comment (e.g., page/section note) attached to a submission version."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="comments")
    version = models.ForeignKey(
        SubmissionVersion,
        on_delete=models.CASCADE,
        related_name="comments",
        null=True,
        blank=True,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="submission_comments",
    )
    page_ref = models.CharField(
        max_length=40,
        blank=True,
        help_text="Optional page or section (e.g., Page 4, Verse 12).",
    )
    body = models.TextField()
    is_internal = models.BooleanField(
        default=False,
        help_text="Internal faculty note (hidden from Scholar).",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Comment by {self.author.full_name} on {self.submission.title}"
