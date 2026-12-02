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
    # how an edited outbox message looks is open to reviewers
    r = client.post("/api/email/render", json={"body": "**Hi**"}, headers=R)
    assert r.status_code == 200 and "<strong>Hi</strong>" in r.json()["html"] and r.json()["text"] == "Hi"


def test_markdown_body_formats_html_and_keeps_text_readable():
    from app.services.email_md import to_html, to_text
    md = ("Hi **Ana**,\nYour idea <b>Fast</b> & co is in.\n\n## Scores\n| Criterion | Score |\n|---|--:|\n| Impact | 8 |\n\n"
          "Strengths:\n- one\n- two\n\nSee [the guide](https://x.io/g_1) or https://x.io/a_b. ~~old~~ `code`")
    h = to_html(md)
    assert "<strong>Ana</strong>,<br>" in h  # single line breaks are kept
    assert "&lt;b&gt;Fast&lt;/b&gt; &amp; co" in h and "<b>" not in h  # HTML is shown as typed, never rendered
    assert '<h2 style="' in h and "<table" in h and "border:1px solid" in h and "text-align: right" in h
    assert "<ul" in h and "<li" in h  # a list right after a line of text
    assert 'href="https://x.io/g_1"' in h and '<a href="https://x.io/a_b" style' in h and "<del>old</del>" in h
    t = to_text(md)
    assert t.startswith("Hi Ana,") and "the guide (https://x.io/g_1)" in t and "| Impact | 8 |" in t
    assert "Scores\n" in t and "##" not in t and "**" not in t and "~~" not in t


def test_sent_email_has_markdown_html_part(client, admin_headers, ideas):
    from app.db import SessionLocal
    from app.services import final_round, notify
    with SessionLocal() as db:
        cfg = notify.get_config(db) | {"from_email": "panel@example.com"}
    msg = notify._message(cfg, "a@example.com", "", "S", "## Next steps\n| A | B |\n|---|---|\n| 1 | 2 |")
    text = msg.get_body(("plain",)).get_content()
    html = msg.get_body(("html",)).get_content()
    assert "Next steps" in text and "##" not in text and "<table" in html and "<h2" in html
    # the final-round guide arrives as Markdown, one heading level down, with its links
    g = final_round.guide_text(final_round.DEFAULT_CONFIG | {"links": [{"label": "Rules", "url": "https://x.io/r"}]})
    assert g.startswith("### What to submit") and "- [Rules](https://x.io/r)" in g


def test_template_cc_from_fields_and_typed(client, admin_headers, ideas):
    H = admin_headers
    from app.db import SessionLocal
    from app.models import Idea
    from app.services import notify
    idea = ideas[2]
    with SessionLocal() as db:
        i = db.get(Idea, idea["id"])
        old = (i.team_members, i.submitter_email)
        i.team_members, i.submitter_email = "Ravi Kumar (E77), someone, c@x.io", "owner@x.io"
        db.commit()
    cfg_before = client.get("/api/email/config", headers=H).json()["config"]["address_pattern"]
    client.put("/api/email/config", json={"address_pattern": "{employee_id}@corp.example"}, headers=H)
    try:
        cc = "Lead@x.io; {{team_members}}, {{submitter_email}}, lead@x.io"
        pv = client.post("/api/email/preview", json={"idea_id": idea["id"], "event": "REJECTED", "cc": cc},
                         headers=H).json()
        # typed + resolved from the field (email and Name (ID) through the pattern); the recipient and repeats drop out
        assert pv["to_email"] == "owner@x.io"
        assert pv["cc"].split(", ")[-3:] == ["Lead@x.io", "E77@corp.example", "c@x.io"]  # after any "Always CC"
        assert pv["cc_skipped"] == ["someone"]
        # saved with the template, used when an email is queued, cleared by reset
        client.put("/api/email/templates", json={"REJECTED": {"subject": "s", "body": "b", "cc": cc}}, headers=H)
        assert client.get("/api/email/templates", headers=H).json()["REJECTED"]["cc"] == cc
        with SessionLocal() as db:
            assert notify.build(db, db.get(Idea, idea["id"]), "REJECTED", "")["cc"] == pv["cc"]
        assert client.post("/api/email/templates/REJECTED/reset", headers=H).json()["REJECTED"]["cc"] == ""
    finally:
        client.post("/api/email/templates/REJECTED/reset", headers=H)
        client.put("/api/email/config", json={"address_pattern": cfg_before}, headers=H)
        with SessionLocal() as db:
            i = db.get(Idea, idea["id"])
            i.team_members, i.submitter_email = old
            db.commit()


