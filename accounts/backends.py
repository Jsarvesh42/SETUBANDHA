from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q

User = get_user_model()


def find_user_by_identifier(identifier):
    """Look up an active user by email or enrollment_id (case-insensitive)."""
    if not identifier:
        return None
    cleaned = identifier.strip()
    return User.objects.filter(
        Q(email__iexact=cleaned) | Q(enrollment_id__iexact=cleaned)
    ).first()


class EnrollmentOrEmailBackend(ModelBackend):
    """Authenticate using either Email or Enrollment ID plus password."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        identifier = username or kwargs.get("email") or kwargs.get("enrollment_id")
        if not identifier or not password:
            return None

        user = find_user_by_identifier(identifier)
        if user and user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
