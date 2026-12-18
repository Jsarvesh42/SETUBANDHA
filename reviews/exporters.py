import io
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

PDF_COLOR_RGB = {
    "yellow": (1.0, 0.92, 0.23),
    "red": (0.96, 0.42, 0.42),
    "green": (0.45, 0.88, 0.56),
    "blue": (0.45, 0.72, 0.98),
    "purple": (0.78, 0.58, 0.98),
}

WORD_HIGHLIGHT_MAP = {
    "yellow": "yellow",
    "red": "red",
    "green": "green",
    "blue": "cyan",
    "purple": "magenta",
}

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
COMMENTS_REL_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments"
COMMENTS_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"

ET.register_namespace("w", W_NS)


def _w(tag):
    return f"{{{W_NS}}}{tag}"


def _format_comment_lines(ann):
    """Build clean plain-text lines for a PDF/Word comment including replies & status."""
    lines = []
    if ann.get("annotation_type") == "pin":
        lines.append(f"[Pinned on Page {ann.get('page_number', 1)}]")
    if ann.get("is_imported_from_previous_review"):
        lines.append("[Extracted from previous review]")
    if ann.get("is_internal"):
        lines.append("[Faculty Only]")
    if ann.get("is_resolved"):
        resolver = ann.get("resolved_by_label") or ""
        lines.append(f"[Resolved{f' by {resolver}' if resolver else ''}]")

    body = (ann.get("body") or "").strip()
    if body:
        lines.append(body)
    elif ann.get("selected_text"):
        lines.append(f"Highlighted: {ann['selected_text'][:180]}")

    for rep in ann.get("replies") or []:
        r_author = rep.get("author_label") or "User"
        r_body = (rep.get("body") or "").strip()
        if r_body:
            lines.append(f"↳ {r_author}: {r_body}")

    return lines or ["Highlight"]


def export_annotated_pdf(version, annotations_data):
    """
    Return bytes of a PDF with genuine ISO 32000 Highlight and Sticky Note (Text)
    annotations readable natively in Adobe Acrobat, Chrome, Edge, and Preview.
    """
    from .drive_archive import open_version_file

    if not version.has_pdf_preview:
        raise ValueError("No PDF file or PDF preview available for this version.")

    with open_version_file(version, preview=not version.is_pdf) as f:
        reader = PdfReader(f)
        writer = PdfWriter()
        writer.append(reader)

    num_pages = len(writer.pages)
    if num_pages == 0:
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()

    subtype_map = {
        "highlight": "/Highlight",
        "underline": "/Underline",
        "strikethrough": "/StrikeOut",
    }

    margin_note_counts = {}
    for ann in annotations_data:
        page_idx = max(0, min(num_pages - 1, int(ann.get("page_number", 1)) - 1))
        page = writer.pages[page_idx]
        box = page.cropbox or page.mediabox
        llx = float(box.left)
        lly = float(box.bottom)
        urx = float(box.right)
        ury = float(box.top)
        pw = urx - llx
        ph = ury - lly

        rgb = PDF_COLOR_RGB.get(ann.get("color", "yellow"), PDF_COLOR_RGB["yellow"])
        color_arr = ArrayObject([FloatObject(rgb[0]), FloatObject(rgb[1]), FloatObject(rgb[2])])
        author_label = ann.get("author_label") or "Reviewer"
        contents_text = "\n".join(_format_comment_lines(ann))
        rects = ann.get("rects") or []
        is_margin_fallback = False
        if not rects:
            if ann.get("is_imported_from_previous_review") or ann.get("body"):
                slot = margin_note_counts.get(page_idx, 0)
                margin_note_counts[page_idx] = slot + 1
                rects = [{"x": 0.94, "y": min(0.92, 0.08 + slot * 0.055)}]
                is_margin_fallback = True
            else:
                continue

        if ann.get("annotation_type") == "pin" or is_margin_fallback:
            pt = rects[0]
            cx = llx + float(pt.get("x", 0.5)) * pw
            cy = ury - float(pt.get("y", 0.5)) * ph
            annot = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Annot"),
                    NameObject("/Subtype"): NameObject("/Text"),
                    NameObject("/Name"): NameObject("/Comment"),
                    NameObject("/Rect"): ArrayObject(
                        [
                            FloatObject(max(llx, cx - 10)),
                            FloatObject(max(lly, cy - 10)),
                            FloatObject(min(urx, cx + 10)),
                            FloatObject(min(ury, cy + 10)),
                        ]
                    ),
                    NameObject("/C"): color_arr,
                    NameObject("/T"): TextStringObject(author_label),
                    NameObject("/Contents"): TextStringObject(contents_text),
                    NameObject("/Open"): BooleanObject(False),
                    NameObject("/F"): NumberObject(4),
                }
            )
            writer.add_annotation(page_number=page_idx, annotation=annot)
            continue

        quad_points = []
        min_x, min_y = urx, ury
        max_x, max_y = llx, lly
        for r in rects:
            nx = float(r.get("x", 0))
            ny = float(r.get("y", 0))
            nw = max(0.004, float(r.get("w", 0.01)))
            nh = max(0.004, float(r.get("h", 0.01)))
            x1 = llx + nx * pw
            x2 = min(urx, llx + (nx + nw) * pw)
            y2 = ury - ny * ph
            y1 = max(lly, ury - (ny + nh) * ph)
            min_x = min(min_x, x1)
            min_y = min(min_y, y1)
            max_x = max(max_x, x2)
            max_y = max(max_y, y2)
            # PDF QuadPoints order: top-left, top-right, bottom-left, bottom-right
            quad_points.extend(
                [
                    FloatObject(x1),
                    FloatObject(y2),
                    FloatObject(x2),
                    FloatObject(y2),
                    FloatObject(x1),
                    FloatObject(y1),
                    FloatObject(x2),
                    FloatObject(y1),
                ]
            )

        if not quad_points:
            continue

        subtype = subtype_map.get(ann.get("annotation_type", "highlight"), "/Highlight")
        annot = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject(subtype),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(min_x), FloatObject(min_y), FloatObject(max_x), FloatObject(max_y)]
                ),
                NameObject("/QuadPoints"): ArrayObject(quad_points),
                NameObject("/C"): color_arr,
                NameObject("/CA"): FloatObject(0.6),
                NameObject("/T"): TextStringObject(author_label),
                NameObject("/Contents"): TextStringObject(contents_text),
                NameObject("/F"): NumberObject(4),
            }
        )
        writer.add_annotation(page_number=page_idx, annotation=annot)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _normalize_ws(text):
    return re.sub(r"\s+", " ", (text or "")).strip()


