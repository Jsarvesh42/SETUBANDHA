from urllib.parse import urlparse

from django import forms
from django.core.exceptions import ValidationError

from accounts.backends import find_user_by_identifier
from accounts.models import User

from .models import ReviewFeedback, Submission, SubmissionComment, validate_pdf_file


def resolve_coauthors(raw_text, primary_student=None):
    """
    Resolve comma/newline-separated Emails or Enrollment IDs into active registered
    Student accounts. Raises ValidationError if any identifier is unregistered,
    inactive, not a student account, or matches the primary student.
    """
    tokens = [t.strip() for t in (raw_text or "").replace("\n", ",").split(",") if t.strip()]
    if not tokens:
        return []

    found = []
    seen_ids = set()
    missing = []
    non_students = []
    self_added = False

    for token in tokens:
        user = find_user_by_identifier(token)
        if not user or not user.is_active:
            missing.append(token)
            continue
        if primary_student and user.id == primary_student.id:
            self_added = True
            continue
        if not user.is_student:
            non_students.append(token)
            continue
        if user.id not in seen_ids:
            found.append(user)
            seen_ids.add(user.id)

    errors = []
    if missing:
        errors.append(
            "No registered active account found for: "
            + ", ".join(missing)
            + ". Co-authors must register an account first."
        )
    if non_students:
        errors.append(
            "Only registered student accounts can be added as co-authors: " + ", ".join(non_students) + "."
        )
    if self_added and not found and not missing and not non_students:
        errors.append("You are already the primary author of this submission.")
    if errors:
        raise ValidationError(" ".join(errors))
    return found


def validate_google_docs_url(value):
    """Ensure optional link points to Google Docs or Google Drive."""
    if not value:
        return
    host = urlparse(value).netloc.lower()
    if host not in {"docs.google.com", "drive.google.com"}:
        raise ValidationError("Please enter a valid Google Docs or Google Drive link (docs.google.com).")


class SubmissionCreateForm(forms.ModelForm):
    submission_type = forms.ChoiceField(
        label="Submission Type",
        choices=Submission.SubmissionType.choices,
        initial=Submission.SubmissionType.RESEARCH_PAPER,
        required=False,
        widget=forms.RadioSelect(attrs={"class": "btn-check"}),
    )
    pdf_file = forms.FileField(
        label="Manuscript File (.pdf, .doc, .docx)",
        validators=[validate_pdf_file],
        help_text="Upload a PDF (.pdf) or Word document (.docx, .doc).",
        widget=forms.FileInput(attrs={"class": "form-control", "accept": ".pdf,.doc,.docx"}),
    )
    google_docs_url = forms.URLField(
        label="Google Docs Link (Optional)",
        required=False,
        validators=[validate_google_docs_url],
        help_text="Optional: paste a Google Docs link for collaborative comments alongside the uploaded file.",
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://docs.google.com/document/d/..."}
        ),
    )
    co_author_ids = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )
    co_author_identifiers = forms.CharField(
        required=False,
        widget=forms.HiddenInput(),
    )

    class Meta:
        model = Submission
        fields = ["submission_type", "title", "iks_domain", "abstract"]
        widgets = {
            "title": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Full title (English / Devanagari / IAST)"}
            ),
            "iks_domain": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g., Vyakarana, Ayurveda, Jyotisha, Vedanta"}
            ),
            "abstract": forms.Textarea(
                attrs={"class": "form-control", "rows": 4, "placeholder": "Brief abstract or overview..."}
            ),
        }

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_submission_type(self):
        return self.cleaned_data.get("submission_type") or Submission.SubmissionType.RESEARCH_PAPER

    def clean_co_author_ids(self):
        raw = (self.cleaned_data.get("co_author_ids") or "").strip()
        if not raw:
            return []
        ids = []
        for tok in raw.split(","):
            tok = tok.strip()
            if tok.isdigit():
                ids.append(int(tok))
        if not ids:
            return []
        qs = User.objects.filter(id__in=ids, role=User.Role.STUDENT, is_active=True)
        if self.user:
            qs = qs.exclude(id=self.user.id)
        return list(qs.order_by("full_name"))

    def clean_co_author_identifiers(self):
        raw = self.cleaned_data.get("co_author_identifiers", "")
        return resolve_coauthors(raw, primary_student=self.user)

    def get_resolved_coauthors(self):
        combined = []
        seen = set()
        for u in (self.cleaned_data.get("co_author_ids") or []) + (
            self.cleaned_data.get("co_author_identifiers") or []
        ):
            if u.id not in seen:
                combined.append(u)
                seen.add(u.id)
        return combined


