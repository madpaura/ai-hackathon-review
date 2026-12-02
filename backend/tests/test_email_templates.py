"""Email templates: every idea field is a placeholder, and unsaved templates can be previewed."""
from pathlib import Path

import pytest

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


@pytest.fixture(scope="module")
def ideas(client, admin_headers):
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    return sorted(client.get("/api/ideas", headers=H).json(), key=lambda i: i["id"])


def test_catalog_lists_all_fields(client, admin_headers, ideas):
    cat = client.get("/api/email/config", headers=admin_headers).json()["catalog"]
    groups = {g["group"]: g for g in cat}
    keys = {i["key"] for g in cat for i in g["items"]}
    assert {"first_name", "problem_statement", "impact", "employee_id", "ai_summary", "ai_score", "panel_avg",
            "decision_reason", "repo_url", "p2_ai_score"} <= keys
    assert any(k.startswith("score_") for k in keys)  # one per shortlist criterion
    assert not groups["Email"]["internal"] and not groups["Submission"]["internal"]
    assert groups["AI review"]["internal"] and groups["Panel review"]["internal"]


def test_preview_unsaved_template(client, admin_headers, ideas):
    H = admin_headers
    from app.db import SessionLocal
    from app.models import Idea, SubmissionLink
    idea = ideas[0]
    with SessionLocal() as db:
        i = db.get(Idea, idea["id"])
        i.ai_strengths, i.ai_score = ["Clear owner", "Measurable impact"], 81.4
        i.video_url = ""
        db.commit()
        links = db.query(SubmissionLink).count()
    saved = client.get("/api/email/templates", headers=H).json()["SHORTLISTED"]
    tpl = {"subject": "{{project_id}} · {{ai_score}}",
           "body": "Problem: {{problem_statement}}\nStrengths:\n{{ai_strengths}}\nPanel: {{panel_avg}}\n"
                   "{{nope}} {{submission_link}} {{video_url}}"}
    pv = client.post("/api/email/preview", json={"idea_id": idea["id"], "event": "SHORTLISTED", **tpl}, headers=H).json()
    assert pv["subject"] == f"{idea['project_id']} · 81.4"
    assert idea["problem_statement"].strip()[:40] in pv["body"]
    assert "- Clear owner\n- Measurable impact" in pv["body"]
    assert pv["unknown"] == ["nope"] and "{{nope}}" in pv["body"]
    assert "video_url" in pv["empty"]
    assert set(pv["internal"]) == {"ai_score", "ai_strengths", "panel_avg", "video_url"}
    assert "<br>" in pv["html"] and pv["idea"]["id"] == idea["id"]
    # previewing changes nothing: the saved template stays and no submission link is created
    assert client.get("/api/email/templates", headers=H).json()["SHORTLISTED"] == saved
    with SessionLocal() as db:
        assert db.query(SubmissionLink).count() == links

    # no idea chosen: one that fits the event is picked
    pv = client.post("/api/email/preview", json={"event": "REJECTED"}, headers=H)
    assert pv.status_code == 200 and pv.json()["idea"]["id"]
    picks = client.get("/api/email/preview-ideas", params={"event": "REJECTED", "q": idea["project_id"]}, headers=H).json()
    assert picks[0]["id"] == idea["id"]


def test_queued_email_uses_any_field(client, admin_headers, ideas):
    H = admin_headers
    from app.db import SessionLocal
    from app.models import Idea
    from app.services import notify
    client.put("/api/email/templates", json={"ON_HOLD": {"subject": "{{title}}", "body": "Impact: {{impact}}"}}, headers=H)
    try:
        with SessionLocal() as db:
            i = db.get(Idea, ideas[1]["id"])
            msg = notify.build(db, i, "ON_HOLD", "")
            assert msg["body"].strip() == f"Impact: {i.impact}".strip()
    finally:
        client.post("/api/email/templates/ON_HOLD/reset", headers=H)


def test_preview_is_admin_only(client, admin_headers, ideas):
    client.post("/api/users", json={"username": "tpl_rev", "password": "secret123", "role": "reviewer"}, headers=admin_headers)
    tok = client.post("/api/auth/login", data={"username": "tpl_rev", "password": "secret123"}).json()["access_token"]
    R = {"Authorization": f"Bearer {tok}"}
    assert client.post("/api/email/preview", json={"event": "REJECTED"}, headers=R).status_code == 403
