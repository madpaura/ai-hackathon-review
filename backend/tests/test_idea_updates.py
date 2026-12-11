"""Idea updates: teams of selected ideas correct chosen fields of their submission through their link."""
from app.services import guard

from .test_final_round import _ensure_ideas
from .test_reference import _login


def _shortlisted(client, H):
    _ensure_ideas(client, H)
    idea = next(i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW"))
    client.post(f"/api/ideas/{idea['id']}/transition", json={"to": "SHORTLISTED", "reason": "ok"}, headers=H)
    url = client.get(f"/api/final-round/links/{idea['id']}", headers=H).json()["url"]
    return idea, "/api/public/submission/" + url.rsplit("/", 1)[1]


def test_team_updates_allowed_fields(client, admin_headers):
    H = admin_headers
    guard.limiter.reset()
    idea, P = _shortlisted(client, H)
    client.put("/api/final-round/config", json={"portal_open": False, "require_email_code": False}, headers=H)

    # admin picks the fields; unknown ones are refused, and only admins change the setup
    R = _login(client, H, "updrev", "reviewer")
    assert client.put("/api/final-round/updates/config", json={"open": True}, headers=R).status_code == 403
    assert client.put("/api/final-round/updates/config", json={"fields": ["nope"]}, headers=H).status_code == 400
    assert client.put("/api/final-round/updates/config", json={"deadline": "soon"}, headers=H).status_code == 400
    c = client.get("/api/final-round/updates/config", headers=H).json()
    assert [x["key"] for x in c["candidates"]][:3] == ["team_name", "team_members", "problem_statement"]
    cfg = client.put("/api/final-round/updates/config", json={
        "open": True, "deadline": "2099-01-01T18:00:00+05:30", "fields": ["team_members", "impact"],
        "note_md": "Check your team."}, headers=H).json()
    assert cfg["open"] and cfg["fields"] == ["team_members", "impact"]

    # not enabled for this idea yet: the page has no update section and saving is refused
    assert client.get(P).json()["updates"] is None
    assert client.post(f"{P}/idea", json={"values": {"impact": "x"}}).status_code == 403

    # a reviewer enables it for the selected idea; uploads stay closed and the link stays inactive for them
    assert client.post("/api/final-round/updates/enable", json={"ids": [idea["id"]], "active": True}, headers=R).json()["updated"] == 1
    v = client.get(P).json()
    assert v["can_upload"] is False and v["reason"] == "portal_closed"
    u = v["updates"]
    assert u["can_edit"] and u["note_md"] == "Check your team." and not u["values_hidden"]
    by = {f["key"]: f for f in u["fields"]}
    assert by["team_members"]["editable"] and by["impact"]["editable"] and not by["problem_statement"]["editable"]
    assert by["problem_statement"]["value"] == idea["problem_statement"]

    # only allowed fields change; values are checked before anything is saved
    assert client.post(f"{P}/idea", json={"values": {"problem_statement": "hijack"}}).status_code == 400
    assert client.post(f"{P}/idea", json={"values": {"team_members": "A", "impact": "x" * 20000}}).status_code == 400
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    assert d["team_members"] == idea.get("team_members", d["team_members"]) and d["impact"] != "x"
    r = client.post(f"{P}/idea", json={"values": {"team_members": "Asha (E1)\nRavi (E2)", "impact": "Saves 3 hours a week"}}).json()
    assert r["changed"] == ["Team members", "Impact (Accuracy/Productivity/Cost/Speed/Quality)"]
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    assert d["team_members"] == "Asha (E1)\nRavi (E2)" and d["impact"] == "Saves 3 hours a week"
    assert client.post(f"{P}/idea", json={"values": {"impact": "Saves 3 hours a week"}}).json()["changed"] == []

    # the original is kept: the timeline shows before and after to admins, only the field names to reviewers
    tl = [e["text"] for e in client.get(f"/api/ideas/{idea['id']}/timeline", headers=H).json() if e["text"].startswith("Team updated")]
    assert len(tl) == 1 and "→ \"Saves 3 hours a week\"" in tl[0]
    tl_r = [e["text"] for e in client.get(f"/api/ideas/{idea['id']}/timeline", headers=R).json() if e["text"].startswith("Team updated")]
    assert tl_r == ["Team updated: Team members, Impact (Accuracy/Productivity/Cost/Speed/Quality)"]
    act = client.get(f"/api/final-round/links/{idea['id']}/activity", headers=H).json()
    assert any(e["action"] == "idea_update" and "Team members" in e["detail"] for e in act["events"])
    row = next(x for x in client.get("/api/final-round/links", headers=H).json()["links"] if x["idea_id"] == idea["id"])
    assert row["edit_enabled"] and row["can_edit"] and row["edited_at"] and not row["active"]

    # the update email carries the link, the list of fields and the deadline
    client.put("/api/email/config", json={"enabled": True, "address_pattern": "{employee_id}@example.com"}, headers=H)
    other = next(i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW"))
    q = client.post("/api/final-round/updates/invite", json={"ids": [idea["id"], other["id"]]}, headers=H).json()
    assert q["queued"] == 1 and q["skipped"] == 1
    note = next(n for n in client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json() if n["event"] == "UPDATE_INVITE")
    assert P.rsplit("/", 1)[1] in note["body"] and "- Team members" in note["body"] and "01 Jan 2099, 18:00" in note["body"]

    # every save that changes something emails the team what changed
    from app.db import SessionLocal
    from app.models import Notification

    def received():
        return [n for n in client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json() if n["event"] == "UPDATE_RECEIVED"]

    def mark_sent():  # the test SMTP never delivers: pretend earlier confirmations went out
        with SessionLocal() as db:
            for n in db.query(Notification).filter(Notification.event == "UPDATE_RECEIVED", Notification.status != "cancelled"):
                n.status = "sent"
            db.commit()

    assert len(received()) == 1  # the save above already sent one
    mark_sent()
    client.post(f"{P}/idea", json={"values": {"impact": "Saves 5 hours a week"}})
    notes = received()
    assert len(notes) == 2
    conf = notes[0]
    assert conf["subject"].startswith("Saved: changes to") and "| Impact" in conf["body"] and "Saves 5 hours a week" in conf["body"]
    assert "did not make these changes" in conf["body"] and "Team members" not in conf["body"]  # only changes since the last one
    mark_sent()
    client.post(f"{P}/idea", json={"values": {"impact": "Saves 6 hours a week"}})
    client.post(f"{P}/idea", json={"values": {"team_members": "Asha (E1)\nRavi (E2)\nMeera (E3)"}})
    notes = received()
    assert len(notes) == 4  # one per save
    latest = notes[0]
    assert "Meera (E3)" in latest["body"] and "Saves 5 hours" not in latest["body"]
    # an email not yet sent when the next save comes is replaced by one that covers both saves
    assert "Saves 6 hours a week" in latest["body"] and notes[1]["status"] in ("cancelled", "sent", "failed", "pending")
    # the link's activity shows what each save changed: values for admins, field names for reviewers
    ev = [e for e in client.get(f"/api/final-round/links/{idea['id']}/activity", headers=H).json()["events"] if e["action"] == "idea_update"]
    assert ev[0]["changes"] == [{"field": "Team members", "old": "Asha (E1)\nRavi (E2)", "new": "Asha (E1)\nRavi (E2)\nMeera (E3)"}]
    assert ev[1]["changes"][0]["old"] == "Saves 5 hours a week" and ev[1]["changes"][0]["new"] == "Saves 6 hours a week"
    assert all(e["changes"] for e in ev)
    ev_r = [e for e in client.get(f"/api/final-round/links/{idea['id']}/activity", headers=R).json()["events"] if e["action"] == "idea_update"]
    assert ev_r[0]["changes"] == [{"field": "Team members"}]
    # admins can switch the email off
    client.put("/api/final-round/updates/config", json={"confirm_email": False}, headers=H)
    client.post(f"{P}/idea", json={"values": {"impact": "Saves 7 hours a week"}})
    assert len(received()) == 4
    client.put("/api/final-round/updates/config", json={"confirm_email": True}, headers=H)

    # closing, a passed deadline or switching the idea off each stop changes
    client.put("/api/final-round/updates/config", json={"open": False}, headers=H)
    assert client.get(P).json()["updates"]["reason"] == "closed"
    assert client.post(f"{P}/idea", json={"values": {"impact": "later"}}).status_code == 403
    client.put("/api/final-round/updates/config", json={"open": True, "deadline": "2020-01-01T00:00:00Z"}, headers=H)
    assert client.get(P).json()["updates"]["reason"] == "deadline_passed"
    client.put("/api/final-round/updates/config", json={"deadline": ""}, headers=H)
    client.post("/api/final-round/updates/enable", json={"ids": [idea["id"]], "active": False}, headers=H)
    assert client.get(P).json()["updates"] is None
    client.put("/api/final-round/updates/config", json={"open": False}, headers=H)


def test_updates_need_the_email_code_when_on(client, admin_headers, monkeypatch):
    H = admin_headers
    guard.limiter.reset()
    from app.services import notify
    sent = []
    monkeypatch.setattr(notify, "send_direct", lambda db, to, subject, body: sent.append(body))
    idea, P = _shortlisted(client, H)
    client.put("/api/final-round/config", json={"portal_open": False, "require_email_code": True}, headers=H)
    client.put("/api/email/config", json={"address_pattern": "{employee_id}@example.com"}, headers=H)
    client.put("/api/final-round/updates/config", json={"open": True, "deadline": "", "fields": ["team_name"]}, headers=H)
    client.post("/api/final-round/updates/enable", json={"ids": [idea["id"]], "active": True}, headers=H)
    try:
        u = client.get(P).json()["updates"]
        assert u["values_hidden"] and all(f["value"] == "" for f in u["fields"])  # a forwarded link shows nothing
        assert client.post(f"{P}/idea", json={"values": {"team_name": "New name"}}).status_code == 401
        # the admin preview shows the values (and says why the team may not see them yet)
        pv = client.get(f"/api/final-round/preview/{idea['id']}", headers=H).json()
        assert not pv["updates"]["values_hidden"] and pv["preview"]["code_required"] and pv["preview"]["updates"]["can_edit"]
        # a code can be asked for while only updates are open (uploads closed)
        assert client.post(f"{P}/code").status_code == 200 and "idea details" in sent[-1]
        code = sent[-1].split("## ")[1][:6]
        s = client.post(f"{P}/code/verify", json={"code": code}).json()["session"]
        hdr = {"x-submit-session": s}
        assert not client.get(P, headers=hdr).json()["updates"]["values_hidden"]
        assert client.post(f"{P}/idea", json={"values": {"team_name": "New name"}}, headers=hdr).json()["changed"] == ["Team name"]
    finally:
        client.put("/api/final-round/config", json={"require_email_code": False}, headers=H)
        client.put("/api/final-round/updates/config", json={"open": False}, headers=H)
