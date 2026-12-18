"""Organisers' questions on the idea-update page, and choosing what "As you submitted it" shows."""
from app.services import fields, guard

from .test_idea_updates import _shortlisted


def _q(client, H, **body):
    r = client.post("/api/form/fields", json={"scope": "update", **body}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_update_questions_are_asked_saved_and_kept_out_of_ai_and_import(client, admin_headers):
    H = admin_headers
    guard.limiter.reset()
    idea, P = _shortlisted(client, H)
    client.put("/api/final-round/config", json={"portal_open": False, "require_email_code": False}, headers=H)
    client.put("/api/final-round/updates/config", json={"open": True, "deadline": "", "fields": ["team_name"]}, headers=H)
    client.post("/api/final-round/updates/enable", json={"ids": [idea["id"]], "active": True}, headers=H)

    yn = _q(client, H, label="Will you attend the finale onsite?", kind="yesno", required=True, show_ai=True, role="impact")
    one = _q(client, H, label="Preferred demo slot", kind="choice", options=["Morning", "Afternoon"])
    many = _q(client, H, label="Platforms used", kind="multichoice", options=["Web", "Mobile", "Desktop"])
    assert yn["scope"] == "update" and yn["show_ai"] is False and yn["role"] == ""   # never read by the AI
    assert client.post("/api/form/fields", json={"scope": "update", "label": "x", "kind": "multichoice", "options": ["a;b"]},
                       headers=H).status_code == 400
    assert client.post("/api/form/fields", json={"scope": "nope", "label": "x"}, headers=H).status_code == 400

    # listed with the update setup, not as fields to pick; asked even though not ticked
    c = client.get("/api/final-round/updates/config", headers=H).json()
    assert {q["key"] for q in c["questions"]} >= {yn["key"], one["key"], many["key"]}
    assert not {yn["key"], one["key"], many["key"]} & {x["key"] for x in c["candidates"]}
    by = {f["key"]: f for f in client.get(P).json()["updates"]["fields"]}
    assert by[yn["key"]]["editable"] and by[yn["key"]]["question"] and by[many["key"]]["options"] == ["Web", "Mobile", "Desktop"]
    assert not by["team_name"]["question"]

    # answers are checked; a required question must be answered before anything is saved
    assert client.post(f"{P}/idea", json={"values": {"team_name": "New name"}}).json()["detail"].startswith("Please answer")
    assert client.post(f"{P}/idea", json={"values": {yn["key"]: "maybe"}}).status_code == 400
    assert client.post(f"{P}/idea", json={"values": {yn["key"]: "yes", one["key"]: "Night"}}).status_code == 400
    assert client.post(f"{P}/idea", json={"values": {yn["key"]: "yes", many["key"]: "Web; Fax"}}).status_code == 400
    r = client.post(f"{P}/idea", json={"values": {yn["key"]: "yes", one["key"]: "Morning", many["key"]: "Desktop;Web"}})
    assert r.status_code == 200, r.text
    assert set(r.json()["changed"]) == {yn["label"], one["label"], many["label"]}

    # stored on the idea: grid columns, idea page and email placeholders all see them
    row = next(i for i in client.get("/api/ideas", headers=H).json() if i["id"] == idea["id"])
    assert row[f"f_{yn['key']}"] == "Yes" and row[f"f_{one['key']}"] == "Morning" and row[f"f_{many['key']}"] == "Web; Desktop"
    form = {f["key"]: f["value"] for f in client.get(f"/api/ideas/{idea['id']}", headers=H).json()["form"]}
    assert form[yn["key"]] == "Yes"
    from app.db import SessionLocal
    from app.models import Idea
    with SessionLocal() as db:
        i = db.get(Idea, idea["id"])
        assert all("finale" not in label for label, _ in fields.ai_pairs(i))   # not sent to the AI
        assert yn["key"] not in fields.import_fields(db)                          # not filled by imports
        assert fields.by_role(i, "impact") != "Yes"                               # no role

    # the required answer can't be cleared later
    assert client.post(f"{P}/idea", json={"values": {yn["key"]: ""}}).status_code == 400

    # switched off: no longer asked, answers kept
    client.patch(f"/api/form/fields/{yn['id']}", json={"active": False}, headers=H)
    keys = {f["key"] for f in client.get(P).json()["updates"]["fields"]}
    assert yn["key"] not in keys and one["key"] in keys
    for q in (one, many):
        client.patch(f"/api/form/fields/{q['id']}", json={"active": False}, headers=H)


def test_admin_chooses_what_as_you_submitted_shows(client, admin_headers):
    H = admin_headers
    guard.limiter.reset()
    idea, P = _shortlisted(client, H)
    client.put("/api/final-round/config", json={"portal_open": False, "require_email_code": False}, headers=H)
    client.put("/api/final-round/updates/config", json={"open": True, "deadline": "", "fields": ["team_members"],
                                                        "hidden_fields": []}, headers=H)
    client.post("/api/final-round/updates/enable", json={"ids": [idea["id"]], "active": True}, headers=H)
    keys = {f["key"] for f in client.get(P).json()["updates"]["fields"]}
    assert "problem_statement" in keys

    assert client.put("/api/final-round/updates/config", json={"hidden_fields": ["nope"]}, headers=H).status_code == 400
    cfg = client.put("/api/final-round/updates/config", json={"hidden_fields": ["problem_statement", "team_members"]},
                     headers=H).json()
    assert cfg["hidden_fields"] == ["problem_statement", "team_members"]
    keys = {f["key"] for f in client.get(P).json()["updates"]["fields"]}
    assert "problem_statement" not in keys
    assert "team_members" in keys   # a field teams can change is always shown
    client.put("/api/final-round/updates/config", json={"hidden_fields": []}, headers=H)
