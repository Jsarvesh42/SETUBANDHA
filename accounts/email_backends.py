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


def _format_brevo_address(raw_addr):
    name, addr = parseaddr(raw_addr or "")
    name = name.strip()
    addr = addr.strip()
    if not addr:
        return None
    if name:
        return {"email": addr, "name": name}
    return {"email": addr}


def _extract_brevo_error(raw_body):
    text = (raw_body or "").strip()
    if not text:
        return "empty response"
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[:220]
    if isinstance(data, dict):
        code = str(data.get("code") or "").strip()
        message = str(data.get("message") or "").strip()
        if code and message:
            return f"{code}: {message}"
        if message:
            return message
        if code:
            return code
    return text[:220]


class BrevoEmailBackend(BaseEmailBackend):
    """
    Send Django emails over HTTPS (port 443) via Brevo's Transactional Email API (v3).
    Works on Render Free tier where SMTP ports (25/465/587) are blocked and avoids
    personal Gmail daily/burst sending limits.
    """

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        api_key = getattr(settings, "BREVO_API_KEY", "").strip()
        api_url = (
            getattr(settings, "BREVO_API_URL", "https://api.brevo.com/v3/smtp/email").strip()
            or "https://api.brevo.com/v3/smtp/email"
        )
        timeout = int(getattr(settings, "EMAIL_TIMEOUT", 20))
        sender_override = getattr(settings, "BREVO_SENDER_EMAIL", "").strip()

        if not api_key:
            if not self.fail_silently:
                raise RuntimeError("BREVO_API_KEY is not configured.")
            return 0

        sent_count = 0
        for message in email_messages:
            to_list = [a for a in (_format_brevo_address(r) for r in (message.to or [])) if a]
            cc_list = [a for a in (_format_brevo_address(r) for r in (message.cc or [])) if a]
            bcc_list = [a for a in (_format_brevo_address(r) for r in (message.bcc or [])) if a]

            if not to_list:
                if cc_list:
                    to_list, cc_list = cc_list, []
                elif bcc_list:
                    to_list, bcc_list = bcc_list, []
                else:
                    continue

            default_name, default_addr = parseaddr(message.from_email or settings.DEFAULT_FROM_EMAIL)
            if sender_override:
                override_name, override_addr = parseaddr(sender_override)
                from_name = (override_name or default_name or "").strip() or "Setubandha Journal"
                from_addr = override_addr.strip()
            else:
                from_name = (default_name or "").strip() or "Setubandha Journal"
                from_addr = default_addr.strip()

            try:
                if not from_addr:
                    raise RuntimeError(
                        "Brevo sender email is not configured (set DEFAULT_FROM_EMAIL or BREVO_SENDER_EMAIL)."
                    )

                payload = {
                    "sender": {"name": from_name, "email": from_addr},
                    "to": to_list,
                    "subject": message.subject or "",
                }
                if cc_list:
                    payload["cc"] = cc_list
                if bcc_list:
                    payload["bcc"] = bcc_list
                if message.reply_to:
                    reply_to = _format_brevo_address(message.reply_to[0])
                    if reply_to:
                        payload["replyTo"] = reply_to

                if getattr(message, "content_subtype", "plain") == "html":
                    payload["htmlContent"] = message.body or ""
                else:
                    if message.body:
                        payload["textContent"] = message.body
                    for alt_content, mimetype in getattr(message, "alternatives", []):
                        if mimetype == "text/html" and alt_content:
                            payload["htmlContent"] = alt_content
                            break

                if "textContent" not in payload and "htmlContent" not in payload:
                    payload["textContent"] = " "

                req = urllib.request.Request(
                    api_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "api-key": api_key,
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "User-Agent": "SetubandhaPortal/1.0",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    if resp.status >= 400:
                        raise RuntimeError(f"Brevo API HTTP {resp.status}: {_extract_brevo_error(raw)}")
                sent_count += 1
            except urllib.error.HTTPError as exc:
                try:
                    err_body = exc.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    err_body = ""
                err = RuntimeError(f"Brevo API HTTP {exc.code}: {_extract_brevo_error(err_body)}")
                logger.exception("Brevo email delivery failed: %s", err)
                if not self.fail_silently:
                    raise err from exc
            except Exception as exc:
                logger.exception("Brevo email delivery failed: %s", exc)
                if not self.fail_silently:
                    raise

        return sent_count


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
