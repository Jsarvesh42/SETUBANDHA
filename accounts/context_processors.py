from django.urls import reverse

from .utils import get_ta_invite_token, get_teacher_invite_token


def admin_invite_links(request):
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_coordinator):
        return {}
    return {
        "admin_teacher_invite_url": request.build_absolute_uri(
            reverse("accounts:register_teacher", args=[get_teacher_invite_token()])
        ),
        "admin_ta_invite_url": request.build_absolute_uri(
            reverse("accounts:register_ta", args=[get_ta_invite_token()])
        ),
    }
