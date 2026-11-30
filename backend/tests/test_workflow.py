"""Themes, reviewer assignments and scoring runs."""
import time
from collections import Counter
from pathlib import Path

import pytest

from app.services import jobs

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def _wait_jobs(client, H, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        if not any(j["status"] in ("queued", "running", "cancelling") for j in client.get("/api/jobs", headers=H).json()):
            return
        time.sleep(0.2)
    raise AssertionError("background jobs did not finish")


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    """Make sure scored ideas exist (other test modules may have deleted them)."""
    H = admin_headers
    _wait_jobs(client, H)
    rows = client.get("/api/ideas", headers=H).json()
    if not rows or any(r["ai_score"] is None for r in rows):
        if not rows:
            with open(SAMPLES / "ideas.xlsx", "rb") as fh:
                p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
            client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                        headers=H)
        assert jobs.run_inline("phase1_process", {}).status == "done"
        rows = client.get("/api/ideas", headers=H).json()
    return rows


def _login(client, H, username, **extra):
    client.post("/api/users", json={"username": username, "password": "secret123", "role": "reviewer", **extra},
                headers=H)
    tok = client.post("/api/auth/login", data={"username": username, "password": "secret123"}).json()["access_token"]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    return me["id"], {"Authorization": f"Bearer {tok}"}


# ---------------- themes ----------------
def test_themes_default_and_custom(client, admin_headers, ideas):
    H = admin_headers
    t = client.get("/api/taxonomy", headers=H).json()
    assert t["mode"] == "taxonomy" and len(t["categories"]) == 17
    assert t["categories"][0]["name"].startswith("Physical Design")

    themes = [{"name": "Customer support", "description": "support tickets, customers, service desk, helpdesk"},
              {"name": "Finance & procurement", "description": "invoices, payments, cost, procurement, finance"},
              {"name": "Engineering productivity", "description": "code, developers, testing, build, software"}]
    assert client.put("/api/taxonomy", json={"categories": themes[:1]}, headers=H).status_code == 400
    assert client.put("/api/taxonomy", json={"categories": themes + [{"name": "other"}]}, headers=H).status_code == 400
    r = client.put("/api/taxonomy", json={"categories": themes}, headers=H)
    assert r.status_code == 200 and r.json()["job_id"]
    _wait_jobs(client, H)
    rows = client.get("/api/ideas", headers=H).json()
    allowed = {t["name"] for t in themes} | {"Other"}
    assert {r["cluster_label"] for r in rows} <= allowed
    assert len({r["cluster_label"] for r in rows}) >= 2, "mock heuristic should spread ideas over themes"
    assert all(r["theme_reason"] for r in rows)
    sizes = Counter(r["cluster_label"] for r in rows)
    assert all(r["cluster_size"] == sizes[r["cluster_label"]] for r in rows)

    # unchanged inputs are not classified again
    from app.services import taxonomy
    assert taxonomy.classify()["classified"] == 0

    # auto mode falls back to embedding clusters
    client.put("/api/taxonomy", json={"mode": "auto", "categories": themes}, headers=H)
    _wait_jobs(client, H)
    labels = {r["cluster_label"] for r in client.get("/api/ideas", headers=H).json()}
    assert not labels <= allowed

    # back to the default list for the remaining tests
    r = client.put("/api/taxonomy", json={"categories": t["default"]}, headers=H)
    _wait_jobs(client, H)
    defaults = {c["name"] for c in t["default"]} | {"Other"}
    assert {r["cluster_label"] for r in client.get("/api/ideas", headers=H).json()} <= defaults


