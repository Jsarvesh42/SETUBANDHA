import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)


def _is_testing():
    return "test" in sys.argv or getattr(settings, "TESTING", False)


def _find_soffice():
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    if os.name == "nt":
        for candidate in (
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ):
            if os.path.isfile(candidate):
                return candidate
    return None


def _has_ms_word():
    if os.name != "nt":
        return False
    for candidate in (
        r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
        r"C:\Program Files (x86)\Microsoft Office\root\Office16\WINWORD.EXE",
        r"C:\Program Files\Microsoft Office\Office16\WINWORD.EXE",
    ):
        if os.path.isfile(candidate):
            return True
    return False


def _convert_with_soffice(soffice_bin, src_path, tmpdir):
    subprocess.run(
        [soffice_bin, "--headless", "--convert-to", "pdf", "--outdir", tmpdir, src_path],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=45,
    )
    out_pdf = Path(tmpdir) / (Path(src_path).stem + ".pdf")
    return out_pdf if out_pdf.is_file() else None


def _convert_with_ms_word(src_path, dst_pdf):
    ps_script = (
        "$word = New-Object -ComObject Word.Application; "
        "$word.Visible = $false; "
        "$word.DisplayAlerts = 0; "
        "$doc = $null; "
        "try { "
        "  $doc = $word.Documents.Open($env:CONVERT_SRC, $false, $true); "
        "  $doc.ExportAsFixedFormat($env:CONVERT_DST, 17); "
        "} finally { "
        "  if ($doc -ne $null) { $doc.Close($false) }; "
        "  $word.Quit(); "
        "}"
    )
    env = os.environ.copy()
    env["CONVERT_SRC"] = str(Path(src_path).resolve())
    env["CONVERT_DST"] = str(Path(dst_pdf).resolve())
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        check=True,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=45,
    )
    return Path(dst_pdf) if Path(dst_pdf).is_file() else None


def generate_pdf_preview(version):
    """
    Convert an uploaded .doc or .docx SubmissionVersion to a PDF preview so the
    interactive PDF.js highlight-and-comment viewer works identically across formats.
    Returns True if a preview PDF was created, False otherwise (never raises).
    """
    if version.is_pdf or (version.preview_pdf and version.preview_pdf.name):
        return True

    if not getattr(settings, "ENABLE_WORD_PDF_CONVERSION", not _is_testing()):
        return False

    tmpdir = tempfile.mkdtemp(prefix="setubandha_conv_")
    try:
        src_path = None
        try:
            candidate_path = version.pdf_file.path
            if os.path.isfile(candidate_path):
                src_path = candidate_path
        except (NotImplementedError, AttributeError, ValueError):
            src_path = None

        # Remote storage fallback (Cloudflare R2 / S3): stage file into tmpdir for conversion
        if not src_path:
            ext = version.file_ext or ".docx"
            staged = os.path.join(tmpdir, f"source{ext}")
            with version.pdf_file.open("rb") as src_fh, open(staged, "wb") as dst_fh:
                shutil.copyfileobj(src_fh, dst_fh)
            src_path = staged

        out_pdf = None
        soffice = _find_soffice()
        if soffice:
            out_pdf = _convert_with_soffice(soffice, src_path, tmpdir)
        elif _has_ms_word():
            out_pdf = _convert_with_ms_word(src_path, os.path.join(tmpdir, "preview.pdf"))

        if out_pdf and out_pdf.is_file():
            data = out_pdf.read_bytes()
            if data.startswith(b"%PDF-"):
                version.preview_pdf.save(
                    f"v{version.version_number}_preview.pdf",
                    ContentFile(data),
                    save=True,
                )
                return True
    except Exception:
        logger.warning(
            "Word-to-PDF preview conversion skipped/failed for version %s",
            version.pk,
            exc_info=True,
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    return False


_SCRIPT_TAG_RE = re.compile(r"<\s*(script|iframe|object|embed|style)[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)
_EVENT_ATTR_RE = re.compile(r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_JS_HREF_RE = re.compile(r"""(href|src)\s*=\s*["']\s*javascript:[^"']*["']""", re.I)


def render_docx_to_safe_html(version):
    """
    Fallback pure-Python HTML renderer for .docx uploads when no PDF preview exists.
    Returns sanitized HTML string or empty string on failure.
    """
    if not version.is_docx:
        return ""
    try:
        import mammoth
        from .drive_archive import open_version_file

        with open_version_file(version, preview=False) as f:
            result = mammoth.convert_to_html(f)
        html = result.value or ""
        html = _SCRIPT_TAG_RE.sub("", html)
        html = _EVENT_ATTR_RE.sub("", html)
        html = _JS_HREF_RE.sub("", html)
        return html
    except Exception:
        logger.warning("DOCX HTML fallback rendering failed for version %s", version.pk, exc_info=True)
        return ""
