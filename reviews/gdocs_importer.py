import base64
import http.cookiejar
import io
import logging
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from pypdf import PdfReader

from .drive_archive import _post_drive_webhook, is_drive_archive_configured, open_version_file

logger = logging.getLogger(__name__)

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"

GDOC_ID_RE = re.compile(r"docs\.google\.com/document/(?:u/\d+/)?d/([a-zA-Z0-9_-]{10,})")


def _w(tag):
    return f"{{{W_NS}}}{tag}"


def extract_google_doc_id(url):
    if not url:
        return ""
    m = GDOC_ID_RE.search(url.strip())
    return m.group(1) if m else ""


def _fetch_public_docx(doc_id, timeout=30):
    export_url = f"https://docs.google.com/document/d/{doc_id}/export?format=docx"
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )
    req = urllib.request.Request(
        export_url,
        headers={"User-Agent": "SetubandhaPortal/1.0"},
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        data = resp.read()
    if data.startswith(b"PK\x03\x04"):
        return data
    return None


def fetch_google_doc_docx(google_docs_url):
    """
    Download a Google Doc as .docx bytes (which embeds comments, author names,
    threaded replies, resolved states, and exact highlighted text ranges).
    Tries public link export first, then falls back to the Google Apps Script
    webhook for private docs shared with the portal Google account.
    """
    doc_id = extract_google_doc_id(google_docs_url)
    if not doc_id:
        raise ValueError("Not a valid Google Docs document URL.")

    # 1. Direct export (works immediately if shared as "Anyone with the link")
    try:
        public_bytes = _fetch_public_docx(doc_id)
        if public_bytes:
            return doc_id, public_bytes
    except Exception:
        logger.info("Direct Google Doc export unavailable for %s; trying Apps Script fallback.", doc_id)

    # 2. Fallback via Google Apps Script webhook (for private docs shared with the portal Gmail)
    if is_drive_archive_configured():
        try:
            data = _post_drive_webhook({"action": "export_gdoc_docx", "doc_id": doc_id}, timeout=60)
            b64 = data.get("content_base64") or ""
            if b64:
                raw = base64.b64decode(b64)
                if raw.startswith(b"PK\x03\x04"):
                    return doc_id, raw
        except Exception as exc:
            logger.warning("Apps Script Google Doc export failed for %s: %s", doc_id, exc)

    raise RuntimeError(
        "Could not access the Google Doc to extract comments. "
        "Please set the Google Doc's sharing to 'Anyone with the link (Viewer/Commenter)' "
        "or share it with setubandharesearch@gmail.com."
    )


def _extract_quoted_ranges(document_xml_bytes):
    """Map comment w:id -> exact highlighted text between commentRangeStart and commentRangeEnd."""
    ranges = {}
    active_ids = set()
    root = ET.fromstring(document_xml_bytes)

    tag_start = _w("commentRangeStart")
    tag_end = _w("commentRangeEnd")
    tag_t = _w("t")
    tag_p = _w("p")
    tag_br = _w("br")
    tag_tab = _w("tab")
    attr_id = _w("id")

    for elem in root.iter():
        tag = elem.tag
        if tag == tag_start:
            cid = elem.get(attr_id)
            if cid is not None:
                active_ids.add(cid)
                ranges.setdefault(cid, [])
        elif tag == tag_end:
            cid = elem.get(attr_id)
            if cid is not None:
                active_ids.discard(cid)
        elif tag == tag_p and active_ids:
            for cid in active_ids:
                if ranges.get(cid):
                    ranges[cid].append(" ")
        elif tag == tag_br and active_ids:
            for cid in active_ids:
                ranges[cid].append(" ")
        elif tag == tag_tab and active_ids:
            for cid in active_ids:
                ranges[cid].append(" ")
        elif tag == tag_t and active_ids and elem.text:
            for cid in active_ids:
                ranges[cid].append(elem.text)

    cleaned = {}
    for cid, chunks in ranges.items():
        text = re.sub(r"\s+", " ", "".join(chunks)).strip()
        if text:
            cleaned[cid] = text
    return cleaned


def parse_docx_comments(docx_bytes):
    """
    Parse OOXML comments, threaded replies, author names, resolved status,
    and anchored quoted text from an exported Google Doc (.docx).
    Returns a list of root comment dicts:
      {id, author, body, quoted_text, is_resolved, replies: [{id, author, body}]}
    """
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
        names = set(zf.namelist())
        if "word/comments.xml" not in names:
            return []
        comments_xml = zf.read("word/comments.xml")
        doc_xml = zf.read("word/document.xml") if "word/document.xml" in names else b""
        ext_xml = zf.read("word/commentsExtended.xml") if "word/commentsExtended.xml" in names else b""

    quoted_map = _extract_quoted_ranges(doc_xml) if doc_xml else {}

    # Parse commentsExtended.xml for parent-child reply threading & resolved flags
    para_parent = {}
    para_done = {}
    if ext_xml:
        try:
            ext_root = ET.fromstring(ext_xml)
            attr_pid = f"{{{W15_NS}}}paraId"
            attr_parent = f"{{{W15_NS}}}paraIdParent"
            attr_done = f"{{{W15_NS}}}done"
            for ex in ext_root.iter():
                pid = ex.get(attr_pid)
                if not pid:
                    continue
                parent = ex.get(attr_parent)
                if parent:
                    para_parent[pid] = parent
                if ex.get(attr_done) in ("1", "true", "True"):
                    para_done[pid] = True
        except ET.ParseError:
            pass

    comments_root = ET.fromstring(comments_xml)
    attr_id = _w("id")
    attr_author = _w("author")
    attr_w14_pid = f"{{{W14_NS}}}paraId"

    raw_items = []
    para_to_cid = {}
    for c_el in comments_root.findall(_w("comment")):
        cid = c_el.get(attr_id)
        if cid is None:
            continue
        author = (c_el.get(attr_author) or "Previous Reviewer").strip()
        para_lines = []
        para_ids = []
        for p_el in c_el.findall(_w("p")):
            pid = p_el.get(attr_w14_pid)
            if pid:
                para_ids.append(pid)
                para_to_cid[pid] = cid
            parts = []
            for node in p_el.iter():
                if node.tag == _w("t") and node.text:
                    parts.append(node.text)
                elif node.tag in (_w("br"), _w("tab")):
                    parts.append(" ")
            line = "".join(parts).strip()
            if line:
                para_lines.append(line)

        body = "\n".join(para_lines).strip()
        if not body:
            continue
        raw_items.append(
            {
                "id": cid,
                "author": author,
                "body": body,
                "para_ids": para_ids,
                "quoted_text": quoted_map.get(cid, ""),
                "is_resolved": any(para_done.get(pid, False) for pid in para_ids),
                "replies": [],
            }
        )

    by_id = {item["id"]: item for item in raw_items}
    root_comments = []

    def _find_root_parent_cid(item):
        visited = set()
        for pid in item["para_ids"]:
            cur_pid = para_parent.get(pid)
            last_cid = None
            while cur_pid and cur_pid not in visited:
                visited.add(cur_pid)
                parent_cid = para_to_cid.get(cur_pid)
                if parent_cid and parent_cid != item["id"] and parent_cid in by_id:
                    last_cid = parent_cid
                cur_pid = para_parent.get(cur_pid)
            if last_cid:
                return last_cid
        return None

    for item in raw_items:
        parent_cid = _find_root_parent_cid(item)
        if parent_cid and parent_cid in by_id:
            by_id[parent_cid]["replies"].append(
                {
                    "id": item["id"],
                    "author": item["author"],
                    "body": item["body"],
                }
            )
        else:
            root_comments.append(item)

    return root_comments


def _normalize_search(text):
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _normalize_alnum(text):
    return re.sub(r"[^0-9a-zA-Z\u0900-\u097F]+", "", (text or "").lower())


def _extract_pdf_pages_text(version):
    if not version.has_pdf_preview:
        return []
    try:
        with open_version_file(version, preview=not version.is_pdf) as fh:
            reader = PdfReader(fh)
            pages = []
            for idx, page in enumerate(reader.pages):
                txt = page.extract_text() or ""
                pages.append((idx + 1, _normalize_search(txt), _normalize_alnum(txt)))
            return pages
    except Exception:
        logger.warning("Could not read PDF text for page matching on version %s", version.pk, exc_info=True)
        return []


def _match_page_number(quoted_text, pages):
    if not quoted_text or not pages:
        return 1

    norm_q = _normalize_search(quoted_text)
    if len(norm_q) >= 3:
        for page_num, p_norm, _ in pages:
            if norm_q in p_norm:
                return page_num

    alnum_q = _normalize_alnum(quoted_text)
    if len(alnum_q) >= 6:
        for page_num, _, p_alnum in pages:
            if alnum_q in p_alnum:
                return page_num
        # Try matching prefix / middle chunks when a quote crosses a page break or has OCR/font variance
        for chunk_len in (40, 24, 14):
            if len(alnum_q) > chunk_len:
                candidates = [alnum_q[:chunk_len], alnum_q[-chunk_len:]]
                for cand in candidates:
                    for page_num, _, p_alnum in pages:
                        if cand in p_alnum:
                            return page_num

    return 1


def import_google_doc_comments_for_version(version, actor):
    """
    Extract comments from version.google_docs_url and import them as PdfAnnotation /
    AnnotationReply records tagged with `is_imported_from_previous_review=True` and
    preserving each original commenter's name. Idempotent via external_source_id.

    Returns dict: {"imported": int, "replies_imported": int, "skipped": int, "total_found": int}
    """
    from .models import ActivityLog, AnnotationReply, PdfAnnotation

    if not version.google_docs_url:
        raise ValueError("This version does not have a Google Docs link attached.")

    doc_id, docx_bytes = fetch_google_doc_docx(version.google_docs_url)
    parsed_comments = parse_docx_comments(docx_bytes)
    if not parsed_comments:
        return {"imported": 0, "replies_imported": 0, "skipped": 0, "total_found": 0}

    pages = _extract_pdf_pages_text(version)

    imported = 0
    replies_imported = 0
    skipped = 0

    for item in parsed_comments:
        src_id = f"gdoc:{doc_id}:{item['id']}"
        ann = PdfAnnotation.objects.filter(version=version, external_source_id=src_id).first()
        if ann is None:
            page_num = _match_page_number(item["quoted_text"], pages)
            ann = PdfAnnotation.objects.create(
                submission=version.submission,
                version=version,
                author=actor,
                external_author_name=item["author"][:150],
                is_imported_from_previous_review=True,
                external_source_id=src_id,
                annotation_type=PdfAnnotation.AnnotationType.HIGHLIGHT,
                color=PdfAnnotation.Color.PURPLE,
                page_number=page_num,
                selected_text=item["quoted_text"][:2000],
                rects_json=[],
                body=item["body"],
                is_internal=False,
                is_resolved=bool(item["is_resolved"]),
            )
            imported += 1
        else:
            skipped += 1

        for rep in item.get("replies", []):
            rep_src_id = f"gdoc:{doc_id}:{rep['id']}"
            if not AnnotationReply.objects.filter(annotation=ann, external_source_id=rep_src_id).exists():
                AnnotationReply.objects.create(
                    annotation=ann,
                    author=actor,
                    external_author_name=rep["author"][:150],
                    external_source_id=rep_src_id,
                    body=rep["body"],
                )
                replies_imported += 1

    if imported or replies_imported:
        ActivityLog.objects.create(
            submission=version.submission,
            actor=actor,
            action=f"Imported Previous Review Comments (v{version.version_number})",
            details=(
                f"Extracted {imported} comment(s) and {replies_imported} reply(ies) "
                f"from the linked Google Doc."
            ),
        )

    return {
        "imported": imported,
        "replies_imported": replies_imported,
        "skipped": skipped,
        "total_found": len(parsed_comments),
    }
