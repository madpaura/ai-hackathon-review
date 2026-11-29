"""Document -> markdown (+ images) through a configurable chain of extraction backends.

Admin > Extraction sets the order, e.g. ["docling", "builtin"]. Each backend is tried
in turn: not installed / not configured / unsupported type -> next one. `builtin`
is always appended as the final safety net.
"""
from __future__ import annotations

import logging
from pathlib import Path

from .. import settings_store
from .extractors import builtin, cli, docling_backend, remote
from .extractors.base import IMAGE_EXT, BackendUnavailable, ExtractedImage, ExtractError, ExtractResult

log = logging.getLogger(__name__)

BACKENDS = {
    "builtin": "Built-in (pypdf, python-docx, python-pptx), images + scanned-page rendering",
    "docling": "Docling library: layout, tables, OCR, pictures",
    "docling_serve": "docling-serve HTTP service",
    "mineru": "MinerU CLI",
    "command": "Custom command (Marker, internal tools…)",
    "http": "Custom HTTP extraction service",
}
__all__ = ["ExtractError", "ExtractResult", "run", "availability", "docling_available", "BACKENDS"]


def _cfg() -> dict:
    g = settings_store.get
    return {
        "chain": g("extractor_chain") or ["docling", "builtin"],
        "docling_ocr": bool(g("docling_ocr")),
        "docling_serve_url": g("docling_serve_url") or "",
        "mineru_command": g("mineru_command") or "",
        "custom_command": g("custom_command") or "",
        "custom_extensions": g("custom_extensions") or ".pdf,.docx,.pptx",
        "custom_http_url": g("custom_http_url") or "",
        "custom_http_auth": settings_store.get_secret("custom_http_auth"),
        "timeout": int(g("extract_timeout") or 600),
        "render_scanned": bool(g("render_scanned_pages")),
    }


def _custom_ext(cfg: dict) -> set[str]:
    return {e.strip().lower() if e.strip().startswith(".") else "." + e.strip().lower()
            for e in cfg["custom_extensions"].split(",") if e.strip()}


def _supported(name: str, ext: str, cfg: dict) -> bool:
    if name == "builtin":
        return ext in builtin.SUPPORTED
    if name in ("docling", "docling_serve"):
        return ext in docling_backend.SUPPORTED
    if name == "mineru":
        return ext in cli.MINERU_SUPPORTED
    return ext in _custom_ext(cfg)


def _run_one(name: str, path: Path, cfg: dict) -> ExtractResult:
    if name == "builtin":
        return builtin.extract(path, cfg["render_scanned"])
    if name == "docling":
        return docling_backend.extract(path, cfg["docling_ocr"])
    if name == "docling_serve":
        return remote.docling_serve_extract(path, cfg["docling_serve_url"], cfg["docling_ocr"], cfg["timeout"])
    if name == "mineru":
        return cli.run_command(path, cfg["mineru_command"], "mineru", cfg["timeout"])
    if name == "command":
        return cli.run_command(path, cfg["custom_command"], "command", cfg["timeout"])
    if name == "http":
        return remote.http_extract(path, cfg["custom_http_url"], cfg["custom_http_auth"], cfg["timeout"])
    raise BackendUnavailable(f"unknown backend {name}")


def _augment_scanned_pages(path: Path, res: ExtractResult) -> None:
    """Other backends OCR scanned pages into text; also give those pages to the vision model,
    which reads handwriting, stamps, diagrams and layout far better than OCR alone."""
    try:
        import io

        import pypdfium2 as pdfium
        from pypdf import PdfReader
    except ImportError:
        return
    try:
        reader = PdfReader(str(path))
        empty = [i for i, p in enumerate(reader.pages, 1) if len((p.extract_text() or "").strip()) < builtin.SCANNED_PAGE_CHARS]
        if not empty:
            return
        pdf = pdfium.PdfDocument(str(path))
        for i in empty[:20]:
            buf = io.BytesIO()
            pdf[i - 1].render(scale=2).to_pil().convert("RGB").save(buf, "PNG")
            marker = res.add_image(ExtractedImage(buf.getvalue(), "image/png", f"Page {i} (scanned)", "page_render"))
            res.markdown += f"\n\n## Page {i}: scanned image\n\n{marker}"
        res.notes.append(f"{len(empty)} scanned page(s) also sent to the vision model")
    except Exception as e:  # noqa: BLE001 — augmentation is best-effort
        res.notes.append(f"could not render scanned pages: {type(e).__name__}")


def run(path: Path) -> ExtractResult:
    cfg = _cfg()
    ext = path.suffix.lower()
    if ext in IMAGE_EXT and (settings_store.get("image_mode") or "vision") != "off":
        # A picture is best understood by the vision model, not OCR.
        return builtin.extract(path, cfg["render_scanned"])
    chain = [c for c in cfg["chain"] if c in BACKENDS]
    if "builtin" not in chain:
        chain.append("builtin")
    notes: list[str] = []
    errors: list[str] = []
    for name in chain:
        if not _supported(name, ext, cfg):
            continue
        try:
            res = _run_one(name, path, cfg)
        except BackendUnavailable as e:
            notes.append(f"{name} skipped: {e}")
            continue
        except ExtractError as e:
            errors.append(f"{name}: {e}")
            log.warning("extractor %s failed on %s: %s", name, path.name, e)
            continue
        except Exception as e:  # noqa: BLE001 — a broken backend must not stop the chain
            errors.append(f"{name}: {type(e).__name__}: {e}")
            log.exception("extractor %s crashed on %s", name, path.name)
            continue
        res.notes = notes + [f"fell back after {err}" for err in errors] + res.notes
        if ext == ".pdf" and name != "builtin" and cfg["render_scanned"] \
                and (settings_store.get("image_mode") or "vision") != "off":
            _augment_scanned_pages(path, res)
        return res
    raise ExtractError("; ".join(errors) or f"No extractor supports {ext or 'this file type'}")


def availability() -> dict[str, dict]:
    cfg = _cfg()
    out = {"builtin": {"ok": True, "detail": "always available"}}
    ok, d = docling_backend.available()
    out["docling"] = {"ok": ok, "detail": d}
    ok, d = remote.docling_serve_available(cfg["docling_serve_url"])
    out["docling_serve"] = {"ok": ok, "detail": d}
    ok, d = cli.command_available(cfg["mineru_command"])
    out["mineru"] = {"ok": ok, "detail": d}
    ok, d = cli.command_available(cfg["custom_command"])
    out["command"] = {"ok": ok, "detail": d}
    ok, d = remote.http_available(cfg["custom_http_url"])
    out["http"] = {"ok": ok, "detail": d}
    for k in out:
        out[k]["label"] = BACKENDS[k]
        out[k]["in_chain"] = k in cfg["chain"]
    return out


def docling_available() -> bool:
    return docling_backend.available()[0]
