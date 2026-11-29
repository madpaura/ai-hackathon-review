"""HTTP extraction services: docling-serve and a generic markdown-returning endpoint."""
from __future__ import annotations

import base64
from pathlib import Path

import httpx

from .base import BackendUnavailable, ExtractError, ExtractResult, guess_mime, harvest_markdown_images


def _check(url: str) -> tuple[bool, str]:
    if not url:
        return False, "URL not configured"
    try:
        r = httpx.get(url.rstrip("/") + "/health", timeout=5)
        return r.status_code < 500, f"reachable (HTTP {r.status_code})"
    except httpx.HTTPError as e:
        return False, f"unreachable: {e}"


# ---------------- docling-serve ----------------
def docling_serve_available(url: str) -> tuple[bool, str]:
    return _check(url)


def docling_serve_extract(path: Path, url: str, ocr: bool = True, timeout: int = 600) -> ExtractResult:
    if not url:
        raise BackendUnavailable("docling-serve URL not configured")
    data = {"to_formats": "md", "image_export_mode": "embedded", "do_ocr": str(ocr).lower(),
            "include_images": "true"}
    last = None
    with httpx.Client(timeout=timeout) as client:
        for endpoint in ("/v1/convert/file", "/v1alpha/convert/file"):
            with open(path, "rb") as fh:
                try:
                    r = client.post(url.rstrip("/") + endpoint, data=data, files={"files": (path.name, fh)})
                except httpx.HTTPError as e:
                    raise BackendUnavailable(f"docling-serve unreachable: {e}") from e
            if r.status_code == 404:
                last = r
                continue
            if r.status_code >= 400:
                raise ExtractError(f"docling-serve HTTP {r.status_code}: {r.text[:300]}")
            body = r.json()
            md = (body.get("document") or {}).get("md_content") or ""
            if not md:
                raise ExtractError(f"docling-serve returned no markdown (status {body.get('status')})")
            res = ExtractResult(markdown="", extractor="docling_serve")
            res.markdown = harvest_markdown_images(md, res)
            return res
    raise ExtractError(f"docling-serve endpoint not found (HTTP {last.status_code if last else '?'})")


# ---------------- generic HTTP service ----------------
def _find_markdown(obj) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        for k in ("markdown", "md", "md_content", "content", "text"):
            if isinstance(obj.get(k), str) and obj[k].strip():
                return obj[k]
        for v in obj.values():
            if isinstance(v, (dict, list)) and (found := _find_markdown(v)):
                return found
    if isinstance(obj, list):
        return "\n\n".join(filter(None, (_find_markdown(x) for x in obj)))
    return ""


def http_extract(path: Path, url: str, auth_header: str = "", timeout: int = 600) -> ExtractResult:
    """POST the file as multipart 'file'. Accepts text/markdown, or JSON with a markdown field and
    optional images: [{"name": "fig1.png", "data": "<base64>"}] referenced from the markdown."""
    if not url:
        raise BackendUnavailable("custom HTTP extractor URL not configured")
    headers = {"Authorization": auth_header} if auth_header else {}
    try:
        with open(path, "rb") as fh:
            r = httpx.post(url, files={"file": (path.name, fh)}, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise BackendUnavailable(f"extraction service unreachable: {e}") from e
    if r.status_code >= 400:
        raise ExtractError(f"extraction service HTTP {r.status_code}: {r.text[:300]}")
    res = ExtractResult(markdown="", extractor="http")
    if "json" in r.headers.get("content-type", ""):
        body = r.json()
        md = _find_markdown(body)
        images = body.get("images") if isinstance(body, dict) else None
        if isinstance(images, list):
            # inline named images as data URIs so the common harvester places them
            for im in images:
                name, b64 = im.get("name") or im.get("filename"), im.get("data") or im.get("base64")
                if name and b64:
                    raw = base64.b64decode(b64)
                    uri = f"data:{guess_mime(name, raw)};base64,{b64}"
                    if f"]({name})" in md:
                        md = md.replace(f"]({name})", f"]({uri})")
                    else:
                        md += f"\n\n![{name}]({uri})"
    else:
        md = r.text
    if not md.strip():
        raise ExtractError("extraction service returned no markdown")
    res.markdown = harvest_markdown_images(md, res)
    return res


def http_available(url: str) -> tuple[bool, str]:
    return (bool(url), "configured" if url else "URL not configured")


