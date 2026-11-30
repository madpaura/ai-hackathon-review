"""Running only selected pipeline steps on existing data."""
import time
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Attachment, Idea, LLMUsage
from app.services import jobs

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def _wait_jobs(client, H, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if not any(j["status"] in ("queued", "running", "cancelling") for j in client.get("/api/jobs", headers=H).json()):
            return
        time.sleep(0.2)
    raise AssertionError("background jobs did not finish")


def _usage() -> Counter:
    with SessionLocal() as db:
        return Counter(db.scalars(select(LLMUsage.task)))


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    H = admin_headers
    _wait_jobs(client, H)
    rows = client.get("/api/ideas", headers=H).json()
    if not rows:
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    if any(r["ai_score"] is None for r in client.get("/api/ideas", headers=H).json()):
        assert jobs.run_inline("phase1_process", {}).status == "done"
    return client.get("/api/ideas", headers=H).json()


def test_options_report_existing_data(client, admin_headers, ideas):
    o = client.get("/api/pipeline/options", headers=admin_headers).json()
    assert [s["key"] for s in o["steps"]] == ["fetch", "extract", "images", "doc_wiki", "idea_wiki", "score",
                                              "themes", "similarity"]
    assert {p["key"] for p in o["presets"]} >= {"full", "analysis", "wikis", "post"}
    st = o["status"]
    assert st["ideas"] == len(ideas) and st["scored"] == len(ideas) and st["idea_wikis"] == len(ideas)
    assert st["extracted"] > 0 and st["doc_wikis"] > 0


def test_score_only_skips_everything_else(client, admin_headers, ideas):
    H = admin_headers
    ids = [r["id"] for r in ideas]
    with SessionLocal() as db:  # sentinels that only the skipped steps would overwrite
        for i in db.scalars(select(Idea)):
            i.cluster_label, i.similar = "Kept theme", [{"id": 0, "project_id": "x", "title": "kept", "similarity": 1}]
        a = db.scalars(select(Attachment).where(Attachment.extract_status == "ok")).first()
        a.extracted_md, a.raw_md = a.extracted_md + "\n\nSENTINEL", a.raw_md + "\n\nSENTINEL"
        reviewing = db.get(Idea, ids[0])
        reviewing.status = "IN_REVIEW"
        no_wiki = db.get(Idea, ids[1])
        no_wiki.idea_wiki, no_wiki.ai_score = "", None
        att_id = a.id
        db.commit()
    before = _usage()
    r = client.post("/api/pipeline/phase1", json={"steps": ["score"], "force": True}, headers=H)
    assert r.status_code == 200
    _wait_jobs(client, H)
    used = _usage() - before
    assert used["score_phase1"] == len(ids)
    assert not (set(used) - {"score_phase1"}), f"only scoring may call the model, got {used}"
    with SessionLocal() as db:
        rows = list(db.scalars(select(Idea)))
        assert all(i.cluster_label == "Kept theme" and i.similar[0]["title"] == "kept" for i in rows)
        assert "SENTINEL" in db.get(Attachment, att_id).extracted_md
        assert db.get(Idea, ids[0]).status == "IN_REVIEW", "scoring must not pull an idea out of review"
        assert db.get(Idea, ids[1]).ai_score is not None, "ideas without a wiki are scored from their form fields"
        assert all(i.rank_overall for i in rows), "ranking always runs"


def test_themes_and_similarity_only(client, admin_headers, ideas):
    H = admin_headers
    before = _usage()
    client.post("/api/pipeline/phase1", json={"steps": ["themes", "similarity"]}, headers=H)
    _wait_jobs(client, H)
    used = _usage() - before
    assert not used["score_phase1"] and not used["doc_wiki"] and not used["idea_wiki"]
    rows = client.get("/api/ideas", headers=H).json()
    assert all(r["cluster_label"] != "Kept theme" for r in rows)


def test_scope_unscored_and_validation(client, admin_headers, ideas):
    H = admin_headers
    with SessionLocal() as db:
        db.get(Idea, ideas[2]["id"]).ai_score = None
        db.commit()
    before = _usage()
    r = client.post("/api/pipeline/phase1", json={"steps": ["idea_wiki", "score"], "scope": "unscored", "force": True},
                    headers=H)
    jid = r.json()["job_id"]
    _wait_jobs(client, H)
    j = client.get(f"/api/jobs/{jid}", headers=H).json()
    assert j["result"]["processed"] == 1 and j["result"]["steps"] == ["idea_wiki", "score"]
    assert (_usage() - before)["score_phase1"] == 1

    assert client.post("/api/pipeline/phase1", json={"steps": ["bogus"]}, headers=H).status_code == 400
    assert client.post("/api/pipeline/phase1", json={"scope": "nope"}, headers=H).status_code == 400
    with open(SAMPLES / "ideas.xlsx", "rb") as fh:
        p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
    bad = client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"],
                                                   "pipeline_steps": ["nope"]}, headers=H)
    assert bad.status_code == 400
    ok = client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"],
                                                  "pipeline_steps": ["score"]}, headers=H).json()
    _wait_jobs(client, H)
    assert client.get(f"/api/jobs/{ok['job_id']}", headers=H).json()["result"]["steps"] == ["score"]
