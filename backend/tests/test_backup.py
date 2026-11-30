"""Backup & restore."""
import io
import json
import tarfile
import time
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db import SessionLocal
from app.models import Attachment, AuditEvent, Idea
from app.services import backup, cleanup, jobs

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def _wait(client, H, jid=None, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        js = client.get("/api/jobs", headers=H).json()
        if not any(j["status"] in ("queued", "running", "cancelling") for j in js):
            return next((j for j in js if j["id"] == jid), None) if jid else None
        time.sleep(0.2)
    raise AssertionError("jobs did not finish")


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
        assert jobs.run_inline("phase1_process", {"steps": ["fetch", "extract", "score"]}).status == "done"
    return client.get("/api/ideas", headers=H).json()


def _make(client, H, include_files=True, label=""):
    r = client.post("/api/backups", json={"include_files": include_files, "label": label}, headers=H)
    assert r.status_code == 200, r.text
    j = _wait(client, H, r.json()["job_id"])
    assert j["status"] == "done", j
    return j["result"]["backup"]


def test_backup_and_restore_round_trip(client, admin_headers, ideas):
    H = admin_headers
    name = _make(client, H, label="Before edits")
    listing = {b["name"]: b for b in client.get("/api/backups", headers=H).json()["backups"]}
    b = listing[name]
    assert b["kind"] == "manual" and b["include_files"] and b["same_key"] and b["valid"]
    assert b["counts"]["ideas"] == len(ideas) and "before-edits" in name

    # damage: rename an idea, wipe a stored file, add a stray file
    iid = ideas[0]["id"]
    with SessionLocal() as db:
        idea = db.get(Idea, iid)
        old_ps = idea.problem_statement
        idea.problem_statement = "CHANGED AFTER BACKUP"
        att = db.scalars(select(Attachment).where(Attachment.idea_id == iid, Attachment.fetch_status == "ok")).first()
        stored = Path(att.stored_path)
        db.commit()
    original = stored.read_bytes()
    stored.write_bytes(b"corrupted")
    stray = get_settings().files_dir / "stray.txt"
    stray.write_text("not in backup")

    # guards
    assert client.post(f"/api/backups/{name}/restore", json={"confirm": "yes"}, headers=H).status_code == 400
    assert client.post("/api/backups/nope.tar.gz/restore", json={"confirm": "RESTORE"}, headers=H).status_code == 400
    client.post("/api/users", json={"username": "bkrev", "password": "secret123", "role": "reviewer"}, headers=H)
    R = {"Authorization": "Bearer " + client.post("/api/auth/login", data={"username": "bkrev", "password": "secret123"}).json()["access_token"]}
    for call in (lambda: client.get("/api/backups", headers=R), lambda: client.post("/api/backups", json={}, headers=R),
                 lambda: client.post(f"/api/backups/{name}/restore", json={"confirm": "RESTORE"}, headers=R),
                 lambda: client.delete(f"/api/backups/{name}", headers=R)):
        assert call().status_code == 403

    r = client.post(f"/api/backups/{name}/restore", json={"confirm": "RESTORE"}, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["files"] and out["same_key"] and out["counts"]["ideas"] == len(ideas)
    assert out["safety_backup"].startswith("hackathon-") and "before-restore" in out["safety_backup"]

    with SessionLocal() as db:
        assert db.get(Idea, iid).problem_statement == old_ps
        ev = db.scalars(select(AuditEvent).where(AuditEvent.action == "backup.restore")).all()[-1]
        assert ev.target == name
    assert stored.read_bytes() == original and not stray.exists()
    # the app keeps working on the restored database, and the bkrev user (created after the backup) is gone
    assert client.get("/api/ideas", headers=H).status_code == 200
    assert client.post("/api/auth/login", data={"username": "bkrev", "password": "secret123"}).status_code == 401

    # the safety backup holds the pre-restore state and is itself restorable
    safety = {b["name"]: b for b in client.get("/api/backups", headers=H).json()["backups"]}[out["safety_backup"]]
    assert safety["kind"] == "before-restore" and safety["valid"]


def test_restore_blocked_while_jobs_run(client, admin_headers, ideas):
    H = admin_headers
    name = _make(client, H, include_files=False)
    assert name.endswith("-db.tar.gz")
    from app.models import Job
    with SessionLocal() as db:
        j = Job(kind="analytics", status="running", created_by="t")
        db.add(j)
        db.commit()
        jid = j.id
    assert client.post(f"/api/backups/{name}/restore", json={"confirm": "RESTORE"}, headers=H).status_code == 409
    with SessionLocal() as db:
        db.get(Job, jid).status = "done"
        db.commit()


def test_download_upload_and_bad_archives(client, admin_headers, ideas, tmp_path):
    H = admin_headers
    name = _make(client, H, include_files=False, label="ship")
    data = client.get(f"/api/backups/{name}/download", headers=H).content
    assert data[:2] == b"\x1f\x8b"
    url = client.post(f"/api/backups/{name}/ticket", headers=H).json()["url"]
    assert client.get(url).content == data  # no auth header needed with a ticket
    assert client.get(url).status_code == 404  # one-time
    up = client.post("/api/backups/upload", files={"file": ("from-other-server.tar.gz", data)}, headers=H)
    assert up.status_code == 200, up.text
    assert up.json()["name"] == "from-other-server.tar.gz" and up.json()["counts"]["ideas"] == len(ideas)

    assert client.post("/api/backups/upload", files={"file": ("x.tar.gz", b"garbage")}, headers=H).status_code == 400
    assert client.post("/api/backups/upload", files={"file": ("x.zip", b"PK")}, headers=H).status_code == 400
    # an archive trying to write outside the data folder is refused
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for n, payload in (("manifest.json", b"{}"), ("hackathon.db", b""), ("../evil.txt", b"x")):
            ti = tarfile.TarInfo(n)
            ti.size = len(payload)
            t.addfile(ti, io.BytesIO(payload))
    r = client.post("/api/backups/upload", files={"file": ("evil.tar.gz", buf.getvalue())}, headers=H)
    assert r.status_code == 400 and "Unsafe" in r.json()["detail"]

    assert client.delete("/api/backups/from-other-server.tar.gz", headers=H).status_code == 200
    assert client.delete("/api/backups/from-other-server.tar.gz", headers=H).status_code == 404
    assert client.get("/api/backups/..%2Fhackathon.db/download", headers=H).status_code in (400, 404)


def test_old_db_snapshot_restore_and_path_rewrite(client, admin_headers, ideas):
    H = admin_headers
    snap = Path(cleanup.backup_database("test"))
    listing = {b["name"]: b for b in client.get("/api/backups", headers=H).json()["backups"]}
    assert listing[snap.name]["kind"] == "before-test" and not listing[snap.name]["include_files"]
    r = client.post(f"/api/backups/{snap.name}/restore", json={"confirm": "RESTORE"}, headers=H)
    assert r.status_code == 200 and r.json()["files"] is False

    # a backup made on a server whose data folder was elsewhere: stored paths are re-pointed here
    with SessionLocal() as db:
        a = db.scalars(select(Attachment).where(Attachment.stored_path != "")).first()
        rel = Path(a.stored_path).relative_to(get_settings().data_dir)
        a.stored_path = f"/srv/old-place/data/{rel}"
        aid = a.id
        db.commit()
    n = backup._rewrite_paths({"data_dir": "/srv/old-place/data", "data_dir_abs": "/srv/old-place/data"})
    assert n >= 1
    with SessionLocal() as db:
        assert db.get(Attachment, aid).stored_path == f"{get_settings().data_dir}/{rel}"


def test_schedule_and_pruning(client, admin_headers, ideas, monkeypatch):
    H = admin_headers
    r = client.put("/api/backups/schedule", json={"hours": 12, "keep": 2, "include_files": False}, headers=H)
    assert r.status_code == 200 and r.json() == {"hours": 12.0, "keep": 2, "include_files": False}
    for _ in range(3):
        backup.create(include_files=False, kind="auto")
        time.sleep(1.1)  # names carry a seconds timestamp
    gone = backup.prune()
    autos = [b for b in backup.list_backups() if b["kind"] == "auto"]
    assert len(gone) >= 1 and len(autos) == 2
    assert backup._due() is False
    client.put("/api/backups/schedule", json={"hours": 0, "keep": 7, "include_files": True}, headers=H)
    assert backup._due() is False
    manifest = json.loads(tarfile.open(backup.backup_dir() / autos[0]["name"]).extractfile("manifest.json").read())
    assert manifest["kind"] == "auto" and manifest["include_files"] is False
