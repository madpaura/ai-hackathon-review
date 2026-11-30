"""Cancelling running and queued background jobs."""
import time

from app.services import jobs, phase1


def _wait(client, H, jid, statuses, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}", headers=H).json()
        if j["status"] in statuses:
            return j
        time.sleep(0.1)
    raise AssertionError(f"job {jid} stuck in {j['status']}")


def test_cancel_running_batch_stops_quickly(client, admin_headers, monkeypatch):
    H = admin_headers
    calls = []

    def slow(idea_id, **kw):
        calls.append(idea_id)
        time.sleep(0.5)
        return None

    monkeypatch.setattr(phase1, "process_idea", slow)
    monkeypatch.setattr(phase1.analytics, "run", lambda **kw: {"ideas": 0})
    job = jobs.submit("phase1_process", {"idea_ids": list(range(1, 41))}, "admin")
    _wait(client, H, job.id, ("running",))
    while client.get(f"/api/jobs/{job.id}", headers=H).json()["progress"] < 2:
        time.sleep(0.05)
    t0 = time.time()
    assert client.post(f"/api/jobs/{job.id}/cancel", headers=H).status_code == 200
    j = _wait(client, H, job.id, ("cancelled", "done", "failed"))
    assert j["status"] == "cancelled", j
    assert time.time() - t0 < 4, "cancel must not wait for the whole batch"
    assert 0 < j["result"]["done"] < 40 and j["result"]["skipped"] > 0
    assert j["message"].startswith("Cancelled after")
    n = len(calls)
    time.sleep(1.2)
    assert len(calls) == n, "no new items may start after cancelling"


def test_cancel_queued_job_never_runs(client, admin_headers, monkeypatch):
    H = admin_headers
    ran = []
    monkeypatch.setattr(phase1.analytics, "run", lambda **kw: ran.append(1) or {})
    from app.db import SessionLocal
    from app.models import Job
    with SessionLocal() as db:  # create it as queued and cancel before a worker picks it up
        j = Job(kind="analytics", params={}, created_by="admin", status="queued")
        db.add(j)
        db.commit()
        jid = j.id
    client.post(f"/api/jobs/{jid}/cancel", headers=H)
    jobs._run(jid)
    assert client.get(f"/api/jobs/{jid}", headers=H).json()["status"] == "cancelled" and not ran
