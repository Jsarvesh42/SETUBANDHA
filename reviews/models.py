import os
import zipfile

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

ALLOWED_MANUSCRIPT_EXTENSIONS = {".pdf", ".doc", ".docx"}
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def validate_pdf_file(value):
    """Ensure uploaded manuscript is a valid PDF, DOC, or DOCX (extension and magic bytes)."""
    ext = os.path.splitext(value.name)[1].lower()
    if ext not in ALLOWED_MANUSCRIPT_EXTENSIONS:
        raise ValidationError("Only PDF (.pdf), Word (.docx), and legacy Word (.doc) files are accepted.")
    if hasattr(value, "read"):
        pos = value.tell() if hasattr(value, "tell") else 0
        header = value.read(8)
        if hasattr(value, "seek"):
            value.seek(pos)

        if ext == ".pdf":
            if not header.startswith(b"%PDF-"):
                raise ValidationError("Invalid PDF file content. Please upload a genuine PDF document.")
        elif ext == ".docx":
            if not header.startswith(b"PK\x03\x04"):
                raise ValidationError("Invalid DOCX file content. Please upload a genuine Word (.docx) document.")
            try:
                with zipfile.ZipFile(value) as zf:
                    names = set(zf.namelist())
                    if "word/document.xml" not in names:
                        raise ValidationError("Invalid DOCX archive. Missing Word document body.")
            except zipfile.BadZipFile:
                raise ValidationError("Invalid DOCX file content. Please upload a genuine Word (.docx) document.")
            finally:
                if hasattr(value, "seek"):
                    value.seek(pos)
        elif ext == ".doc":
            if not (header.startswith(OLE2_MAGIC) or header.startswith(b"{\\rtf")):
                raise ValidationError("Invalid DOC file content. Please upload a genuine Word (.doc) document.")


validate_manuscript_file = validate_pdf_file


def submission_upload_path(instance, filename):
    """Store manuscripts cleanly under media/submissions/<enrollment_or_id>/<submission_id>/v<n><ext>."""
    student = instance.submission.student
    folder = student.enrollment_id or f"user_{student.id}"
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_MANUSCRIPT_EXTENSIONS:
        ext = ".pdf"
    return f"submissions/{folder}/sub_{instance.submission.id}/v{instance.version_number}{ext}"


