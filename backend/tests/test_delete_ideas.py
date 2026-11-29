"""Removing imported ideas for development iterations: guard flag, confirmation, cascades, files, backup."""
from pathlib import Path

import pytest

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def _import(client, H):
    with open(SAMPLES / "ideas.xlsx", "rb") as fh:
        p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
    return client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                       headers=H).json()


def _wait_jobs(client, H, timeout=60):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if not any(j["status"] in ("queued", "running", "cancelling") for j in client.get("/api/jobs", headers=H).json()):
            return
        time.sleep(0.3)
    raise AssertionError("background jobs did not finish")


@pytest.fixture
def allow_delete():
    from app.config import get_settings
    s = get_settings()
    old = s.allow_idea_delete
    s.allow_idea_delete = True
    yield
    s.allow_idea_delete = old


def test_delete_guard_is_off_by_default(client, admin_headers):
    st = client.get("/api/data/status", headers=admin_headers).json()
    assert st["delete_allowed"] is False
    r = client.post("/api/ideas/delete-all", json={"confirm": "DELETE ALL IDEAS"}, headers=admin_headers)
    assert r.status_code == 403 and "HRS_ALLOW_IDEA_DELETE" in r.json()["detail"]


def test_delete_ideas_flow(client, admin_headers, allow_delete):
    from app.config import get_settings
    from app.db import SessionLocal
    from app.models import Attachment, ImageAsset, Job, Notification, Review, SubmissionLink
    from app.services import jobs
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        _import(client, H)
        jobs.run_inline("phase1_process", {})
    ideas = client.get("/api/ideas", headers=H).json()
    n0 = len(ideas)
    victim = next(i for i in ideas if i["project_id"] == "HACK-1001")  # has docs + images
    vid = victim["id"]

    # give the victim linked records of every kind
    crit = [c["key"] for c in client.get(f"/api/ideas/{vid}", headers=H).json()["criteria"]["1"]]
    client.put(f"/api/ideas/{vid}/reviews/me", json={"scores": {k: 7 for k in crit}, "submit": True, "recommendation": "ACCEPT"}, headers=H)
    client.post(f"/api/ideas/{vid}/comments", json={"body": "note"}, headers=H)
    client.put("/api/email/config", json={"enabled": True, "address_pattern": "{employee_id}@example.com"}, headers=H)
    if client.get(f"/api/ideas/{vid}", headers=H).json()["status"] not in ("SHORTLISTED",):
        client.post(f"/api/ideas/{vid}/transition", json={"to": "SHORTLISTED", "reason": "x"}, headers=H)
    client.get(f"/api/final-round/links/{vid}", headers=H)
    client.put("/api/email/config", json={"enabled": False}, headers=H)
    files_dir = get_settings().files_dir / str(vid)
    with SessionLocal() as db:
        assert db.query(Attachment).filter_by(idea_id=vid).count() > 0 and db.query(ImageAsset).filter_by(idea_id=vid).count() > 0
        assert db.query(Notification).filter_by(idea_id=vid).count() > 0 and db.query(SubmissionLink).filter_by(idea_id=vid).count() == 1
    assert files_dir.is_dir()

    # reviewers can't; wrong confirmation is refused; running jobs block deletion
    client.post("/api/users", json={"username": "del_rev", "password": "secret123", "role": "reviewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": "del_rev", "password": "secret123"}).json()["access_token"]
    assert client.post("/api/ideas/delete", json={"ids": [vid], "confirm": "DELETE 1"},
                       headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    assert client.post("/api/ideas/delete", json={"ids": [vid], "confirm": "DELETE 2"}, headers=H).status_code == 400
    with SessionLocal() as db:
        j = Job(kind="analytics", status="running")
        db.add(j)
        db.commit()
        jid = j.id
    assert client.post("/api/ideas/delete", json={"ids": [vid], "confirm": "DELETE 1"}, headers=H).status_code == 409
    with SessionLocal() as db:
        db.get(Job, jid).status = "done"
        db.commit()

    # ---- delete selected ----
    r = client.post("/api/ideas/delete", json={"ids": [vid], "confirm": "DELETE 1"}, headers=H).json()
    assert r["deleted"] == 1 and r["remaining"] == n0 - 1 and r.get("analytics_job")
    assert r["backup"] and Path(r["backup"]).exists() and Path(r["backup"]).stat().st_size > 0
    assert client.get(f"/api/ideas/{vid}", headers=H).status_code == 404
    with SessionLocal() as db:
        for model in (Attachment, ImageAsset, Notification, SubmissionLink, Review):
            assert db.query(model).filter_by(idea_id=vid).count() == 0, model.__name__
    assert not files_dir.exists()
    audit = client.get("/api/audit", headers=H).json()
    assert any(e["action"] == "ideas.delete" and "HACK-1001" in str(e["details"]) for e in audit)

    # ---- delete one import's ideas, then re-import (the point: iterate) ----
    _wait_jobs(client, H)  # the re-rank started by the previous deletion
    imports = client.get("/api/imports", headers=H).json()
    latest = imports[0]
    assert latest["ideas_now"] == n0 - 1
    bad = client.post(f"/api/imports/{latest['id']}/delete", json={"confirm": "DELETE 1"}, headers=H)
    assert bad.status_code == 400 and f"DELETE {n0 - 1}" in bad.json()["detail"]
    r = client.post(f"/api/imports/{latest['id']}/delete", json={"confirm": f"DELETE {n0 - 1}"}, headers=H).json()
    assert r["deleted"] == n0 - 1 and r["remaining"] == 0
    assert all(b["id"] != latest["id"] for b in client.get("/api/imports", headers=H).json())
    assert _import(client, H)["created"] == 24

    # ---- delete all: ideas and import history gone, configuration kept ----
    _wait_jobs(client, H)
    users_before = len(client.get("/api/users", headers=H).json())
    r = client.post("/api/ideas/delete-all", json={"confirm": "DELETE ALL IDEAS"}, headers=H).json()
    assert r["deleted"] == 24 and r["remaining"] == 0
    assert client.get("/api/ideas", headers=H).json() == [] and client.get("/api/imports", headers=H).json() == []
    assert len(client.get("/api/users", headers=H).json()) == users_before
    assert client.get("/api/prompts", headers=H).json() and client.get("/api/rubric/1", headers=H).json()
