"""GitHub access token (Admin > Settings): lets the app clone private repositories and download files from GitHub.

The token is stored encrypted (settings_store secret `github_token`) and is only ever sent to the configured
GitHub host: github.com (plus its raw/codeload/api hosts) or a GitHub Enterprise Server host such as
github.example.com. Git gets it through GIT_CONFIG_* environment variables scoped to that host, so it never
appears on a command line, in a clone URL, in .git/config or in error messages.
"""
from __future__ import annotations

import base64
import os
import re
from urllib.parse import quote, urlparse

import httpx
from sqlalchemy.orm import Session

from .. import settings_store

DEFAULT_HOST = "github.com"
GITHUB_COM_HOSTS = {"github.com", "www.github.com", "api.github.com", "raw.githubusercontent.com", "codeload.github.com"}
_SCP = re.compile(r"^git@([^:/]+):(.+)$")              # git@github.com:org/repo.git
_SSH = re.compile(r"^ssh://git@([^/:]+)(?::\d+)?/(.+)$")  # ssh://git@github.com/org/repo.git


def normalize_host(value: str | None) -> str:
    h = (value or "").strip().lower()
    h = re.sub(r"^[a-z]+://", "", h).split("/")[0]
    return h or DEFAULT_HOST


def host(db: Session | None = None) -> str:
    return normalize_host(settings_store.get("github_host", db))


def api_base(h: str) -> str:
    return "https://api.github.com" if h == DEFAULT_HOST else f"https://{h}/api/v3"


def token(db: Session | None = None) -> str:
    return (settings_store.get_secret("github_token", db) or "").strip()


def matches(url_host: str, h: str) -> bool:
    url_host = (url_host or "").lower()
    if h == DEFAULT_HOST:
        return url_host in GITHUB_COM_HOSTS
    return url_host == h or url_host.endswith("." + h)


def is_github_url(url: str, db: Session | None = None) -> bool:
    url = to_https(url, db)
    return url.startswith("https://") and matches(urlparse(url).hostname or "", host(db))


def to_https(url: str, db: Session | None = None) -> str:
    """git@host:org/repo -> https://host/org/repo, so an SSH-style link to GitHub can use the token."""
    m = _SCP.match(url) or _SSH.match(url)
    if m and matches(m.group(1), host(db)):
        return f"https://{m.group(1)}/{m.group(2)}"
    return url


def http_headers(url: str, db: Session | None = None) -> dict:
    """Authorization for a download from the GitHub host (empty for any other host or without a token)."""
    tok = token(db)
    if not tok or not url.startswith("https://") or not matches(urlparse(url).hostname or "", host(db)):
        return {}
    return {"Authorization": f"Bearer {tok}"}


def git_source_and_env(url: str, db: Session | None = None) -> tuple[str, dict]:
    """The URL to clone and extra environment for git: the token as an HTTP header scoped to the GitHub host."""
    tok = token(db)
    if not tok:
        return url, {}
    url = to_https(url, db)
    u = urlparse(url)
    if u.scheme != "https" or not matches(u.hostname or "", host(db)):
        return url, {}
    basic = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
    n = int(os.environ.get("GIT_CONFIG_COUNT", "0") or 0)
    return url, {"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": f"http.https://{u.hostname}/.extraheader",
                 f"GIT_CONFIG_VALUE_{n}": f"Authorization: Basic {basic}"}


def parse_repo(value: str, h: str) -> tuple[str, str] | None:
    """'org/repo', 'https://github.com/org/repo(.git)(/tree/...)' or 'git@github.com:org/repo.git' -> (org, repo)."""
    v = (value or "").strip()
    m = _SCP.match(v) or _SSH.match(v)
    path = m.group(2) if m else (urlparse(v).path if re.match(r"^https?://", v) else v)
    parts = [p for p in path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None
    return parts[0], re.sub(r"\.git$", "", parts[1])


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def _error(r: httpx.Response) -> str:
    try:
        return str(r.json().get("message") or "")
    except ValueError:
        return r.text[:200]


def test(tok: str, h: str, repo: str = "") -> dict:
    """Check a token against the GitHub API: who it belongs to, its scopes and rate limit, and (optionally)
    whether it can read a given repository. Never returns the token."""
    tok = (tok or "").strip()
    if not tok:
        return {"ok": False, "error": "No token entered or saved."}
    base = api_base(h)
    headers = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hackathon-review-app"}
    try:
        with httpx.Client(timeout=15, headers=headers) as c:
            r = c.get(f"{base}/user")
            if r.status_code == 401:
                return {"ok": False, "api_url": base, "error": "GitHub rejected the token (401 Bad credentials). "
                        "Check it was copied in full and has not expired or been revoked."}
            if r.status_code == 403:
                return {"ok": False, "api_url": base, "error": f"GitHub refused the request (403): {_error(r)}"}
            if r.status_code == 404 and h != DEFAULT_HOST:
                return {"ok": False, "api_url": base, "error": f"No GitHub API at {base}. Check the host name."}
            if r.status_code >= 400:
                return {"ok": False, "api_url": base, "error": f"HTTP {r.status_code}: {_error(r)}"}
            u = r.json()
            scopes = r.headers.get("x-oauth-scopes")
            out: dict = {
                "ok": True, "api_url": base, "login": u.get("login", ""), "name": u.get("name") or "",
                "token_kind": "classic" if scopes is not None else "fine-grained",
                "scopes": [s.strip() for s in scopes.split(",") if s.strip()] if scopes is not None else None,
                "expires": r.headers.get("github-authentication-token-expiration") or "",
                "rate_limit": _int(r.headers.get("x-ratelimit-limit")),
                "rate_remaining": _int(r.headers.get("x-ratelimit-remaining")),
                "warnings": [],
            }
            if scopes is not None and "repo" not in out["scopes"]:
                out["warnings"].append("This classic token has no 'repo' scope, so it can only read public repositories.")
            if repo.strip():
                out["repo"] = _check_repo(c, base, h, repo)
                if not out["repo"]["ok"]:
                    out["ok"] = False
                    out["error"] = out["repo"]["error"]
            return out
    except httpx.ConnectError as e:
        return {"ok": False, "api_url": base, "error": f"Can't reach {base}: {e}. Check the host, proxy (HTTPS_PROXY) "
                "and that the server trusts the certificate (SSL_CERT_FILE)."}
    except httpx.HTTPError as e:
        return {"ok": False, "api_url": base, "error": f"Request to {base} failed: {e}"}


def _check_repo(c: httpx.Client, base: str, h: str, repo: str) -> dict:
    parsed = parse_repo(repo, h)
    if not parsed:
        return {"ok": False, "error": "Enter the repository as org/repo or its full URL."}
    owner, name = parsed
    r = c.get(f"{base}/repos/{quote(owner)}/{quote(name)}")
    if r.status_code == 404:
        return {"ok": False, "full_name": f"{owner}/{name}", "error": f"{owner}/{name} was not found, or this token can't see it. "
                "A fine-grained token must be given access to the repository (or all of the owner's repositories); "
                "an organisation that uses SAML SSO must also authorise the token."}
    if r.status_code >= 400:
        return {"ok": False, "full_name": f"{owner}/{name}", "error": f"HTTP {r.status_code} reading {owner}/{name}: {_error(r)}"}
    d = r.json()
    return {"ok": True, "full_name": d.get("full_name", f"{owner}/{name}"), "private": bool(d.get("private")),
            "default_branch": d.get("default_branch", ""), "can_read": bool((d.get("permissions") or {}).get("pull", True))}
