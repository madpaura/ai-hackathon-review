"""Pause / resume: a paused job continues where it stopped, also after a server restart."""
import threading
import time
from collections import Counter

import pytest

from app.services import jobs

RUNS: Counter = Counter()
GATE = threading.Event()


@jobs.register("test_items")
def _job(ctx: jobs.JobContext) -> dict:
    ids = list(range(1, int(ctx.params.get("n", 12)) + 1))
    ctx.set_total(len(ids), "test")

    def work(i: int):
        GATE.wait(5)
        time.sleep(0.05)
        RUNS[i] += 1
        return "boom" if i == 3 else None

    r = ctx.run_parallel(work, ids, 2, "item")
    return {"done": r["done"], "failed": len(r["failed"])}


def _wait(client, H, jid, statuses, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{jid}", headers=H).json()
        if j["status"] in statuses:
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {jid} stuck in {j['status']}")


@pytest.fixture(autouse=True)
def _reset():
    RUNS.clear()
    GATE.clear()
    yield
    GATE.set()


def test_pause_then_resume_runs_each_item_once(client, admin_headers):
    H = admin_headers
    jid = jobs.submit("test_items", {"n": 12}, "admin").id
    _wait(client, H, jid, {"running"})
    assert client.post(f"/api/jobs/{jid}/pause", headers=H).status_code == 200
    GATE.set()  # the two items in progress finish, nothing new starts
    j = _wait(client, H, jid, {"paused"})
    first = sum(RUNS.values())
    assert 0 < first < 12 and j["progress"] == first and j["finished_at"] is None
    assert client.post(f"/api/jobs/{jid}/pause", headers=H).status_code == 409

    assert client.post(f"/api/jobs/{jid}/resume", headers=H).status_code == 200
    j = _wait(client, H, jid, {"done"})
    assert set(RUNS) == set(range(1, 13)) and max(RUNS.values()) == 1  # nothing ran twice
    assert j["result"] == {"done": 12, "failed": 1} and j["progress"] == 12
    logs = [x["message"] for x in client.get(f"/api/jobs/{jid}/logs", headers=H).json()]
    assert any(m.startswith("Pause requested by admin") for m in logs)
    assert any(m.startswith("Resuming:") for m in logs)


def test_restart_pauses_running_jobs(client, admin_headers):
    H = admin_headers
    from app.db import SessionLocal
    from app.models import Job
    with SessionLocal() as db:  # a job the previous server process was running, with 4 items done
        key = "1:item:12:" + __import__("hashlib").sha1(",".join(map(str, range(1, 13))).encode()).hexdigest()[:12]
        job = Job(kind="test_items", params={"n": 12}, status="running", progress=4,
                  checkpoint={key: {"done": [1, 2, 4, 5], "failed": {"3": "boom"}}})
        db.add(job)
        db.commit()
        jid = job.id
    jobs.recover_on_startup()
    j = client.get(f"/api/jobs/{jid}", headers=H).json()
    assert j["status"] == "paused" and "restart" in j["message"]
    assert any(x["id"] == jid for x in client.get("/api/jobs", headers=H).json())
    GATE.set()
    client.post("/api/jobs/resume-all", headers=H)
    j = _wait(client, H, jid, {"done"})
    assert set(RUNS) == set(range(6, 13)) and j["result"]["done"] == 12


def test_cancel_paused_and_pause_all(client, admin_headers):
    H = admin_headers
    a = jobs.submit("test_items", {"n": 6}, "admin").id
    _wait(client, H, a, {"running"})
    r = client.post("/api/jobs/pause-all", headers=H).json()
    assert r["paused"] >= 1
    GATE.set()
    _wait(client, H, a, {"paused"})
    client.post(f"/api/jobs/{a}/cancel", headers=H)
    j = client.get(f"/api/jobs/{a}", headers=H).json()
    assert j["status"] == "cancelled" and j["finished_at"]
    assert client.post(f"/api/jobs/{a}/resume", headers=H).status_code == 409
