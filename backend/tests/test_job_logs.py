"""Per-job logs (Admin > Jobs)."""
import time
from pathlib import Path

import pytest

from app.llm.base import LLMError
from app.services import jobs, phase1

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    H = admin_headers
    rows = client.get("/api/ideas", headers=H).json()
    if not rows:
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
        assert jobs.run_inline("phase1_process", {}).status == "done"
        rows = client.get("/api/ideas", headers=H).json()
    return rows


def _logs(client, H, jid, **q):
    qs = "&".join(f"{k}={v}" for k, v in q.items())
    r = client.get(f"/api/jobs/{jid}/logs?{qs}", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_pipeline_job_logs_each_idea_and_summary(client, admin_headers, ideas):
    H = admin_headers
    job = jobs.run_inline("phase1_process", {"steps": ["score", "similarity"], "force": True}, "admin")
    assert job.status == "done"
    lines = _logs(client, H, job.id)
    text = "\n".join(x["message"] for x in lines)
    assert lines[0]["message"].startswith("Started phase1 process by admin")
    assert sum(x["message"].startswith("✓ ") for x in lines) == len(ideas)
    assert f"✓ {ideas[0]['project_id']}" in text and "score " in text
    assert "Similarity:" in text and "Ranking:" in text
    assert lines[-1]["message"].startswith("Finished in")
    # incremental tail + level filter
    tail = _logs(client, H, job.id, after=lines[-3]["id"])
    assert [x["id"] for x in tail] == [x["id"] for x in lines[-2:]]
    assert _logs(client, H, job.id, level="warning") == [x for x in lines if x["level"] in ("warning", "error")]
    listed = next(j for j in client.get("/api/jobs", headers=H).json() if j["id"] == job.id)
    assert listed["log_counts"]["info"] == len(lines)


def test_warnings_from_worker_threads_land_in_the_job(client, admin_headers, ideas, monkeypatch):
    H = admin_headers

    def bad_wiki(db, att, llm, force=False):
        raise LLMError("model unavailable")
    monkeypatch.setattr(phase1, "doc_wiki", bad_wiki)
    one = next(r for r in ideas if r["doc_count"] >= 2)
    job = jobs.run_inline("phase1_process", {"steps": ["doc_wiki"], "idea_ids": [one["id"]]}, "admin")
    lines = _logs(client, H, job.id, level="warning")
    assert any("wiki failed: model unavailable" in x["message"] and one["project_id"] in x["message"] for x in lines)
    assert any(x["message"].startswith(f"✓ {one['project_id']}") and "problem" in x["message"] for x in lines)


def test_failed_job_and_provider_errors_are_logged(client, admin_headers, ideas, monkeypatch):
    from app.services import taxonomy

    def boom(*a, **k):
        raise LLMError("ollama API error: Error code: 402 - Add usage credits")
    monkeypatch.setattr(taxonomy, "_classify_batch", boom)
    job = jobs.run_inline("phase1_process", {"steps": ["themes"], "force": True}, "admin")
    assert job.status == "failed"
    lines = _logs(client, admin_headers, job.id)
    assert any(x["level"] == "warning" and "402" in x["message"] for x in lines), "per-batch failures are captured"
    assert lines[-1]["level"] == "error" and lines[-1]["message"].startswith("Failed after")


def test_cancel_is_logged_and_logs_need_admin(client, admin_headers, ideas, monkeypatch):
    H = admin_headers

    def slow(idea_id, **kw):
        time.sleep(0.4)
    monkeypatch.setattr(phase1, "process_idea", slow)
    monkeypatch.setattr(phase1.analytics, "run", lambda **kw: {})
    job = jobs.submit("phase1_process", {"steps": ["score"]}, "admin")
    end = time.time() + 10
    while client.get(f"/api/jobs/{job.id}", headers=H).json()["progress"] < 1 and time.time() < end:
        time.sleep(0.05)
    client.post(f"/api/jobs/{job.id}/cancel", headers=H)
    while client.get(f"/api/jobs/{job.id}", headers=H).json()["status"] not in ("cancelled", "done") and time.time() < end:
        time.sleep(0.1)
    text = "\n".join(x["message"] for x in _logs(client, H, job.id))
    assert "Cancel requested" in text and "Cancelled after" in text

    client.post("/api/users", json={"username": "logviewer", "password": "secret123", "role": "viewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": "logviewer", "password": "secret123"}).json()["access_token"]
    assert client.get(f"/api/jobs/{job.id}/logs", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
