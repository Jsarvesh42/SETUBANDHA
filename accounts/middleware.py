from django.shortcuts import redirect
from django.urls import reverse


class ForcePasswordSetupMiddleware:
    """Redirect authenticated users with must_set_password=True to set their password first."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and getattr(request.user, "must_set_password", False):
            set_pw_url = reverse("accounts:set_password")
            logout_url = reverse("accounts:logout")
            allowed_prefixes = (set_pw_url, logout_url, "/static/", "/admin/")
            if not any(request.path.startswith(p) for p in allowed_prefixes):
                return redirect(set_pw_url)
        return self.get_response(request)
