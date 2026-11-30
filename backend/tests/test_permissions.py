"""Reviewers get every control except deleting and settings."""
import time

import pytest

from app.services import jobs


def _login(client, H, name, role):
    client.post("/api/users", json={"username": name, "password": "secret123", "role": role}, headers=H)
    tok = client.post("/api/auth/login", data={"username": name, "password": "secret123"}).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def _wait(client, H):
    end = time.time() + 120
    while any(j["status"] in ("queued", "running", "cancelling") for j in client.get("/api/jobs", headers=H).json()):
        assert time.time() < end
        time.sleep(0.2)


@pytest.fixture(scope="module")
def ready(client, admin_headers):
    if not client.get("/api/ideas", headers=admin_headers).json() or any(
            r["ai_score"] is None for r in client.get("/api/ideas", headers=admin_headers).json()):
        from pathlib import Path
        samples = Path(__file__).resolve().parents[2] / "samples" / "out"
        if not client.get("/api/ideas", headers=admin_headers).json():
            with open(samples / "ideas.xlsx", "rb") as fh:
                p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=admin_headers).json()
            client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                        headers=admin_headers)
        jobs.run_inline("phase1_process", {})
    return client.get("/api/ideas", headers=admin_headers).json()


def test_reviewer_can_operate(client, admin_headers, ready):
    H = admin_headers
    R = _login(client, H, "opsrev", "reviewer")
    me = client.get("/api/auth/me", headers=R).json()
    ids = [r["id"] for r in ready]
    def ok(r):
        if r.status_code not in (200, 201):
            pytest.fail(f"{r.request.method} {r.request.url}: {r.status_code} {r.text[:200]}")
        return r

    ok(client.get("/api/pipeline/options", headers=R))
    ok(client.post("/api/pipeline/phase1", json={"steps": ["similarity"]}, headers=R))
    _wait(client, H)
    job = client.get("/api/jobs", headers=R).json()[0]
    ok(client.get(f"/api/jobs/{job['id']}/logs", headers=R))
    ok(client.post("/api/assignments", json={"idea_ids": ids[:2], "user_ids": [me["id"]]}, headers=R))
    ok(client.post("/api/assignments/remove", json={"idea_ids": ids[:2]}, headers=R))
    ok(client.post(f"/api/ideas/{ids[-1]}/transition", json={"to": "ON_HOLD", "reason": "needs data"}, headers=R))
    ok(client.post("/api/ideas/bulk", json={"ids": [ids[-1]], "action": "transition", "value": "IN_REVIEW", "reason": ""},
                   headers=R))
    g = {x["key"]: x for x in client.get("/api/prompts", headers=R).json()}["score_phase1"]
    act = next(v for v in g["versions"] if v["active"])
    v = ok(client.post("/api/prompts/score_phase1/versions", json={"system": act["system"] + " ", "template": act["template"],
                                                                   "notes": "reviewer tweak", "activate": False}, headers=R)).json()
    ok(client.post(f"/api/prompts/score_phase1/activate/{act['version']}", headers=R))
    ok(client.put("/api/rubric/1", json=client.get("/api/rubric/1", headers=R).json(), headers=R))
    tax = client.get("/api/taxonomy", headers=R).json()
    ok(client.put("/api/taxonomy", json={"mode": tax["mode"], "categories": tax["categories"], "reclassify": False}, headers=R))
    run = ok(client.post("/api/runs", json={"prompt_version": v["version"], "idea_ids": ids[:2]}, headers=R)).json()
    _wait(client, H)
    ok(client.post(f"/api/runs/{run['id']}/apply", headers=R))
    _wait(client, H)
    ok(client.post(f"/api/prompts/score_phase1/activate/{act['version']}", headers=R))
    ok(client.get("/api/notifications", headers=R))
    ok(client.get("/api/email/config", headers=R))
    ok(client.get("/api/final-round/links", headers=R))
    ok(client.get("/api/data/status", headers=R))
    assert client.get("/api/data/status", headers=R).json()["delete_allowed"] is False

    # ---- still admin-only: deleting and settings ----
    for method, url, body in [
        ("post", "/api/ideas/delete", {"ids": ids[:1], "confirm": "DELETE 1"}),
        ("post", "/api/ideas/delete-all", {"confirm": "DELETE ALL IDEAS"}),
        ("delete", f"/api/runs/{run['id']}", None),
        ("put", "/api/settings", {"shortlist_quota": 3}),
        ("put", "/api/email/config", {"from_email": "a@b.c"}),
        ("put", "/api/email/templates", {}),
        ("put", "/api/final-round/config", {}),
        ("get", "/api/llm/connections", None),
        ("put", "/api/llm/parallel", {"parallel_ideas": 2}),
        ("get", "/api/extraction/status", None),
        ("post", "/api/users", {"username": "sneaky", "password": "secret123", "role": "admin"}),
    ]:
        r = getattr(client, method)(url, headers=R, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, f"{method.upper()} {url} must stay admin-only, got {r.status_code}"
    assert client.delete(f"/api/runs/{run['id']}", headers=H).status_code == 200


def test_viewer_stays_read_only(client, admin_headers, ready):
    V = _login(client, admin_headers, "justlooking", "viewer")
    assert client.get("/api/ideas", headers=V).status_code == 200
    for url, body in [("/api/pipeline/phase1", {}), ("/api/assignments", {"idea_ids": [1], "user_ids": [1]}),
                      ("/api/runs", {"prompt_version": 1})]:
        assert client.post(url, json=body, headers=V).status_code == 403