def _paragraph_text(p_elem):
    return "".join(t.text or "" for t in p_elem.iter(_w("t")))


def _find_matching_paragraph(paragraphs, selected_text):
    """Find best matching <w:p> for a highlight quote or nearest-pin text snippet."""
    needle = _normalize_ws(selected_text).lower()
    if len(needle) < 2:
        return None

    # 1. Exact normalized substring match
    for idx, p in enumerate(paragraphs):
        hay = _normalize_ws(_paragraph_text(p)).lower()
        if needle in hay:
            return idx

    # 2. Shorter prefix/core window match (handles PDF line-break hyphenation or partial overlaps)
    words = [w for w in re.split(r"\s+", needle) if len(w) >= 2]
    if len(words) >= 3:
        for window in (6, 4, 3):
            if len(words) >= window:
                chunk = " ".join(words[:window])
                for idx, p in enumerate(paragraphs):
                    hay = _normalize_ws(_paragraph_text(p)).lower()
                    if chunk in hay:
                        return idx

    # 3. Best word-overlap paragraph (>= 50% overlap)
    if words:
        word_set = set(words)
        best_idx = None
        best_score = 0.0
        for idx, p in enumerate(paragraphs):
            hay_words = set(re.split(r"\s+", _normalize_ws(_paragraph_text(p)).lower()))
            if not hay_words:
                continue
            overlap = len(word_set & hay_words) / len(word_set)
            if overlap >= 0.5 and overlap > best_score:
                best_score = overlap
                best_idx = idx
        return best_idx

    return None


