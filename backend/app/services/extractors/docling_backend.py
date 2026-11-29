"""Docling (local library): layout analysis, tables, OCR and picture extraction."""
from __future__ import annotations

import io
import threading
from pathlib import Path

from .base import BackendUnavailable, ExtractedImage, ExtractError, ExtractResult

SUPPORTED = {".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".md", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
PLACEHOLDER = "<!-- image -->"
_lock = threading.Lock()
_converters: dict[bool, object] = {}


def available() -> tuple[bool, str]:
    try:
        import docling  # noqa: F401
        from importlib.metadata import version
        return True, f"docling {version('docling')}"
    except ImportError:
        return False, "not installed (pip install -r backend/requirements-docling.txt)"


def _converter(ocr: bool):
    if ocr not in _converters:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        opts = PdfPipelineOptions()
        opts.do_ocr = ocr
        opts.do_table_structure = True
        opts.generate_picture_images = True
        opts.images_scale = 2.0
        _converters[ocr] = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    return _converters[ocr]


def extract(path: Path, ocr: bool = True) -> ExtractResult:
    ok, why = available()
    if not ok:
        raise BackendUnavailable(f"docling {why}")
    with _lock:  # models are heavy; one conversion at a time
        try:
            doc = _converter(ocr).convert(str(path)).document
        except Exception as e:  # noqa: BLE001 — docling raises many error types
            raise ExtractError(f"docling failed: {type(e).__name__}: {e}") from e
    res = ExtractResult(markdown="", extractor="docling")
    md = doc.export_to_markdown(image_placeholder=PLACEHOLDER)
    pics = []
    for pic in getattr(doc, "pictures", []) or []:
        try:
            pil = pic.get_image(doc)
        except Exception:  # noqa: BLE001
            pil = None
        if pil is None:
            pics.append(None)
            continue
        buf = io.BytesIO()
        pil.convert("RGB").save(buf, "PNG")
        page = pic.prov[0].page_no if getattr(pic, "prov", None) else None
        caption = ""
        try:
            caption = pic.caption_text(doc) or ""
        except Exception:  # noqa: BLE001
            pass
        pics.append(ExtractedImage(buf.getvalue(), "image/png", f"Page {page}" if page else "Figure", context=caption))
    # Pictures are exported in reading order: replace placeholders one by one.
    parts = md.split(PLACEHOLDER)
    out = [parts[0]]
    for i, tail in enumerate(parts[1:]):
        img = pics[i] if i < len(pics) else None
        out.append(res.add_image(img) if img else "")
        out.append(tail)
    for img in pics[len(parts) - 1:]:
        if img:
            out.append("\n\n" + res.add_image(img))
    res.markdown = "".join(out)
    if not res.markdown.strip():
        raise ExtractError("docling produced no content")
    # Give each image the heading it sits under (helps the vision model infer intent).
    import re
    from .base import MARKER_RE
    slides = path.suffix.lower() in (".pptx", ".ppt", ".odp")
    for m in MARKER_RE.finditer(res.markdown):
        img = res.images[int(m.group(1))]
        heads = re.findall(r"^#{1,4}\s+(.+)$", res.markdown[:m.start()], re.M)
        if heads and not img.context:
            img.context = heads[-1].strip()[:200]
        if slides and img.location.startswith("Page "):
            img.location = img.location.replace("Page ", "Slide ", 1)
    return res