def submission_preview_upload_path(instance, filename):
    """Store auto-converted PDF preview for Word uploads."""
    student = instance.submission.student
    folder = student.enrollment_id or f"user_{student.id}"
    return f"submissions/{folder}/sub_{instance.submission.id}/v{instance.version_number}_preview.pdf"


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

    class SubmissionType(models.TextChoices):
        RESEARCH_PAPER = "research_paper", "Research Paper"
        GRANTHA = "grantha", "Grantha"

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="submissions",
    )
    co_authors = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name="coauthored_submissions",
        blank=True,
        limit_choices_to={"role": "student"},
    )
    submission_type = models.CharField(
        max_length=25,
        choices=SubmissionType.choices,
        default=SubmissionType.RESEARCH_PAPER,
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

    def is_author(self, user):
        if not user or not user.is_authenticated:
            return False
        if user.id == self.student_id:
            return True
        return self.co_authors.filter(id=user.id).exists()

    @property
    def all_authors(self):
        authors = [self.student]
        seen = {self.student_id}
        for co in self.co_authors.all():
            if co.id not in seen:
                authors.append(co)
                seen.add(co.id)
        return authors

    @property
    def authors_display(self):
        return ", ".join(a.full_name for a in self.all_authors if a)

    def reviewer_label_for(self, reviewer, viewer):
        """Return reviewer display name respecting single-blind vs open visibility."""
        if self.review_visibility == self.Visibility.OPEN or viewer.is_coordinator or viewer == reviewer:
            return reviewer.full_name
        assigned_ids = list(self.assigned_teachers.order_by("id").values_list("id", flat=True))
        if reviewer.id in assigned_ids:
            return f"Reviewer {assigned_ids.index(reviewer.id) + 1}"
        return "Reviewer"


class SubmissionVersion(models.Model):
    """Immutable versioned document upload (.pdf, .doc, .docx) for a Submission."""

    submission = models.ForeignKey(Submission, on_delete=models.CASCADE, related_name="versions")
    version_number = models.PositiveIntegerField()
    pdf_file = models.FileField(
        upload_to=submission_upload_path,
        validators=[validate_pdf_file],
        blank=True,
        null=True,
    )
    original_filename = models.CharField(
        max_length=255,
        blank=True,
        help_text="Preserved filename/extension after the file is archived to Google Drive.",
    )
    preview_pdf = models.FileField(
        upload_to=submission_preview_upload_path,
        blank=True,
        null=True,
        help_text="Auto-generated PDF preview when the uploaded manuscript is .doc or .docx.",
    )
    drive_file_id = models.CharField(max_length=128, blank=True)
    drive_file_url = models.URLField(blank=True)
    drive_preview_file_id = models.CharField(max_length=128, blank=True)
    archived_to_drive_at = models.DateTimeField(null=True, blank=True)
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

    @property
    def file_ext(self):
        name = (self.pdf_file.name if self.pdf_file else "") or self.original_filename or ""
        return os.path.splitext(name)[1].lower() or ".pdf"

    @property
    def file_format_label(self):
        return self.file_ext.lstrip(".").upper()

    @property
    def is_pdf(self):
        return self.file_ext == ".pdf"

    @property
    def is_docx(self):
        return self.file_ext == ".docx"

    @property
    def is_doc(self):
        return self.file_ext == ".doc"

    @property
    def has_pdf_preview(self):
        return (
            self.is_pdf
            or bool(self.preview_pdf and self.preview_pdf.name)
            or bool(self.drive_preview_file_id)
        )

    @property
    def is_archived_to_drive(self):
        return bool(self.drive_file_id)


class ReviewFeedback(models.Model):
    """Decision submitted by a reviewer or coordinator for a specific version."""

    class Recommendation(models.TextChoices):
        APPROVE = "approve", "Approved"
        NEEDS_REVIEW = "needs_review", "Needs Revision"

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
    comments_for_student = models.TextField(blank=True, default="")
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


class PdfAnnotation(models.Model):
    """Anchored PDF highlight, underline, strikethrough, or sticky-note pin with comment."""

    class AnnotationType(models.TextChoices):
        HIGHLIGHT = "highlight", "Highlight"
        UNDERLINE = "underline", "Underline"
        STRIKETHROUGH = "strikethrough", "Strikethrough"
        PIN = "pin", "Sticky Note Pin"

    class Color(models.TextChoices):
        YELLOW = "yellow", "Yellow (Note)"
        RED = "red", "Red (Needs Fix)"
        GREEN = "green", "Green (Good / Verified)"
        BLUE = "blue", "Blue (Citation / IKS Source)"
        PURPLE = "purple", "Purple (Question)"

    submission = models.ForeignKey(
        Submission,
        on_delete=models.CASCADE,
        related_name="pdf_annotations",
    )
    version = models.ForeignKey(
        SubmissionVersion,
        on_delete=models.CASCADE,
        related_name="pdf_annotations",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pdf_annotations",
    )
    annotation_type = models.CharField(
        max_length=20,
        choices=AnnotationType.choices,
        default=AnnotationType.HIGHLIGHT,
    )
    color = models.CharField(
        max_length=15,
        choices=Color.choices,
        default=Color.YELLOW,
    )
    page_number = models.PositiveIntegerField(default=1)
    selected_text = models.TextField(blank=True)
    rects_json = models.JSONField(default=list)
    body = models.TextField(blank=True)
    is_internal = models.BooleanField(
        default=False,
        help_text="Internal faculty note (hidden from Scholar).",
    )
    is_resolved = models.BooleanField(default=False)
    external_author_name = models.CharField(
        max_length=150,
        blank=True,
        help_text="Original commenter's name when imported from an external review (e.g., Google Docs).",
    )
    is_imported_from_previous_review = models.BooleanField(default=False)
    external_source_id = models.CharField(max_length=160, blank=True, db_index=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_pdf_annotations",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["page_number", "created_at"]

    def __str__(self):
        return f"p.{self.page_number} {self.get_annotation_type_display()} by {self.author.full_name}"


class AnnotationReply(models.Model):
    """Threaded reply attached to a PdfAnnotation."""

    annotation = models.ForeignKey(
        PdfAnnotation,
        on_delete=models.CASCADE,
        related_name="replies",
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="annotation_replies",
    )
    external_author_name = models.CharField(max_length=150, blank=True)
    external_source_id = models.CharField(max_length=160, blank=True, db_index=True)
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"Reply by {self.author.full_name} on annotation #{self.annotation_id}"


class PortalNotification(models.Model):
    """In-app dashboard popup alert mirroring email notifications."""

    class Level(models.TextChoices):
        INFO = "info", "Info"
        SUCCESS = "success", "Success"
        WARNING = "warning", "Warning"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="portal_notifications",
    )
    submission = models.ForeignKey(
        Submission,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="portal_notifications",
    )
    title = models.CharField(max_length=180)
    message = models.TextField()
    action_url = models.CharField(max_length=300, blank=True)
    level = models.CharField(max_length=15, choices=Level.choices, default=Level.INFO)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"[{self.level}] {self.recipient.email}: {self.title}"