def _attach_word_comment_to_paragraph(p_elem, comment_id, highlight_color=None, selected_text=""):
    """Wrap matching runs (or paragraph runs) with w:commentRangeStart/End and optional highlight."""
    runs = [child for child in list(p_elem) if child.tag == _w("r")]
    if not runs:
        # Ensure paragraph has at least one empty run so Word/Docs displays the comment cleanly
        r = ET.SubElement(p_elem, _w("r"))
        ET.SubElement(r, _w("t"))
        runs = [r]

    # Try narrowing to the runs overlapping selected_text for cleaner highlighting
    target_runs = runs
    needle = _normalize_ws(selected_text).lower()
    if needle and len(runs) > 1:
        # Build character map across runs to find start/end run indices
        combined = ""
        spans = []
        for r in runs:
            r_txt = "".join(t.text or "" for t in r.iter(_w("t")))
            start_pos = len(combined)
            combined += r_txt
            spans.append((start_pos, len(combined), r))
        pos = combined.lower().find(needle[:60])
        if pos >= 0:
            end_pos = pos + min(len(needle), len(combined) - pos)
            matched = [r for s, e, r in spans if e > pos and s < end_pos]
            if matched:
                target_runs = matched

    if highlight_color:
        for r in target_runs:
            rpr = r.find(_w("rPr"))
            if rpr is None:
                rpr = ET.Element(_w("rPr"))
                r.insert(0, rpr)
            if rpr.find(_w("highlight")) is None:
                hl = ET.SubElement(rpr, _w("highlight"))
                hl.set(_w("val"), highlight_color)

    children = list(p_elem)
    first_idx = children.index(target_runs[0])
    last_idx = children.index(target_runs[-1])

    start_el = ET.Element(_w("commentRangeStart"), {_w("id"): str(comment_id)})
    end_el = ET.Element(_w("commentRangeEnd"), {_w("id"): str(comment_id)})
    ref_run = ET.Element(_w("r"))
    ET.SubElement(ref_run, _w("commentReference"), {_w("id"): str(comment_id)})

    # Insert from back to front to keep indices valid
    p_elem.insert(last_idx + 1, ref_run)
    p_elem.insert(last_idx + 1, end_el)
    p_elem.insert(first_idx, start_el)


def _initials_for(name):
    parts = [p[0].upper() for p in re.split(r"\s+", (name or "R").strip()) if p]
    return "".join(parts[:3]) or "R"


