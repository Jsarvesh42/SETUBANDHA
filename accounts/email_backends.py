import http.cookiejar
import json
import logging
import re
import urllib.error
import urllib.request
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


def _summarize_non_json_response(raw, final_url=""):
    title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, flags=re.IGNORECASE | re.DOTALL)
    title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else ""
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.IGNORECASE | re.DOTALL)
    body = re.sub(r"<[^>]+>", " ", body)
    body = re.sub(r"\s+", " ", body).strip()
    snippet = body[:220]
    parts = [p for p in (title, snippet) if p]
    detail = " — ".join(parts) if parts else "empty response"
    host_hint = ""
    if "accounts.google.com" in final_url:
        host_hint = " (redirected to Google Sign-In; re-deploy with 'Who has access: Anyone' and use the /exec URL)"
    return f"Email webhook returned non-JSON response{host_hint}: {detail}"


class WebhookEmailBackend(BaseEmailBackend):
    """
    Send Django emails over HTTPS (port 443) via a Google Apps Script Web App
    or compatible JSON webhook — works on Render Free tier where SMTP ports
    (25/465/587) are blocked.
    """

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        webhook_url = getattr(settings, "EMAIL_WEBHOOK_URL", "").strip()
        webhook_secret = getattr(settings, "EMAIL_WEBHOOK_SECRET", "").strip()
        timeout = int(getattr(settings, "EMAIL_TIMEOUT", 20))

        if not webhook_url:
            if not self.fail_silently:
                raise RuntimeError("EMAIL_WEBHOOK_URL is not configured.")
            return 0

        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        sent_count = 0
        for message in email_messages:
            recipients = list(message.recipients())
            if not recipients:
                continue

            from_name, from_addr = parseaddr(message.from_email or settings.DEFAULT_FROM_EMAIL)
            payload = {
                "secret": webhook_secret,
                "to": recipients,
                "subject": message.subject or "",
                "body": message.body or "",
                "from_name": from_name or "Setubandha Journal",
                "reply_to": (message.reply_to[0] if message.reply_to else from_addr),
            }

            try:
                req = urllib.request.Request(
                    webhook_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "SetubandhaPortal/1.0",
                    },
                    method="POST",
                )
                with opener.open(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    final_url = resp.geturl() if hasattr(resp, "geturl") else ""
                    if resp.status >= 400:
                        raise RuntimeError(f"Email webhook HTTP {resp.status}: {raw[:200]}")
                    if raw:
                        try:
                            data = json.loads(raw)
                        except json.JSONDecodeError:
                            raise RuntimeError(_summarize_non_json_response(raw, final_url))
                        if not data.get("ok", False):
                            raise RuntimeError(data.get("error") or f"Email webhook rejected request: {raw[:200]}")
                sent_count += 1
            except Exception as exc:
                logger.exception("Webhook email delivery failed: %s", exc)
                if not self.fail_silently:
                    raise

        return sent_count
