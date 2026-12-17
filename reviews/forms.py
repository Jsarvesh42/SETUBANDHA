from urllib.parse import urlparse

from django import forms
from django.core.exceptions import ValidationError

from accounts.models import User

from .models import ReviewFeedback, Submission, SubmissionComment, validate_pdf_file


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
        help_text="Upload a PDF (.pdf) or Word document (.docx, .doc) up to 25 MB.",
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

    def clean_submission_type(self):
        return self.cleaned_data.get("submission_type") or Submission.SubmissionType.RESEARCH_PAPER


class RevisionUploadForm(forms.Form):
    pdf_file = forms.FileField(
        label="Revised Manuscript (.pdf, .doc, .docx)",
        validators=[validate_pdf_file],
        help_text="Upload a revised PDF (.pdf) or Word document (.docx, .doc) up to 25 MB.",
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
