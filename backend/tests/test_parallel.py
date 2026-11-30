"""Live-tunable parallelism: job workers, model-call limits, throttling back-off, per-idea documents."""
import threading
import time

import pytest

from app import concurrency
from app.llm.base import LLMError, LLMResult
from app.llm.factory import LLM
from app.services import jobs, phase1


class _Peak:
    def __init__(self):
        self.now = self.peak = 0
        self.lock = threading.Lock()

    def __enter__(self):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)

    def __exit__(self, *a):
        with self.lock:
            self.now -= 1


@pytest.fixture()
def limits(client, admin_headers):
    """Set limits through the API; restore defaults afterwards."""
    def put(**kv):
        r = client.put("/api/llm/parallel", json=kv, headers=admin_headers)
        assert r.status_code == 200, r.text
        return r.json()
    before = client.get("/api/llm/parallel", headers=admin_headers).json()["values"]
    yield put
    put(**before)


def _wait(jid, timeout=30):
    from app.db import SessionLocal
    from app.models import Job
    end = time.time() + timeout
    while time.time() < end:
        with SessionLocal() as db:
            j = db.get(Job, jid)
            if j.status in ("done", "failed", "cancelled"):
                return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_api_validates_and_reports(client, admin_headers, limits):
    H = admin_headers
    st = client.get("/api/llm/parallel", headers=H).json()
    assert set(st["values"]) == set(concurrency.LIMITS) and st["values"]["parallel_ideas"] == 4  # HRS_LLM_CONCURRENCY
    assert {"text", "vision", "extract"} <= set(st["in_use"])
    assert client.put("/api/llm/parallel", json={"parallel_ideas": 0}, headers=H).status_code == 400
    assert client.put("/api/llm/parallel", json={"parallel_ideas": 99}, headers=H).status_code == 400
    assert client.put("/api/llm/parallel", json={"nope": 2}, headers=H).status_code == 400
    assert limits(parallel_ideas=7)["values"]["parallel_ideas"] == 7
    r = client.post("/api/auth/login", data={"username": "admin", "password": "admin123"})
    assert r.status_code == 200


def test_job_follows_limit_and_picks_up_change_while_running(client, limits, monkeypatch):
    limits(parallel_ideas=2)
    peak = _Peak()
    seen_after: list[int] = []
    raised = threading.Event()

    def work(idea_id, **kw):
        with peak:
            if raised.is_set():
                seen_after.append(peak.now)
            time.sleep(0.25)
        return None

    monkeypatch.setattr(phase1, "process_idea", work)
    monkeypatch.setattr(phase1.analytics, "run", lambda **kw: {})
    job = jobs.submit("phase1_process", {"idea_ids": list(range(1, 31))}, "admin")
    time.sleep(1.0)
    assert peak.peak == 2, "must not exceed the configured number of ideas"
    limits(parallel_ideas=6)
    raised.set()
    j = _wait(job.id)
    assert j.status == "done", j.error
    assert j.result["processed"] >= 20  # ids that exist
    assert max(seen_after) > 2 and peak.peak <= 6, "raised limit applies to the running job"


def test_llm_call_limit_is_server_wide(limits):
    limits(llm_max_concurrent=3)
    peak = _Peak()

    class Slow:
        name, model = "fake", "m"

        def complete_text(self, *a, **k):
            with peak:
                time.sleep(0.15)
            return LLMResult(text="ok", model="m")

    llm = LLM(Slow())
    ts = [threading.Thread(target=lambda: llm.text("s", "u", task="t")) for _ in range(12)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert peak.peak == 3


def test_vision_has_its_own_limit(limits):
    limits(llm_max_concurrent=1, vision_max_concurrent=1)
    text_started = threading.Event()
    release = threading.Event()

    class Blocking:
        name, model = "fake", "m"

        def complete_text(self, *a, **k):
            text_started.set()
            release.wait(5)
            return LLMResult(text="ok", model="m")

        def complete_vision_json(self, *a, **k):
            return LLMResult(text="", data={"ok": True}, model="m")

    t = threading.Thread(target=lambda: LLM(Blocking()).text("s", "u", task="t"))
    t.start()
    assert text_started.wait(2)
    t0 = time.time()
    assert LLM(Blocking(), role="vision").vision_json("s", "u", [], {}, task="v") == {"ok": True}
    assert time.time() - t0 < 1, "a busy text model must not block image descriptions"
    release.set()
    t.join()


def test_rate_limit_backs_off_and_retries(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("app.llm.factory.time.sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    class Throttled:
        name, model = "fake", "m"

        def complete_text(self, *a, **k):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise LLMError("fake API error: Error code: 429 - rate limit exceeded")
            return LLMResult(text="finally", model="m")

        def complete_json(self, *a, **k):
            raise LLMError("fake rejected the request: bad schema")

    llm = LLM(Throttled())
    assert llm.text("s", "u", task="t") == "finally"
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0]
    assert concurrency.throttles_recent()["text"] >= 2
    with pytest.raises(LLMError, match="bad schema"):  # non-throttle errors are not retried
        llm.json("s", "u", {}, task="t")
    assert len(sleeps) == 2


def test_documents_of_one_idea_run_in_parallel(client, admin_headers, limits, monkeypatch):
    """Real pipeline (mock model) on an idea with several attachments: docs overlap, results unchanged."""
    from app.db import SessionLocal
    from app.models import Attachment, Idea
    from sqlalchemy import func, select
    with SessionLocal() as db:
        iid = db.scalar(select(Attachment.idea_id).where(Attachment.phase == 1).group_by(Attachment.idea_id)
                        .having(func.count() >= 2).limit(1))
    if iid is None:
        pytest.skip("no sample idea with two or more attachments")
    limits(parallel_docs=4, extract_max_concurrent=4)
    peak = _Peak()
    real = phase1.process_attachment

    def spy(att_id, llm, force=False, steps=phase1.PER_IDEA):
        with peak:
            time.sleep(0.2)
            return real(att_id, llm, force, steps)

    monkeypatch.setattr(phase1, "process_attachment", spy)
    assert phase1.process_idea(iid, force=True) is None
    assert peak.peak >= 2
    with SessionLocal() as db:
        idea = db.get(Idea, iid)
        assert idea.status in ("AI_SCREENED", "SHORTLISTED", "REJECTED", "ON_HOLD") or idea.ai_score is not None
        assert idea.idea_wiki and idea.ai_score is not None
        assert all(a.wiki_md for a in idea.attachments if a.phase == 1 and a.extract_status == "ok")
