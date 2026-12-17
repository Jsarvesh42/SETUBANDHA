import json
import logging
import urllib.error
import urllib.request
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

logger = logging.getLogger(__name__)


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
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    if resp.status >= 400:
                        raise RuntimeError(f"Email webhook HTTP {resp.status}: {raw[:200]}")
                    if raw:
                        try:
                            data = json.loads(raw)
                        except json.JSONDecodeError:
                            # Non-JSON HTML usually means Apps Script deployment permissions
                            # were not set to "Anyone" or the URL is wrong.
                            raise RuntimeError(
                                "Email webhook returned non-JSON response. "
                                "Ensure the Google Apps Script Web App is deployed with access set to 'Anyone'."
                            )
                        if not data.get("ok", False):
                            raise RuntimeError(data.get("error") or f"Email webhook rejected request: {raw[:200]}")
                sent_count += 1
            except Exception as exc:
                logger.exception("Webhook email delivery failed: %s", exc)
                if not self.fail_silently:
                    raise

        return sent_count
