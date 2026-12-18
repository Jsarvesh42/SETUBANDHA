import base64
import http.cookiejar
import io
import json
import logging
import os
import re
import urllib.request

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
}


def _drive_webhook_config():
    url = (
        getattr(settings, "DRIVE_WEBHOOK_URL", "").strip()
        or getattr(settings, "EMAIL_WEBHOOK_URL", "").strip()
    )
    secret = (
        getattr(settings, "DRIVE_WEBHOOK_SECRET", "").strip()
        or getattr(settings, "EMAIL_WEBHOOK_SECRET", "").strip()
    )
    return url, secret


def is_drive_archive_configured():
    url, _ = _drive_webhook_config()
    return bool(url)


def _sanitize_name(value, max_len=80, fallback="Untitled"):
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", (value or "")).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:max_len].strip() or fallback)


def _post_drive_webhook(payload, timeout=90):
    url, secret = _drive_webhook_config()
    if not url:
        raise RuntimeError("DRIVE_WEBHOOK_URL / EMAIL_WEBHOOK_URL is not configured.")

    body_dict = {**payload, "secret": secret}
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    req = urllib.request.Request(
        url,
        data=json.dumps(body_dict).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "SetubandhaPortal/1.0",
        },
        method="POST",
    )
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
        if resp.status >= 400:
            raise RuntimeError(f"Drive webhook HTTP {resp.status}: {raw[:200]}")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Drive webhook returned non-JSON response: {raw[:200]}") from exc
        if not data.get("ok", False):
            raise RuntimeError(data.get("error") or f"Drive webhook rejected request: {raw[:200]}")
        return data


def _upload_bytes_to_drive(folder_path, filename, mime_type, raw_bytes):
    data = _post_drive_webhook(
        {
            "action": "upload_to_drive",
            "folder_path": folder_path,
            "filename": filename,
            "mime_type": mime_type,
            "content_base64": base64.b64encode(raw_bytes).decode("ascii"),
        }
    )
    file_id = (data.get("file_id") or "").strip()
    if not file_id:
        raise RuntimeError("Drive webhook response missing file_id.")
    return file_id, (data.get("url") or "").strip()


def _download_bytes_from_drive(file_id):
    data = _post_drive_webhook(
        {
            "action": "download_from_drive",
            "file_id": file_id,
        }
    )
    b64 = data.get("content_base64") or ""
    if not b64:
        raise RuntimeError("Drive webhook response missing file content.")
    return base64.b64decode(b64)


def archive_version_to_drive(version):
    """
    Copy a SubmissionVersion's manuscript (and preview PDF if present) to Google Drive,
    record the Drive file ID/URL, and ONLY AFTER confirmation delete the file(s) from
    Neon Object Storage / local disk to free up storage quota.
    Returns True if archived (or already archived), False on skip/failure.
    """
    if not is_drive_archive_configured():
        return False

    has_primary_file = bool(version.pdf_file and version.pdf_file.name)
    has_preview_file = bool(version.preview_pdf and version.preview_pdf.name)

    if version.drive_file_id and not has_primary_file and not has_preview_file:
        return True
    if not has_primary_file:
        return bool(version.drive_file_id)

    sub = version.submission
    root_folder = getattr(settings, "DRIVE_ARCHIVE_ROOT_FOLDER", "Setubandha Approved Papers")
    type_folder = f"{sub.get_submission_type_display()}s"
    sub_folder = f"Sub_{sub.id} - {_sanitize_name(sub.title, max_len=70)}"
    folder_path = [root_folder, type_folder, sub_folder]

    orig_name = os.path.basename(version.pdf_file.name)
    ext = version.file_ext
    mime = MIME_BY_EXT.get(ext, "application/octet-stream")
    drive_filename = f"v{version.version_number}_{_sanitize_name(sub.title, max_len=60)}{ext}"

    try:
        with version.pdf_file.open("rb") as fh:
            primary_bytes = fh.read()

        file_id, file_url = _upload_bytes_to_drive(folder_path, drive_filename, mime, primary_bytes)

        preview_file_id = version.drive_preview_file_id
        if has_preview_file:
            with version.preview_pdf.open("rb") as pfh:
                preview_bytes = pfh.read()
            preview_name = f"v{version.version_number}_{_sanitize_name(sub.title, max_len=60)}_preview.pdf"
            preview_file_id, _ = _upload_bytes_to_drive(
                folder_path, preview_name, "application/pdf", preview_bytes
            )

        # Persist Drive metadata BEFORE deleting from primary storage
        version.original_filename = orig_name[:255]
        version.drive_file_id = file_id
        version.drive_file_url = file_url
        version.drive_preview_file_id = preview_file_id or ""
        version.archived_to_drive_at = timezone.now()
        version.save(
            update_fields=[
                "original_filename",
                "drive_file_id",
                "drive_file_url",
                "drive_preview_file_id",
                "archived_to_drive_at",
            ]
        )

        # Now safely reclaim space from Neon Object Storage / local storage
        if has_primary_file:
            try:
                version.pdf_file.delete(save=False)
            except Exception:
                logger.warning("Could not delete archived pdf_file %s from primary storage", orig_name, exc_info=True)
            version.pdf_file = None

        if has_preview_file:
            try:
                version.preview_pdf.delete(save=False)
            except Exception:
                logger.warning("Could not delete archived preview_pdf for version %s", version.pk, exc_info=True)
            version.preview_pdf = None

        version.save(update_fields=["pdf_file", "preview_pdf"])
        return True
    except Exception:
        logger.warning(
            "Google Drive archiving failed for submission %s version v%s; keeping file in primary storage.",
            sub.pk,
            version.version_number,
            exc_info=True,
        )
        return False


def archive_submission_to_drive(submission, actor=None):
    """
    Archive all versions of an Approved submission to Google Drive and reclaim
    Neon Object Storage space. Never raises so approval always succeeds.
    Returns (archived_count, total_versions).
    """
    from .models import ActivityLog, Submission

    if submission.status != Submission.Status.APPROVED or not is_drive_archive_configured():
        return 0, 0

    versions = list(submission.versions.all())
    archived = 0
    for version in versions:
        already_done = bool(version.drive_file_id) and not (version.pdf_file and version.pdf_file.name)
        if already_done:
            archived += 1
            continue
        if archive_version_to_drive(version):
            archived += 1

    if archived > 0:
        ActivityLog.objects.create(
            submission=submission,
            actor=actor,
            action="Archived Approved Paper to Google Drive",
            details=f"Moved {archived}/{len(versions)} version file(s) to Google Drive storage.",
        )

    return archived, len(versions)


def open_version_file(version, preview=False):
    """
    Return an open binary stream for a SubmissionVersion's manuscript or PDF preview,
    transparently reading from primary storage (Neon Object Storage / local disk)
    or streaming back from Google Drive if archived.
    """
    if preview:
        if version.preview_pdf and version.preview_pdf.name:
            return version.preview_pdf.open("rb")
        if version.drive_preview_file_id:
            return io.BytesIO(_download_bytes_from_drive(version.drive_preview_file_id))
        raise FileNotFoundError(f"No preview PDF available for version {version.pk}.")

    if version.pdf_file and version.pdf_file.name:
        return version.pdf_file.open("rb")
    if version.drive_file_id:
        return io.BytesIO(_download_bytes_from_drive(version.drive_file_id))
    raise FileNotFoundError(f"No manuscript file available for version {version.pk}.")
