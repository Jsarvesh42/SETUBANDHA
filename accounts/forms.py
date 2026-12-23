from django import forms
from django.contrib.auth.forms import PasswordChangeForm, SetPasswordForm
from django.contrib.auth.password_validation import validate_password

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


class ForgotPasswordResetForm(forms.Form):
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
    new_password1 = forms.CharField(
        label="New Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Create a new password"}),
    )
    new_password2 = forms.CharField(
        label="Confirm New Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Re-enter new password"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_new_password1(self):
        pw1 = self.cleaned_data.get("new_password1", "")
        if pw1:
            validate_password(pw1, user=self.user)
        return pw1

    def clean(self):
        cleaned = super().clean()
        pw1 = cleaned.get("new_password1")
        pw2 = cleaned.get("new_password2")
        if pw1 and pw2 and pw1 != pw2:
            self.add_error("new_password2", "Passwords do not match.")
        return cleaned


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


class StudentRegistrationForm(forms.Form):
    full_name = forms.CharField(
        label="Full Name",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Your full name"}),
    )
    email = forms.EmailField(
        label="Email Address",
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "scholar@example.com"}),
    )
    enrollment_id = forms.CharField(
        label="Enrollment ID (Optional)",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., CSU2025001"}),
    )
    batch = forms.CharField(
        label="Batch (Optional)",
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., 2025-2027"}),
    )
    password1 = forms.CharField(
        label="Password",
        help_text="At least 8 characters; avoid common or all-numeric passwords.",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Create a password"}),
    )
    password2 = forms.CharField(
        label="Confirm Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Re-enter your password"}),
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exists():
            raise forms.ValidationError("An account with this email already exists. Please sign in using Password or Email OTP.")
        return email

    def clean_enrollment_id(self):
        eid = (self.cleaned_data.get("enrollment_id") or "").strip()
        if not eid:
            return None
        existing = User.objects.filter(enrollment_id__iexact=eid).first()
        email = (self.data.get("email") or "").strip().lower()
        if existing and (existing.is_active or existing.email.lower() != email):
            raise forms.ValidationError("This Enrollment ID is already registered.")
        return eid

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords do not match.")
        elif p1:
            try:
                validate_password(p1)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class TeacherRegistrationForm(forms.Form):
    full_name = forms.CharField(
        label="Full Name",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Prof. / Dr. Full Name"}),
    )
    email = forms.EmailField(
        label="Email Address",
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "faculty@example.com"}),
    )
    department_or_domain = forms.CharField(
        label="IKS Domain / Specialization (Optional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Vedanta, Vyakarana, Ayurveda"}),
    )
    password1 = forms.CharField(
        label="Password",
        help_text="At least 8 characters; avoid common or all-numeric passwords.",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Create a password"}),
    )
    password2 = forms.CharField(
        label="Confirm Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Re-enter your password"}),
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exists():
            raise forms.ValidationError("An account with this email already exists. Please sign in using Password or Email OTP.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords do not match.")
        elif p1:
            try:
                validate_password(p1)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class TARegistrationForm(forms.Form):
    full_name = forms.CharField(
        label="Full Name",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "Full Name"}),
    )
    email = forms.EmailField(
        label="Email Address",
        widget=forms.EmailInput(attrs={"class": "form-control", "placeholder": "ta@example.com"}),
    )
    department_or_domain = forms.CharField(
        label="IKS Domain / Area (Optional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Vedanta, Vyakarana, Ayurveda"}),
    )
    password1 = forms.CharField(
        label="Password",
        help_text="At least 8 characters; avoid common or all-numeric passwords.",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Create a password"}),
    )
    password2 = forms.CharField(
        label="Confirm Password",
        widget=forms.PasswordInput(attrs={"class": "form-control", "placeholder": "Re-enter your password"}),
    )

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email, is_active=True).exists():
            raise forms.ValidationError("An account with this email already exists. Please sign in using Password or Email OTP.")
        return email

    def clean(self):
        cleaned = super().clean()
        p1 = cleaned.get("password1")
        p2 = cleaned.get("password2")
        if p1 and p2 and p1 != p2:
            self.add_error("password2", "Passwords do not match.")
        elif p1:
            try:
                validate_password(p1)
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class AccountDetailsForm(forms.Form):
    full_name = forms.CharField(
        label="Full Name",
        max_length=255,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    email = forms.EmailField(
        label="Email Address",
        help_text="Changing your email requires verifying a 6-digit OTP sent to the new address.",
        widget=forms.EmailInput(attrs={"class": "form-control"}),
    )
    enrollment_id = forms.CharField(
        label="Enrollment ID",
        max_length=50,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., CSU2025001"}),
    )
    batch = forms.CharField(
        label="Batch",
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., 2025-2027"}),
    )
    department_or_domain = forms.CharField(
        label="IKS Domain / Specialization",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g., Vedanta, Vyakarana, Ayurveda"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        initial = kwargs.setdefault("initial", {})
        initial.setdefault("full_name", user.full_name)
        initial.setdefault("email", user.email)
        initial.setdefault("enrollment_id", user.enrollment_id or "")
        initial.setdefault("batch", user.batch)
        initial.setdefault("department_or_domain", user.department_or_domain)
        super().__init__(*args, **kwargs)
        if not user.is_student:
            self.fields.pop("enrollment_id", None)
            self.fields.pop("batch", None)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("This email address is already associated with another account.")
        return email

    def clean_enrollment_id(self):
        eid = (self.cleaned_data.get("enrollment_id") or "").strip()
        if not eid:
            return None
        if User.objects.filter(enrollment_id__iexact=eid).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError("This Enrollment ID is already registered to another scholar.")
        return eid


class DeleteStudentAccountForm(forms.Form):
    password = forms.CharField(
        label="Current Password",
        required=True,
        widget=forms.PasswordInput(
            attrs={"class": "form-control", "placeholder": "Enter your current password to confirm"}
        ),
    )
    confirm_text = forms.CharField(
        label="Type DELETE to confirm",
        required=True,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "DELETE"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user.has_usable_password():
            self.fields.pop("confirm_text", None)
        else:
            self.fields.pop("password", None)

    def clean_password(self):
        pw = self.cleaned_data.get("password") or ""
        if not self.user.check_password(pw):
            raise forms.ValidationError("Incorrect password. Please try again.")
        return pw

    def clean_confirm_text(self):
        val = (self.cleaned_data.get("confirm_text") or "").strip()
        if val.upper() != "DELETE":
            raise forms.ValidationError("Please type DELETE to confirm account deletion.")
        return val
