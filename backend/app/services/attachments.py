"""Resolve attachment references (local/shared paths or URLs) into stored files."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx

from ..config import get_settings
from ..models import Attachment

SAFE = re.compile(r"[^A-Za-z0-9._\-]+")


class FetchError(Exception):
    pass


def safe_name(name: str) -> str:
    name = SAFE.sub("_", name).strip("._") or "file"
    return name[-150:]


def idea_dir(idea_id: int) -> Path:
    d = get_settings().files_dir / str(idea_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_url(src: str) -> bool:
    return src.lower().startswith(("http://", "https://"))


def resolve_local(src: str) -> Path:
    """Resolve a local path, which must live under an allow-listed root.

    Relative paths (or bare filenames) are tried against each root.
    """
    roots = get_settings().attachment_root_list
    if not roots:
        raise FetchError("Local paths are disabled: set HRS_ATTACHMENT_ROOTS to the folder(s) holding attachments")
    raw = Path(src.replace("\\", "/")).expanduser()
    candidates = [raw] if raw.is_absolute() else [r / raw for r in roots]
    for c in candidates:
        try:
            p = c.resolve(strict=True)
        except (FileNotFoundError, OSError):
            continue
        if not any(p == r or r in p.parents for r in roots):
            raise FetchError(f"Path {src} is outside the allowed attachment roots")
        if not p.is_file():
            raise FetchError(f"{src} is not a file")
        return p
    if not raw.is_absolute() and len(raw.parts) == 1:
        # Bare filename: spreadsheets often list just the name; search sub-folders of each root.
        for r in roots:
            for i, hit in enumerate(r.rglob(raw.name)):
                if hit.is_file() and not hit.is_symlink():
                    return hit.resolve()
                if i > 50:
                    break
    raise FetchError(f"File not found under attachment roots: {src}")


def _auth_header(host: str, url: str = "") -> dict:
    from . import github
    if url and (gh := github.http_headers(url)):
        return gh
    try:
        table = json.loads(get_settings().url_auth_headers or "{}")
    except json.JSONDecodeError:
        table = {}
    for h, v in table.items():
        if host == h or host.endswith("." + h):
            return {"Authorization": v}
    return {}


def _filename_from_response(resp: httpx.Response, url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
    if m:
        return unquote(m.group(1))
    return unquote(Path(urlparse(url).path).name) or "download"


def download(url: str, dest_dir: Path, prefix: str) -> tuple[Path, str]:
    cap = get_settings().max_download_mb * 1024 * 1024
    host = urlparse(url).hostname or ""
    with httpx.Client(follow_redirects=True, timeout=120, headers=_auth_header(host, url)) as client:
        with client.stream("GET", url) as resp:
            if resp.status_code in (401, 403):
                raise FetchError(f"HTTP {resp.status_code}: access denied. Configure HRS_URL_AUTH_HEADERS for {host} "
                                 "or upload the file manually")
            if resp.status_code >= 400:
                raise FetchError(f"HTTP {resp.status_code} fetching {url}")
            ctype = resp.headers.get("content-type", "")
            name = _filename_from_response(resp, url)
            if "text/html" in ctype and not name.lower().endswith((".html", ".htm")):
                raise FetchError("URL returned an HTML page (likely a login or viewer page), not the file. "
                                 "Use a direct-download link or upload manually")
            path = dest_dir / f"{prefix}_{safe_name(name)}"
            size = 0
            with open(path, "wb") as fh:
                for chunk in resp.iter_bytes(1 << 16):
                    size += len(chunk)
                    if size > cap:
                        fh.close()
                        path.unlink(missing_ok=True)
                        raise FetchError(f"File exceeds {get_settings().max_download_mb} MB limit")
                    fh.write(chunk)
    return path, name


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ARCHIVE_EXT = (".zip", ".tar.gz", ".tgz", ".tar", ".tar.bz2", ".tar.xz")
DOWNLOAD_HOSTS = ("codeload.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com")


def is_repo_link(att: Attachment) -> bool:
    """A code attachment pointing at a git repository (cloned in the final round, never downloaded as a file)."""
    s = (att.source or "").strip()
    if att.kind != "code" or att.stored_path or s.startswith("upload:"):
        return False
    if s.startswith(("git@", "ssh://")):
        return True
    if not s.startswith(("http://", "https://")):
        return False
    u = urlparse(s)
    path = u.path.lower()
    return not ((u.hostname or "").lower() in DOWNLOAD_HOSTS or path.endswith(ARCHIVE_EXT)
                or any(p in path for p in ("/archive/", "/zipball/", "/tarball/", "/raw/")))


def fetch(att: Attachment) -> None:
    """Populate stored_path for an attachment. Updates status fields in place (caller commits).
    A repository link is not downloaded: it is checked with git (using the GitHub token) and cloned when evaluated."""
    if att.fetch_status == "ok" and att.stored_path and Path(att.stored_path).exists():
        return
    if is_repo_link(att):
        if att.fetch_status == "ok":
            return
        from .code_analysis import RepoError, check_repo
        try:
            check_repo(att.source)
            att.fetch_status, att.fetch_error = "ok", ""
        except RepoError as e:
            att.fetch_status, att.fetch_error = "failed", str(e)
        return
    dest = idea_dir(att.idea_id)
    try:
        if att.source.startswith("upload:"):
            raise FetchError("Uploaded file is missing from storage")
        if is_url(att.source):
            path, name = download(att.source, dest, f"a{att.id}")
        else:
            src = resolve_local(att.source)
            cap = get_settings().max_download_mb * 1024 * 1024
            if src.stat().st_size > cap:
                raise FetchError(f"File exceeds {get_settings().max_download_mb} MB limit")
            path = dest / f"a{att.id}_{safe_name(src.name)}"
            shutil.copy2(src, path)
            name = src.name
        att.stored_path = str(path)
        att.filename = att.filename or name
        if not Path(att.filename).suffix and Path(name).suffix:
            att.filename = name
        att.size_bytes = path.stat().st_size
        att.sha256 = sha256(path)
        att.fetch_status, att.fetch_error = "ok", ""
    except FetchError as e:
        att.fetch_status, att.fetch_error = "failed", str(e)
    except (httpx.HTTPError, OSError) as e:
        att.fetch_status, att.fetch_error = "failed", f"{type(e).__name__}: {e}"


def store_upload(att: Attachment, data: bytes, filename: str) -> None:
    dest = idea_dir(att.idea_id)
    path = dest / f"a{att.id}_{safe_name(filename)}"
    path.write_bytes(data)
    att.stored_path, att.filename = str(path), filename
    att.size_bytes, att.sha256 = len(data), hashlib.sha256(data).hexdigest()
    att.fetch_status, att.fetch_error = "ok", ""
    att.extract_status, att.extracted_md, att.wiki_md, att.wiki_hash = "pending", "", "", ""
