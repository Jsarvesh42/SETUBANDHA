from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse


class RoleLinkGuardMiddleware:
    """
    When an email/deep link specifies ?as=coordinator|teacher|student and the browser
    is currently logged into a different role, automatically log out the stale session
    and redirect to Sign In with ?next=<target> so the user lands in the right portal.
    """

    ROLE_LABELS = {
        "coordinator": "Coordinator / Admin",
        "teacher": "Faculty Reviewer",
        "ta": "TA",
        "student": "Scholar",
    }

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        expected = request.GET.get("as", "").strip().lower()
        if expected in self.ROLE_LABELS and request.user.is_authenticated:
            matches = (
                (expected == "coordinator" and request.user.is_coordinator)
                or (expected == "teacher" and request.user.is_teacher)
                or (expected == "ta" and request.user.is_ta)
                or (expected == "student" and request.user.is_student)
            )
            if not matches:
                prev_role = request.user.get_role_display()
                logout(request)
                params = request.GET.copy()
                params.pop("as", None)
                clean_target = request.path + (f"?{params.urlencode()}" if params else "")
                messages.info(
                    request,
                    f"Signed out of your {prev_role} session because this link is for a {self.ROLE_LABELS[expected]}. Please sign in to continue.",
                )
                login_url = f"{reverse('accounts:login')}?{urlencode({'next': clean_target})}"
                return redirect(login_url)
        return self.get_response(request)


class ForcePasswordSetupMiddleware:
    """Redirect authenticated users with must_set_password=True to set their password first."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and getattr(request.user, "must_set_password", False):
            set_pw_url = reverse("accounts:set_password")
            logout_url = reverse("accounts:logout")
            admin_url = reverse("admin:index")
            allowed_prefixes = (set_pw_url, logout_url, "/static/", admin_url)
            if not any(request.path.startswith(p) for p in allowed_prefixes):
                return redirect(set_pw_url)
        return self.get_response(request)


class NoStoreHTMLMiddleware:
    """Prevent browsers from caching dynamic HTML pages in BFCache (avoids stale CSRF tokens and logged-out views on Back)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        content_type = response.get("Content-Type", "")
        if "text/html" in content_type and not request.path.startswith("/static/"):
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response["Pragma"] = "no-cache"
            response["Expires"] = "0"
        return response
