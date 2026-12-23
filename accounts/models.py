import secrets
from datetime import timedelta

from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    """Custom manager for User with email as primary identifier and optional enrollment_id."""

    def create_user(self, email, full_name, password=None, enrollment_id=None, **extra_fields):
        if not email:
            raise ValueError("Email address is required.")
        email = self.normalize_email(email).strip().lower()
        if enrollment_id is not None:
            enrollment_id = enrollment_id.strip() or None

        user = self.model(
            email=email,
            full_name=full_name.strip(),
            enrollment_id=enrollment_id,
            **extra_fields,
        )
        if password:
            user.set_password(password)
            user.must_set_password = extra_fields.get("must_set_password", False)
        else:
            user.set_unusable_password()
            user.must_set_password = True
        user.save(using=self._db)
        return user

    def create_superuser(self, email, full_name, password=None, **extra_fields):
        extra_fields.setdefault("role", User.Role.COORDINATOR)
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("must_set_password", False)
        if not password:
            raise ValueError("Superusers must have a password.")
        return self.create_user(email=email, full_name=full_name, password=password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """User account supporting Scholars, Teachers/Reviewers, and Coordinators."""

    class Role(models.TextChoices):
        STUDENT = "student", "Scholar / Student"
        TA = "ta", "TA"
        TEACHER = "teacher", "Teacher / Reviewer"
        COORDINATOR = "coordinator", "Coordinator / Admin"

    email = models.EmailField(unique=True)
    enrollment_id = models.CharField(
        max_length=50,
        unique=True,
        null=True,
        blank=True,
        help_text="University Enrollment ID (for Scholars).",
    )
    full_name = models.CharField(max_length=255)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.STUDENT)
    batch = models.CharField(max_length=100, blank=True, help_text="e.g., 2025-2027 Setubandha IKS")
    department_or_domain = models.CharField(
        max_length=150,
        blank=True,
        help_text="IKS specialization or Shastra domain.",
    )
    must_set_password = models.BooleanField(
        default=True,
        help_text="Prompt user to set a password after their first OTP login.",
    )
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["role", "full_name"]

    def __str__(self):
        if self.enrollment_id:
            return f"{self.full_name} ({self.enrollment_id})"
        return f"{self.full_name} ({self.email})"

    @property
    def is_student(self):
        return self.role == self.Role.STUDENT

    @property
    def is_ta(self):
        return self.role == self.Role.TA

    @property
    def is_teacher(self):
        return self.role == self.Role.TEACHER

    @property
    def is_coordinator(self):
        return self.role == self.Role.COORDINATOR or self.is_superuser


class EmailOTP(models.Model):
    """One-time passcode sent via email for passwordless/first-time login."""

    EXPIRY_MINUTES = 10
    MAX_ATTEMPTS = 5
    RESEND_COOLDOWN_SECONDS = 60

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="otps")
    otp_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveIntegerField(default=0)
    is_used = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]

    @classmethod
    def can_send_new(cls, user):
        """Return (allowed, wait_seconds) enforcing a resend cooldown."""
        latest = cls.objects.filter(user=user, is_used=False).first()
        if not latest:
            return True, 0
        elapsed = (timezone.now() - latest.created_at).total_seconds()
        if elapsed < cls.RESEND_COOLDOWN_SECONDS:
            return False, int(cls.RESEND_COOLDOWN_SECONDS - elapsed) + 1
        return True, 0

    @classmethod
    def generate_for_user(cls, user):
        """Invalidate prior unused OTPs and generate a fresh 6-digit OTP."""
        cls.objects.filter(user=user, is_used=False).update(is_used=True)
        code = f"{secrets.randbelow(1000000):06d}"
        otp = cls.objects.create(
            user=user,
            otp_hash=make_password(code),
            expires_at=timezone.now() + timedelta(minutes=cls.EXPIRY_MINUTES),
        )
        return otp, code

    def verify(self, raw_code):
        """Verify a raw 6-digit OTP code; returns (ok, error_message)."""
        if self.is_used:
            return False, "This OTP has already been used. Please request a new one."
        if timezone.now() > self.expires_at:
            self.is_used = True
            self.save(update_fields=["is_used"])
            return False, "This OTP has expired. Please request a new one."
        if self.attempts >= self.MAX_ATTEMPTS:
            self.is_used = True
            self.save(update_fields=["is_used"])
            return False, "Too many failed attempts. Please request a new OTP."

        if check_password(raw_code.strip(), self.otp_hash):
            self.is_used = True
            self.save(update_fields=["is_used"])
            return True, ""

        self.attempts += 1
        if self.attempts >= self.MAX_ATTEMPTS:
            self.is_used = True
        self.save(update_fields=["attempts", "is_used"])
        return False, "Invalid OTP code."