class AddCoAuthorForm(forms.Form):
    identifier = forms.CharField(
        label="Co-Author's Registered Email or Enrollment ID",
        widget=forms.TextInput(
            attrs={
                "class": "form-control form-control-sm",
                "placeholder": "e.g. coauthor@sanskrit.ac.in or CSU2025002",
            }
        ),
    )

    def __init__(self, *args, submission=None, **kwargs):
        self.submission = submission
        super().__init__(*args, **kwargs)

    def clean_identifier(self):
        raw = self.cleaned_data.get("identifier", "")
        primary = self.submission.student if self.submission else None
        users = resolve_coauthors(raw, primary_student=primary)
        if not users:
            raise ValidationError("Please enter a registered student's email or Enrollment ID.")
        return users


class RevisionUploadForm(forms.Form):
    pdf_file = forms.FileField(
        label="Revised Manuscript (.pdf, .doc, .docx)",
        validators=[validate_pdf_file],
        help_text="Upload a revised PDF (.pdf) or Word document (.docx, .doc).",
        widget=forms.FileInput(attrs={"class": "form-control", "accept": ".pdf,.doc,.docx"}),
    )
    google_docs_url = forms.URLField(
        label="Google Docs Link (Optional)",
        required=False,
        validators=[validate_google_docs_url],
        help_text="Optional: paste an updated Google Docs link if applicable.",
        widget=forms.URLInput(
            attrs={"class": "form-control", "placeholder": "https://docs.google.com/document/d/..."}
        ),
    )
    response_to_reviewers = forms.CharField(
        label="Response to Reviewers",
        required=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 4,
                "placeholder": "Summarize the changes made in response to reviewer comments...",
            }
        ),
    )


class ReviewFeedbackForm(forms.ModelForm):
    recommendation = forms.ChoiceField(
        label="Decision",
        choices=ReviewFeedback.Recommendation.choices,
        required=True,
        widget=forms.RadioSelect(attrs={"class": "btn-check"}),
    )

    class Meta:
        model = ReviewFeedback
        fields = ["recommendation"]


class TeacherMultipleChoiceField(forms.ModelMultipleChoiceField):
    def label_from_instance(self, obj):
        if obj.department_or_domain:
            return f"{obj.full_name} — {obj.department_or_domain} ({obj.email})"
        return f"{obj.full_name} ({obj.email})"


class AssignReviewersForm(forms.ModelForm):
    assigned_teachers = TeacherMultipleChoiceField(
        queryset=User.objects.filter(role=User.Role.TEACHER, is_active=True).order_by("full_name"),
        required=False,
        widget=forms.CheckboxSelectMultiple(),
        label="Assign Teachers / Reviewers",
    )

    class Meta:
        model = Submission
        fields = ["assigned_teachers", "review_visibility", "status"]
        widgets = {
            "review_visibility": forms.Select(attrs={"class": "form-select"}),
            "status": forms.Select(attrs={"class": "form-select"}),
        }


class SubmissionCommentForm(forms.ModelForm):
    class Meta:
        model = SubmissionComment
        fields = ["page_ref", "body", "is_internal"]
        widgets = {
            "page_ref": forms.TextInput(
                attrs={"class": "form-control form-control-sm", "placeholder": "Page / Section (optional, e.g. p. 4)"}
            ),
            "body": forms.Textarea(
                attrs={
                    "class": "form-control form-control-sm",
                    "rows": 3,
                    "placeholder": "Write a comment or note on this paper...",
                }
            ),
            "is_internal": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
