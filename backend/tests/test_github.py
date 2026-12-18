"""GitHub token: stored encrypted, tested against the API, and only ever sent to the GitHub host."""
import base64
import subprocess

import httpx
import pytest

from app.services import code_analysis, github

TOKEN = "ghp_testtoken1234567890"


def _fake_api(monkeypatch, scopes="repo, read:org", repos=("org/private-app",)):
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if req.headers.get("Authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if req.url.path == "/user":
            h = {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4999"}
            if scopes is not None:
                h["x-oauth-scopes"] = scopes
            return httpx.Response(200, json={"login": "octo", "name": "Octo Cat"}, headers=h)
        for full in repos:
            if req.url.path == f"/repos/{full}":
                return httpx.Response(200, json={"full_name": full, "private": True, "default_branch": "main",
                                                 "permissions": {"pull": True}})
        return httpx.Response(404, json={"message": "Not Found"})

    real = httpx.Client
    monkeypatch.setattr(github.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


@pytest.fixture
def saved_token(client, admin_headers):
    r = client.put("/api/settings", json={"github_token": TOKEN, "github_host": "github.com"}, headers=admin_headers)
    assert r.status_code == 200, r.text
    yield
    client.put("/api/settings", json={"github_token": ""}, headers=admin_headers)


def test_token_is_saved_encrypted_and_never_returned(client, admin_headers, saved_token):
    st = client.get("/api/github/status", headers=admin_headers).json()
    assert st == {"host": "github.com", "api_url": "https://api.github.com", "token_set": True}
    assert TOKEN not in client.get("/api/settings", headers=admin_headers).text
    audit = client.get("/api/audit", headers=admin_headers)
    assert TOKEN not in audit.text
    from app.db import SessionLocal
    from app.models import AppSetting
    with SessionLocal() as db:
        assert TOKEN not in str(db.get(AppSetting, "github_token_enc").value)
    client.put("/api/settings", json={"github_token": ""}, headers=admin_headers)
    assert client.get("/api/github/status", headers=admin_headers).json()["token_set"] is False


def test_host_is_normalised_and_validated(client, admin_headers):
    r = client.put("/api/settings", json={"github_host": "https://GitHub.Example.com/"}, headers=admin_headers)
    assert r.json()["github_host"] == "github.example.com"
    assert client.get("/api/github/status", headers=admin_headers).json()["api_url"] == "https://github.example.com/api/v3"
    assert client.put("/api/settings", json={"github_host": "bad host!"}, headers=admin_headers).status_code == 400
    client.put("/api/settings", json={"github_host": "github.com"}, headers=admin_headers)


def test_connection_test_uses_saved_token(client, admin_headers, saved_token, monkeypatch):
    _fake_api(monkeypatch)
    r = client.post("/api/github/test", json={"repo": "https://github.com/org/private-app.git"}, headers=admin_headers).json()
    assert r["ok"] and r["login"] == "octo" and r["token_kind"] == "classic" and r["scopes"] == ["repo", "read:org"]
    assert r["rate_remaining"] == 4999 and r["warnings"] == []
    assert r["repo"] == {"ok": True, "full_name": "org/private-app", "private": True, "default_branch": "main", "can_read": True}
    assert TOKEN not in str(r)


def test_connection_test_reports_problems(client, admin_headers, monkeypatch):
    _fake_api(monkeypatch, scopes="read:user")
    bad = client.post("/api/github/test", json={"token": "ghp_wrong"}, headers=admin_headers).json()
    assert not bad["ok"] and "401" in bad["error"]
    r = client.post("/api/github/test", json={"token": TOKEN, "repo": "org/other"}, headers=admin_headers).json()
    assert not r["ok"] and "not found" in r["error"] and r["login"] == "octo"
    assert any("'repo' scope" in w for w in r["warnings"])
    none = client.post("/api/github/test", json={}, headers=admin_headers).json()
    assert not none["ok"] and "No token" in none["error"]


def test_fine_grained_token_has_no_scopes(client, admin_headers, monkeypatch):
    _fake_api(monkeypatch, scopes=None)
    r = client.post("/api/github/test", json={"token": TOKEN}, headers=admin_headers).json()
    assert r["ok"] and r["token_kind"] == "fine-grained" and r["scopes"] is None and r["warnings"] == []


def test_token_only_goes_to_the_github_host(client, admin_headers, saved_token):
    assert github.http_headers("https://raw.githubusercontent.com/org/r/main/a.zip") == {"Authorization": f"Bearer {TOKEN}"}
    assert github.http_headers("https://example.com/a.zip") == {}
    assert github.http_headers("http://github.com/a.zip") == {}
    url, env = github.git_source_and_env("git@github.com:org/private-app.git")
    assert url == "https://github.com/org/private-app.git"
    n = env["GIT_CONFIG_COUNT"]
    i = int(n) - 1
    assert env[f"GIT_CONFIG_KEY_{i}"] == "http.https://github.com/.extraheader"
    assert env[f"GIT_CONFIG_VALUE_{i}"] == "Authorization: Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert github.git_source_and_env("https://gitlab.com/org/r.git") == ("https://gitlab.com/org/r.git", {})


def test_clone_passes_token_in_env_not_arguments(client, admin_headers, saved_token, monkeypatch, tmp_path):
    calls = []

    def fake_run(args, **kw):
        calls.append((args, kw["env"]))
        (tmp_path / "repo" / "main.py").write_text("print('hi')\n")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(code_analysis.shutil, "which", lambda _: "/usr/bin/git")
    monkeypatch.setattr(code_analysis.subprocess, "run", fake_run)
    code_analysis.acquire("https://github.com/org/private-app", "", tmp_path / "repo")
    args, env = calls[0]
    assert TOKEN not in " ".join(args) and "https://github.com/org/private-app" in args
    assert any(k.startswith("GIT_CONFIG_VALUE_") for k in env)


def test_clone_failure_suggests_a_token(client, admin_headers, monkeypatch, tmp_path):
    def fail(args, **kw):
        raise subprocess.CalledProcessError(128, args, stderr=b"fatal: could not read Username for 'https://github.com'")

    monkeypatch.setattr(code_analysis.shutil, "which", lambda _: "/usr/bin/git")
    monkeypatch.setattr(code_analysis.subprocess, "run", fail)
    with pytest.raises(code_analysis.RepoError, match="Add a GitHub token"):
        code_analysis.acquire("https://github.com/org/private-app", "", tmp_path / "repo")


def test_repo_links_are_checked_with_git_not_downloaded(client, admin_headers, saved_token, monkeypatch):
    from app.models import Attachment
    from app.services import attachments

    def att(src, kind="code"):
        return Attachment(idea_id=1, phase=2, kind=kind, source=src, filename="x")
    for src in ("https://github.example.com/org/repo.git", "https://github.com/org/repo", "git@github.com:org/r.git"):
        assert attachments.is_repo_link(att(src)), src
    for src in ("https://github.com/org/r/archive/refs/heads/main.zip", "https://codeload.github.com/org/r/zip/main",
                "https://files.example.com/code.tar.gz", "upload:abc"):
        assert not attachments.is_repo_link(att(src)), src
    assert not attachments.is_repo_link(att("https://github.com/org/repo", kind="video"))

    calls = []

    def fake_run(args, **kw):
        calls.append((args, kw["env"]))
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr(code_analysis.shutil, "which", lambda _: "/usr/bin/git")
    monkeypatch.setattr(code_analysis.subprocess, "run", fake_run)
    monkeypatch.setattr(attachments, "download", lambda *a, **k: (_ for _ in ()).throw(AssertionError("downloaded")))
    a = att("https://github.com/org/private-app.git")
    attachments.fetch(a)
    assert a.fetch_status == "ok" and not a.stored_path
    args, env = calls[0]
    assert args[:2] == ["git", "ls-remote"] and TOKEN not in " ".join(args)
    assert any(k.startswith("GIT_CONFIG_VALUE_") for k in env)

    def fail(args, **kw):
        raise subprocess.CalledProcessError(128, args, stderr=b"remote: Repository not found.\nfatal: repository not found")
    monkeypatch.setattr(code_analysis.subprocess, "run", fail)
    b = att("https://github.com/org/missing.git")
    attachments.fetch(b)
    assert b.fetch_status == "failed" and "Repository check failed" in b.fetch_error and "token can't read it" in b.fetch_error


def test_deleting_a_repo_link_clears_the_idea_repo_url(client, admin_headers):
    from .test_idea_updates import _shortlisted
    H = admin_headers
    idea, _ = _shortlisted(client, H)
    url = "https://github.com/org/delete-me.git"
    r = client.post(f"/api/ideas/{idea['id']}/final", data={"repo_url": url}, headers=H)
    assert r.status_code == 200, r.text
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    a = next(x for x in d["attachments"] if x["source"] == url)
    assert d["repo_url"] == url and a["repo_link"] and not a["has_file"]
    assert client.delete(f"/api/ideas/{idea['id']}/attachments/{a['id']}", headers=H).status_code == 200
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    assert not d["repo_url"] and all(x["source"] != url for x in d["attachments"])
