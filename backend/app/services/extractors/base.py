"""Common types for document extraction backends."""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

MARKER = "[[IMG:{n}]]"
MARKER_RE = re.compile(r"\[\[IMG:(\d+)\]\]")
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
        ".bmp": "image/bmp", ".tif": "image/tiff", ".tiff": "image/tiff", ".emf": "image/emf", ".wmf": "image/wmf"}


class ExtractError(Exception):
    pass


class BackendUnavailable(ExtractError):
    """Backend not installed / not configured: the chain silently moves on."""


@dataclass
class ExtractedImage:
    data: bytes
    mime: str = "image/png"
    location: str = ""         # "Slide 3", "Page 2", "Figure 4"
    source: str = "embedded"   # embedded | page_render
    context: str = ""          # nearby heading / slide title, given to the vision model


@dataclass
class ExtractResult:
    markdown: str              # contains [[IMG:n]] markers where images sit
    extractor: str
    images: list[ExtractedImage] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add_image(self, img: ExtractedImage) -> str:
        self.images.append(img)
        return MARKER.format(n=len(self.images) - 1)


def guess_mime(name: str, data: bytes = b"") -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"GIF8":
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return MIME.get(Path(name.split("?")[0]).suffix.lower(), "application/octet-stream")


_MD_IMG = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HTML_IMG = re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"'][^>]*>", re.I)


def harvest_markdown_images(md: str, result: ExtractResult, base_dir: Path | None = None) -> str:
    """Replace image references in markdown (data URIs or files under base_dir) with markers."""
    base = base_dir.resolve() if base_dir else None

    def load(src: str) -> tuple[bytes, str] | None:
        if src.startswith("data:"):
            m = re.match(r"data:([\w/+.-]+);base64,(.*)", src, re.S)
            if not m:
                return None
            try:
                return base64.b64decode(m.group(2)), m.group(1)
            except (binascii.Error, ValueError):
                return None
        if base is None or re.match(r"^[a-z]+://", src):
            return None
        p = (base / src).resolve()
        if base not in p.parents or not p.is_file():
            return None
        data = p.read_bytes()
        return data, guess_mime(p.name, data)

    def heading_before(pos: int) -> str:
        heads = re.findall(r"^#{1,4}\s+(.+)$", md[:pos], re.M)
        return heads[-1].strip()[:120] if heads else ""

    def sub(m: re.Match, src_group: int, alt: str = "") -> str:
        got = load(m.group(src_group))
        if not got:
            return m.group(0)
        data, mime = got
        return result.add_image(ExtractedImage(data=data, mime=mime, location=alt or f"Figure {len(result.images) + 1}",
                                               context=heading_before(m.start())))

    md = _MD_IMG.sub(lambda m: sub(m, 2, m.group(1).strip() if m.group(1).strip().lower() not in ("", "image") else ""), md)
    md = _HTML_IMG.sub(lambda m: sub(m, 1), md)
    return md


@dataclass
class NormalizedImage:
    data: bytes
    mime: str
    width: int
    height: int
    sha256: str            # of the original bytes (dedupe of repeated logos)
    skip_reason: str = ""


def normalize(img: ExtractedImage, min_px: int = 80, max_edge: int = 1568) -> NormalizedImage:
    """Validate, filter decorative images, convert to PNG/JPEG and cap resolution for vision models."""
    from PIL import Image, UnidentifiedImageError
    sha = hashlib.sha256(img.data).hexdigest()
    try:
        im = Image.open(io.BytesIO(img.data))
        im.load()
    except (UnidentifiedImageError, OSError, ValueError):
        return NormalizedImage(b"", img.mime, 0, 0, sha, f"unsupported image format ({img.mime})")
    w, h = im.size
    if min(w, h) < min_px or w * h < min_px * min_px * 2:
        return NormalizedImage(b"", img.mime, w, h, sha, f"too small ({w}x{h}, likely icon/logo)")
    if im.mode in ("RGBA", "LA", "P"):
        im = im.convert("RGBA")
        has_alpha = True
    else:
        im = im.convert("RGB")
        has_alpha = False
    extrema = im.convert("L").getextrema()
    if extrema[1] - extrema[0] < 8:
        return NormalizedImage(b"", img.mime, w, h, sha, "blank / single-colour image")
    if max(w, h) > max_edge:
        im.thumbnail((max_edge, max_edge))
    buf = io.BytesIO()
    if has_alpha or img.mime == "image/png":
        im.save(buf, "PNG", optimize=True)
        mime = "image/png"
    else:
        im.save(buf, "JPEG", quality=85)
        mime = "image/jpeg"
    return NormalizedImage(buf.getvalue(), mime, w, h, sha)
