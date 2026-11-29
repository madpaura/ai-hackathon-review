"""Lightweight extractor: pypdf / python-docx / python-pptx / openpyxl, with images.

- PPTX: text, tables, speaker notes, pictures (incl. grouped), native charts -> data tables
- DOCX: headings, lists, tables, inline images in reading order
- PDF: text per page, embedded images; pages with almost no text are rendered whole (scanned)
- Images (png/jpg/...): the file itself is the image
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import IMAGE_EXT, ExtractedImage, ExtractError, ExtractResult, guess_mime

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".vtt", ".srt", ".log"}
SUPPORTED = {".pdf", ".docx", ".pptx", ".xlsx", ".doc", ".ppt", ".xls", ".rtf", ".odt", ".odp"} | TEXT_EXT | IMAGE_EXT
SCANNED_PAGE_CHARS = 40


def md_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [[(str(c) if c is not None else "").replace("|", "\\|").replace("\n", " ") for c in r] + [""] * (width - len(r))
            for r in rows]
    return "\n".join(["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width] + ["| " + " | ".join(r) + " |" for r in rows[1:]])


def _pdf(path: Path, res: ExtractResult, render_scanned: bool) -> None:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    out = []
    scanned_pages = []
    for i, page in enumerate(reader.pages, 1):
        txt = (page.extract_text() or "").strip()
        parts = [f"## Page {i}"]
        if txt:
            parts.append(txt)
        if len(txt) < SCANNED_PAGE_CHARS and render_scanned:
            scanned_pages.append(i)
            parts.append(f"[[PAGE:{i}]]")
        else:
            try:
                for img in page.images:
                    parts.append(res.add_image(ExtractedImage(img.data, guess_mime(img.name, img.data),
                                                              f"Page {i}", context=txt[:200])))
            except Exception as e:  # noqa: BLE001 — pypdf raises varied errors on exotic image encodings
                res.notes.append(f"Page {i}: could not read embedded images ({type(e).__name__})")
        out.append("\n\n".join(parts))
    md = "\n\n".join(out)
    if scanned_pages:
        try:
            import pypdfium2 as pdfium
            pdf = pdfium.PdfDocument(str(path))
            for i in scanned_pages:
                pil = pdf[i - 1].render(scale=2).to_pil()
                buf = io.BytesIO()
                pil.convert("RGB").save(buf, "PNG")
                marker = res.add_image(ExtractedImage(buf.getvalue(), "image/png", f"Page {i} (scanned)", "page_render"))
                md = md.replace(f"[[PAGE:{i}]]", marker)
            res.notes.append(f"{len(scanned_pages)} page(s) had no text layer and were rendered for OCR/vision")
        except ImportError:
            md = md.replace("[[PAGE:", "[[SKIPPED-PAGE:")
            res.notes.append("Scanned pages found but pypdfium2 is not installed; they were not analysed")
    if not md.replace("## Page", "").strip() and not res.images:
        raise ExtractError("PDF has no extractable text or images")
    res.markdown = md


def _docx(path: Path, res: ExtractResult) -> None:
    import docx
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    d = docx.Document(str(path))
    out, last_heading = [], ""
    body = d.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            p = Paragraph(child, d)
            t = p.text.strip()
            style = (p.style.name or "").lower() if p.style is not None else ""
            if t:
                if style.startswith("heading") or style == "title":
                    level = "".join(ch for ch in style if ch.isdigit()) or "1"
                    out.append("#" * min(int(level) + 1, 6) + " " + t)
                    last_heading = t
                elif "list" in style:
                    out.append(f"- {t}")
                else:
                    out.append(t)
            for rid in child.xpath(".//a:blip/@r:embed"):
                part = d.part.related_parts.get(rid)
                if part is not None and hasattr(part, "blob"):
                    out.append(res.add_image(ExtractedImage(part.blob, part.content_type, f"Image near “{last_heading or t[:60]}”",
                                                            context=last_heading or t[:200])))
        elif child.tag == qn("w:tbl"):
            tbl = Table(child, d)
            out.append(md_table([[c.text for c in r.cells] for r in tbl.rows]))
    res.markdown = "\n\n".join(x for x in out if x)


def _chart_md(chart) -> str:
    try:
        title = chart.chart_title.text_frame.text if chart.has_title else ""
    except (AttributeError, KeyError):
        title = ""
    rows = []
    try:
        plot = chart.plots[0]
        cats = list(plot.categories)
        series = list(plot.series)
        rows.append(["Category", *[s.name for s in series]])
        for i, c in enumerate(cats):
            rows.append([str(c), *[("" if s.values[i] is None else f"{s.values[i]:g}") for s in series]])
    except (IndexError, AttributeError, KeyError, ValueError):
        return f"_Chart{': ' + title if title else ''} (data not readable)_"
    return f"**Chart{': ' + title if title else ''}** (native chart data)\n\n" + md_table(rows)


def _pptx(path: Path, res: ExtractResult) -> None:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    prs = Presentation(str(path))
    out = []

    def walk(shapes, parts, slide_no, title):
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(shape.shapes, parts, slide_no, title)
                continue
            if shape.has_text_frame and shape.text_frame.text.strip() and shape.text_frame.text.strip() != title:
                for para in shape.text_frame.paragraphs:
                    t = "".join(r.text for r in para.runs).strip()
                    if t:
                        parts.append(("  " * para.level) + f"- {t}")
            if getattr(shape, "has_table", False) and shape.has_table:
                parts.append(md_table([[c.text for c in r.cells] for r in shape.table.rows]))
            if getattr(shape, "has_chart", False) and shape.has_chart:
                parts.append(_chart_md(shape.chart))
            image = None
            try:
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE or hasattr(shape, "image"):
                    image = shape.image
            except (AttributeError, ValueError, KeyError):
                image = None
            if image is not None:
                parts.append(res.add_image(ExtractedImage(image.blob, image.content_type or guess_mime(image.filename, image.blob),
                                                          f"Slide {slide_no}", context=title)))

    for i, slide in enumerate(prs.slides, 1):
        title = ""
        if slide.shapes.title is not None and slide.shapes.title.has_text_frame:
            title = slide.shapes.title.text_frame.text.strip()
        parts = [f"## Slide {i}" + (f": {title}" if title else "")]
        walk(slide.shapes, parts, i, title)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"> Speaker notes: {notes}")
        out.append("\n".join(parts))
    res.markdown = "\n\n".join(out)


def _xlsx(path: Path, res: ExtractResult) -> None:
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True, max_row=200)
                if any(v is not None for v in r)]
        if rows:
            out.append(f"## Sheet: {ws.title}\n\n" + md_table(rows))
    res.markdown = "\n\n".join(out)


def _legacy(path: Path, render_scanned: bool) -> ExtractResult:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise ExtractError(f"{path.suffix} needs LibreOffice for conversion; save as .docx/.pptx/.pdf instead")
    target = {".doc": "docx", ".ppt": "pptx", ".xls": "xlsx", ".rtf": "docx", ".odt": "docx", ".odp": "pptx"}[path.suffix.lower()]
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([soffice, "--headless", "--convert-to", target, "--outdir", tmp, str(path)],
                       check=True, timeout=180, capture_output=True)
        converted = next(Path(tmp).glob(f"*.{target}"), None)
        if not converted:
            raise ExtractError("LibreOffice conversion produced no output")
        res = extract(converted, render_scanned)
        res.extractor = "builtin+libreoffice"
        return res


def extract(path: Path, render_scanned: bool = True) -> ExtractResult:
    ext = path.suffix.lower()
    res = ExtractResult(markdown="", extractor="builtin")
    if ext in TEXT_EXT:
        res.markdown = path.read_text(errors="replace")
    elif ext in IMAGE_EXT:
        data = path.read_bytes()
        res.markdown = f"## Image: {path.name}\n\n" + res.add_image(ExtractedImage(data, guess_mime(path.name, data), path.name))
    elif ext in (".doc", ".ppt", ".xls", ".rtf", ".odt", ".odp"):
        return _legacy(path, render_scanned)
    elif ext == ".pdf":
        _pdf(path, res, render_scanned)
    elif ext == ".docx":
        _docx(path, res)
    elif ext == ".pptx":
        _pptx(path, res)
    elif ext == ".xlsx":
        _xlsx(path, res)
    else:
        raise ExtractError(f"Unsupported file type {ext or '(none)'}")
    return res