# ---------------- assignments ----------------
def test_assignments_spread_each_coi_and_remove(client, admin_headers, ideas):
    H = admin_headers
    ids = [r["id"] for r in ideas]
    owner = next(r for r in ideas if r["employee_id"])
    u1, H1 = _login(client, H, "asg1", full_name="Asha One")
    u2, _ = _login(client, H, "asg2")
    u3, _ = _login(client, H, "asg3", employee_id=owner["employee_id"])  # conflicted on `owner`

    # viewers cannot assign (reviewers can: see test_permissions)
    client.post("/api/users", json={"username": "asgview", "password": "secret123", "role": "viewer"}, headers=H)
    vt = client.post("/api/auth/login", data={"username": "asgview", "password": "secret123"}).json()["access_token"]
    assert client.post("/api/assignments", json={"idea_ids": ids, "user_ids": [u1]},
                       headers={"Authorization": f"Bearer {vt}"}).status_code == 403

    r = client.post("/api/assignments", json={"idea_ids": ids, "user_ids": [u1, u2, u3], "mode": "spread",
                                              "per_idea": 2, "replace": True}, headers=H).json()
    assert r["created"] == 2 * len(ids) and r["under_assigned_count"] == 0
    assert any(c["reviewer"] == "asg3" for c in r["conflicts_skipped"])
    loads = r["per_reviewer"]
    assert max(loads.values()) - min(loads.values()) <= 2, loads

    rows = {x["id"]: x for x in client.get("/api/ideas", headers=H).json()}
    assert all(len(rows[i]["assigned_users"]) == 2 for i in ids)
    assert "asg3" not in rows[owner["id"]]["assigned_users"]

    mine = [x for x in client.get("/api/ideas", headers=H1).json() if x["assigned_to_me"]]
    assert len(mine) == loads["asg1"]
    assert "Asha One" in mine[0]["assigned_to"]

    # spread again: already complete, nothing new
    again = client.post("/api/assignments", json={"idea_ids": ids, "user_ids": [u1, u2, u3], "mode": "spread",
                                                  "per_idea": 2}, headers=H).json()
    assert again["created"] == 0

    # "each" adds everyone not yet assigned; conflicts are still skipped
    each = client.post("/api/assignments", json={"idea_ids": ids[:3], "user_ids": [u1, u2], "mode": "each"},
                       headers=H).json()
    rows = {x["id"]: x for x in client.get("/api/ideas", headers=H).json()}
    assert all({"asg1", "asg2"} <= set(rows[i]["assigned_users"]) for i in ids[:3])
    assert each["created"] >= 0

    summ = {s["username"]: s for s in client.get("/api/assignments/summary", headers=H).json()}
    assert summ["asg1"]["assigned"] >= loads["asg1"] and summ["asg1"]["done"] == 0

    # a submitted review counts as done
    detail = client.get(f"/api/ideas/{mine[0]['id']}", headers=H1).json()
    assert any(a["username"] == "asg1" for a in detail["assignees"])
    keys = [c["key"] for c in detail["criteria"]["1"]]
    client.put(f"/api/ideas/{mine[0]['id']}/reviews/me", json={"scores": {k: 6 for k in keys}, "submit": True,
                                                                "recommendation": "HOLD"}, headers=H1)
    summ = {s["username"]: s for s in client.get("/api/assignments/summary", headers=H).json()}
    assert summ["asg1"]["done"] == 1
    dash = {r["user"]: r for r in client.get("/api/dashboard", headers=H).json()["reviewers"]}
    assert dash["asg1"]["assigned_done"] == 1

    rem = client.post("/api/assignments/remove", json={"idea_ids": ids, "user_ids": [u1]}, headers=H).json()
    assert rem["removed"] >= 1
    assert not any(x["assigned_to_me"] for x in client.get("/api/ideas", headers=H1).json())
    client.post("/api/assignments/remove", json={"idea_ids": ids}, headers=H)