def test_custom_email_to_final_participants(client, admin_headers, ideas):
    H = admin_headers
    R = {"Authorization": "Bearer " + client.post("/api/auth/login", data={"username": "tpl_rev", "password": "secret123"})
         .json()["access_token"]}
    assert client.post("/api/email/templates/custom", json={"name": "x"}, headers=R).status_code == 403
    r = client.post("/api/email/templates/custom", json={"name": "Demo day"}, headers=H).json()
    key = r["key"]
    assert key.startswith("CUSTOM_") and r["templates"][key]["custom"] and r["templates"][key]["name"] == "Demo day"
    client.put("/api/email/templates", json={key: {"name": "Demo day", "subject": "Demo day for {{title}}",
                                                   "body": "Hi {{first_name}}, link: {{submission_link}}", "cc": "jury@x.io"}},
               headers=H)
    assert client.get("/api/email/templates", headers=H).json()[key]["subject"] == "Demo day for {{title}}"

    from app.db import SessionLocal
    from app.models import Idea
    from app.state import PHASE2_STATES
    rows = client.get("/api/ideas", headers=H).json()
    finalist = next((i for i in rows if i["status"] in PHASE2_STATES), None)
    if not finalist:  # this file run on its own: make one idea a finalist
        finalist = rows[-1]
        with SessionLocal() as db:
            db.get(Idea, finalist["id"]).status = "SHORTLISTED"
            db.commit()
    other = next(i for i in rows if i["status"] not in PHASE2_STATES and i["id"] != finalist["id"])

    people = client.get(f"/api/email/custom/recipients?template={key}", headers=H).json()
    assert finalist["id"] in {p["id"] for p in people} and other["id"] not in {p["id"] for p in people}
    pv = client.post("/api/email/preview", json={"event": key, "idea_id": finalist["id"]}, headers=H).json()
    assert pv["subject"].startswith("Demo day for") and "/submit/" in pv["body"] and "jury@x.io" in pv["cc"]

    q = client.post("/api/email/custom/queue", json={"template": key, "idea_ids": [finalist["id"], other["id"]]}, headers=H).json()
    assert q["queued"] == 1 and q["not_final"] == 1
    again = client.post("/api/email/custom/queue", json={"template": key, "idea_ids": [finalist["id"]]}, headers=H).json()
    assert again["queued"] == 0 and again["skipped_repeats"] == 1
    notes = [n for n in client.get(f"/api/notifications?idea_id={finalist['id']}", headers=H).json() if n["event"] == key]
    assert len(notes) == 1 and notes[0]["label"] == "Custom: Demo day" and "/submit/" in notes[0]["body"]
    assert "jury@x.io" in notes[0]["cc"]

    # only an admin queues custom emails; deleting the template keeps queued emails
    assert client.post("/api/email/custom/queue", json={"template": key, "idea_ids": [finalist["id"]]}, headers=R).status_code == 403
    assert client.post("/api/email/templates/SHORTLISTED/delete", headers=H).status_code == 404
    assert key not in client.post(f"/api/email/templates/{key}/delete", headers=H).json()
    notes = [n for n in client.get(f"/api/notifications?idea_id={finalist['id']}", headers=H).json() if n["event"] == key]
    assert notes[0]["label"] == "Custom email (template deleted)" and notes[0]["subject"].startswith("Demo day for")
    assert client.post("/api/email/custom/queue", json={"template": key, "idea_ids": [finalist["id"]]}, headers=H).status_code == 404
    client.post("/api/notifications/cancel", json={"ids": [notes[0]["id"]]}, headers=H)
