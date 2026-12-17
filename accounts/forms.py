from django import forms
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm

from .models import User


class PasswordLoginForm(forms.Form):
    identifier = forms.CharField(
        label="Enrollment ID or Registered Email",
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g. CSU2025001 or scholar@sanskrit.ac.in"}
        ),
    )
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Enter your password"}),
    )


class OTPRequestForm(forms.Form):
    identifier = forms.CharField(
        label="Enrollment ID or Registered Email",
        widget=forms.TextInput(
            attrs={"class": "form-control", "placeholder": "e.g. CSU2025001 or scholar@sanskrit.ac.in"}
        ),
    )


class OTPVerifyForm(forms.Form):
    otp_code = forms.CharField(
        label="6-Digit Email OTP",
        max_length=6,
        min_length=6,
        widget=forms.TextInput(
            attrs={
                "class": "form-control text-center fs-4 tracking-widest",
                "placeholder": "000000",
                "autocomplete": "one-time-code",
            }
        ),
    )


class SetInitialPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class StyledPasswordChangeForm(PasswordChangeForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"


class StudentCSVImportForm(forms.Form):
    csv_file = forms.FileField(
        label="Google Sheet CSV Export (.csv)",
        help_text="Export your Google Sheet as CSV (File → Download → Comma Separated Values). Expected columns: enrollment_id, full_name, email, batch.",
        widget=forms.FileInput(attrs={"class": "form-control", "accept": ".csv"}),
    )


class TeacherCreateForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["full_name", "email", "department_or_domain"]
        widgets = {
            "full_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Prof. / Dr. Full Name"}),
            "email": forms.EmailInput(attrs={"class": "form-control", "placeholder": "faculty@sanskrit.ac.in"}),
            "department_or_domain": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g., Nyaya, Ayurveda, Vedic Studies"}
            ),
        }

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = user.email.strip().lower()
        user.role = User.Role.TEACHER
        user.must_set_password = True
        user.set_unusable_password()
        if commit:
            user.save()
        return user