# ---------------- scoring runs ----------------
def test_runs_compare_and_apply(client, admin_headers, ideas):
    H = admin_headers
    prompts = {g["key"]: g for g in client.get("/api/prompts", headers=H).json()}["score_phase1"]
    active = next(v for v in prompts["versions"] if v["active"])
    jobs.run_inline("phase1_rescore", {})  # live scores = active prompt (earlier tests may have switched it)

    from app.db import SessionLocal
    from app.models import LLMUsage
    from sqlalchemy import func, select

    def score_calls():
        with SessionLocal() as db:
            return db.scalar(select(func.count()).select_from(LLMUsage).where(LLMUsage.task == "score_phase1"))

    # same prompt as live + reuse: results are copied, no model calls
    before = score_calls()
    r = client.post("/api/runs", json={"name": "baseline", "prompt_version": active["version"]}, headers=H)
    assert r.status_code == 200, r.text
    base = r.json()
    _wait_jobs(client, H)
    runs = {x["id"]: x for x in client.get("/api/runs", headers=H).json()}
    assert runs[base["id"]]["status"] == "done" and runs[base["id"]]["scored"] == len(ideas)
    assert score_calls() == before

    # a nudged prompt on a subset, scored fresh
    v = client.post("/api/prompts/score_phase1/versions", json={
        "system": active["system"] + " Be stricter about unquantified impact.", "template": active["template"],
        "notes": "stricter", "activate": False}, headers=H).json()
    sub = [x["id"] for x in ideas[:6]]
    trial = client.post("/api/runs", json={"name": "stricter", "prompt_version": v["version"], "idea_ids": sub,
                                           "reuse": False}, headers=H).json()
    assert client.post("/api/runs", json={"prompt_version": v["version"]}, headers=H).status_code in (200, 409)
    _wait_jobs(client, H)
    assert score_calls() >= before + len(sub)
    runs = {x["id"]: x for x in client.get("/api/runs", headers=H).json()}
    assert runs[trial["id"]]["scored"] == len(sub) and runs[trial["id"]]["prompt_label"].endswith(f"v{v['version']}")

    # live scores are untouched by trial runs
    live_before = {x["id"]: (x["ai_score"], x["ai_prompt_version"]) for x in client.get("/api/ideas", headers=H).json()}

    c = client.get(f"/api/runs/compare?ids=0,{base['id']},{trial['id']}", headers=H).json()
    assert [s["id"] for s in c["runs"]] == [0, base["id"], trial["id"]]
    live, b = c["runs"][0], c["runs"][1]
    assert live["scored"] == b["scored"] == len(ideas) and live["mean"] == b["mean"]
    pair = next(p for p in c["pairs"] if p["a"] == 0 and p["b"] == base["id"])
    assert pair["spearman"] == 1.0 and pair["mean_abs_diff"] == 0 and pair["rec_agreement"] == 1.0
    pair2 = next(p for p in c["pairs"] if p["b"] == trial["id"] and p["a"] == 0)
    assert pair2["common"] == len(sub)
    assert len(c["ideas"]) == len(ideas)
    assert set(live["panel"]) >= {"spearman", "precision", "recall", "accuracy"}
    assert client.get("/api/runs/compare?ids=x", headers=H).status_code == 400

    # promote the trial: its scores go live and its prompt becomes active
    assert client.post(f"/api/runs/{trial['id']}/apply", headers=H).status_code == 200
    _wait_jobs(client, H)
    after = {x["id"]: x for x in client.get("/api/ideas", headers=H).json()}
    assert all(after[i]["ai_prompt_version"].endswith(f"v{v['version']}") for i in sub)
    untouched = [i for i in live_before if i not in sub]
    assert all(after[i]["ai_prompt_version"] == live_before[i][1] for i in untouched)
    g = {g["key"]: g for g in client.get("/api/prompts", headers=H).json()}["score_phase1"]
    assert next(x for x in g["versions"] if x["active"])["version"] == v["version"]

    # restore the original prompt for other tests; delete runs
    client.post(f"/api/prompts/score_phase1/activate/{active['version']}", headers=H)
    for rid in (base["id"], trial["id"]):
        assert client.delete(f"/api/runs/{rid}", headers=H).status_code == 200
    assert client.get("/api/runs", headers=H).json() == [] or all(
        x["id"] not in (base["id"], trial["id"]) for x in client.get("/api/runs", headers=H).json())


def test_theme_classification_total_failure_keeps_labels(client, admin_headers, ideas, monkeypatch):
    """Provider down / out of credits: the job fails with the reason and existing themes stay."""
    from app.llm.base import LLMError
    from app.services import taxonomy

    def boom(*a, **k):
        raise LLMError("ollama API error: Error code: 402 - Add usage credits")
    H = admin_headers
    before = {r["id"]: r["cluster_label"] for r in client.get("/api/ideas", headers=H).json()}
    monkeypatch.setattr(taxonomy, "_classify_batch", boom)
    job = jobs.run_inline("phase1_process", {"steps": ["themes"], "force": True})
    assert job.status == "failed" and "402" in job.error and "left unchanged" in job.error
    after = {r["id"]: r["cluster_label"] for r in client.get("/api/ideas", headers=H).json()}
    assert after == before