def _build_minimal_docx_from_pdf(pdf_bytes):
    """Build a clean minimal .docx from extracted PDF text so PDF uploads can also export to Word/Google Docs with native comments."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages_text = [(idx + 1, (page.extract_text() or "")) for idx, page in enumerate(reader.pages)]

    doc_root = ET.Element(_w("document"))
    body = ET.SubElement(doc_root, _w("body"))
    multi_page = len(pages_text) > 1

    for page_num, text in pages_text:
        if multi_page:
            hp = ET.SubElement(body, _w("p"))
            hr = ET.SubElement(hp, _w("r"))
            hrpr = ET.SubElement(hr, _w("rPr"))
            ET.SubElement(hrpr, _w("b"))
            ht = ET.SubElement(hr, _w("t"))
            ht.text = f"Page {page_num}"

        raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if not raw_lines:
            p = ET.SubElement(body, _w("p"))
            r = ET.SubElement(p, _w("r"))
            t = ET.SubElement(r, _w("t"))
            t.text = f"[Page {page_num} — non-selectable/scanned content]"
            continue

        for ln in raw_lines:
            # Strip XML-illegal control chars
            clean_ln = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", ln)
            if not clean_ln:
                continue
            p = ET.SubElement(body, _w("p"))
            r = ET.SubElement(p, _w("r"))
            t = ET.SubElement(r, _w("t"))
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            t.text = clean_ln

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr("word/document.xml", ET.tostring(doc_root, encoding="utf-8", xml_declaration=True))
    return buf.getvalue()


def export_annotated_docx(version, annotations_data):
    """
    Return bytes of a .docx file with native Microsoft Word / Google Docs margin
    comments (word/comments.xml) and highlights. Works directly on .docx uploads
    and extracts text cleanly into .docx for .pdf / .doc uploads with a PDF preview.
    """
    from .drive_archive import open_version_file

    if not version.is_docx and not version.has_pdf_preview:
        raise ValueError("DOCX comment export is not available for this file.")

    # Estimate total pages from PDF when available for accurate proportional fallback
    total_pages = 1
    pdf_bytes = None
    if version.has_pdf_preview:
        try:
            with open_version_file(version, preview=not version.is_pdf) as pf:
                pdf_bytes = pf.read()
            total_pages = max(1, len(PdfReader(io.BytesIO(pdf_bytes)).pages))
        except Exception:
            total_pages = 1
    if annotations_data:
        total_pages = max(total_pages, max(int(a.get("page_number", 1)) for a in annotations_data))

    if version.is_docx:
        with open_version_file(version, preview=False) as f:
            raw_bytes = f.read()
    else:
        if pdf_bytes is None:
            raise ValueError("No PDF file or preview available for DOCX export.")
        raw_bytes = _build_minimal_docx_from_pdf(pdf_bytes)

    in_zip = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    file_map = {name: in_zip.read(name) for name in in_zip.namelist()}
    in_zip.close()

    doc_root = ET.fromstring(file_map["word/document.xml"])

    # Load or create word/comments.xml
    if "word/comments.xml" in file_map:
        comments_root = ET.fromstring(file_map["word/comments.xml"])
        existing_ids = []
        for c in comments_root.findall(_w("comment")):
            try:
                existing_ids.append(int(c.get(_w("id"), "0")))
            except ValueError:
                pass
        next_id = (max(existing_ids) + 1) if existing_ids else 1
    else:
        comments_root = ET.Element(_w("comments"))
        next_id = 1

    all_paragraphs = list(doc_root.iter(_w("p")))
    non_empty_paragraphs = [p for p in all_paragraphs if _normalize_ws(_paragraph_text(p))]
    target_pool = non_empty_paragraphs or all_paragraphs

    if target_pool and annotations_data:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for ann in annotations_data:
            cid = next_id
            next_id += 1

            selected_text = ann.get("selected_text") or ""
            match_idx = _find_matching_paragraph(target_pool, selected_text)

            if match_idx is None:
                # Proportional paragraph fallback based on page number + vertical position
                rects = ann.get("rects") or []
                norm_y = float(rects[0].get("y", 0.5)) if rects else 0.5
                page_num = max(1, int(ann.get("page_number", 1)))
                frac = max(0.0, min(1.0, ((page_num - 1) + norm_y) / max(1, total_pages)))
                match_idx = min(len(target_pool) - 1, int(round(frac * (len(target_pool) - 1))))

            target_p = target_pool[match_idx]
            hl_color = (
                WORD_HIGHLIGHT_MAP.get(ann.get("color", "yellow"), "yellow")
                if ann.get("annotation_type") != "pin"
                else None
            )
            _attach_word_comment_to_paragraph(
                target_p,
                cid,
                highlight_color=hl_color,
                selected_text=selected_text if ann.get("annotation_type") != "pin" else "",
            )

            author_label = ann.get("author_label") or "Reviewer"
            c_el = ET.SubElement(
                comments_root,
                _w("comment"),
                {
                    _w("id"): str(cid),
                    _w("author"): author_label,
                    _w("date"): now_iso,
                    _w("initials"): _initials_for(author_label),
                },
            )
            for line in _format_comment_lines(ann):
                cp = ET.SubElement(c_el, _w("p"))
                cr = ET.SubElement(cp, _w("r"))
                ct = ET.SubElement(cr, _w("t"))
                ct.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                ct.text = line

        # Update [Content_Types].xml
        ct_root = ET.fromstring(file_map["[Content_Types].xml"])
        has_ct = any(
            el.get("PartName", "").lower() == "/word/comments.xml"
            for el in ct_root.findall(f"{{{CT_NS}}}Override")
        )
        if not has_ct:
            ET.SubElement(
                ct_root,
                f"{{{CT_NS}}}Override",
                {"PartName": "/word/comments.xml", "ContentType": COMMENTS_CONTENT_TYPE},
            )
        file_map["[Content_Types].xml"] = ET.tostring(ct_root, encoding="utf-8", xml_declaration=True)

        # Update word/_rels/document.xml.rels
        rels_path = "word/_rels/document.xml.rels"
        if rels_path in file_map:
            rels_root = ET.fromstring(file_map[rels_path])
        else:
            rels_root = ET.Element(f"{{{REL_NS}}}Relationships")
        has_rel = any(
            el.get("Type") == COMMENTS_REL_TYPE
            for el in rels_root.findall(f"{{{REL_NS}}}Relationship")
        )
        if not has_rel:
            used_rids = {el.get("Id", "") for el in rels_root.findall(f"{{{REL_NS}}}Relationship")}
            rid_num = 1
            while f"rId{rid_num}" in used_rids:
                rid_num += 1
            ET.SubElement(
                rels_root,
                f"{{{REL_NS}}}Relationship",
                {"Id": f"rId{rid_num}", "Type": COMMENTS_REL_TYPE, "Target": "comments.xml"},
            )
        file_map[rels_path] = ET.tostring(rels_root, encoding="utf-8", xml_declaration=True)

        file_map["word/document.xml"] = ET.tostring(doc_root, encoding="utf-8", xml_declaration=True)
        file_map["word/comments.xml"] = ET.tostring(comments_root, encoding="utf-8", xml_declaration=True)

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as out_zip:
        for name, data in file_map.items():
            out_zip.writestr(name, data)
    return out.getvalue()
