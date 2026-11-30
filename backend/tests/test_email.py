"""Email notifications against a real local SMTP server (aiosmtpd) with authentication."""
import socket
import time
from email import message_from_bytes
from email.policy import default
from pathlib import Path

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult, LoginPassword

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


class Inbox:
    def __init__(self):
        self.messages = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append({"rcpt": list(envelope.rcpt_tos), "msg": message_from_bytes(envelope.content, policy=default)})
        return "250 OK"


def _auth(server, session, envelope, mechanism, auth_data):
    ok = isinstance(auth_data, LoginPassword) and auth_data.login == b"mailer" and auth_data.password == b"s3cret!"
    return AuthResult(success=ok)


@pytest.fixture(scope="module")
def smtp():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    inbox = Inbox()
    ctrl = Controller(inbox, hostname="127.0.0.1", port=port, authenticator=_auth, auth_require_tls=False)
    ctrl.start()
    yield inbox, port
    ctrl.stop()


def _ensure_ideas(client, H):
    if client.get("/api/ideas", headers=H).json():
        return
    from app.services import jobs
    with open(SAMPLES / "ideas.xlsx", "rb") as fh:
        p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
    client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False}, headers=H)
    jobs.run_inline("phase1_process", {})


def test_email_flow(client, admin_headers, smtp):
    from app.services import jobs
    inbox, port = smtp
    H = admin_headers
    _ensure_ideas(client, H)

    # ---- config (password write-only, encrypted) ----
    r = client.put("/api/email/config", json={
        "enabled": True, "host": "127.0.0.1", "port": port, "security": "none", "username": "mailer",
        "password": "s3cret!", "from_email": "panel@example.com", "from_name": "Hackathon Panel",
        "address_pattern": "{employee_id}@example.com", "include_reason": True, "hackathon_name": "AI Hack 2026",
        "final_deadline": "15 Dec 2026", "cc": "office@example.com"}, headers=H)
    assert r.status_code == 200, r.text
    cfg = client.get("/api/email/config", headers=H).json()["config"]
    assert cfg["password_set"] is True and "password" not in cfg and "password_enc" not in cfg
    assert client.put("/api/email/config", json={"from_email": "not-an-email"}, headers=H).status_code == 400

    # reviewers may read the (password-free) SMTP settings but not change them; viewers neither
    client.post("/api/users", json={"username": "mailrev", "password": "secret123", "role": "reviewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": "mailrev", "password": "secret123"}).json()["access_token"]
    R = {"Authorization": f"Bearer {tok}"}
    assert "password_enc" not in client.get("/api/email/config", headers=R).json()["config"]
    assert client.put("/api/email/config", json={"from_email": "x@y.z"}, headers=R).status_code == 403
    client.post("/api/users", json={"username": "mailview", "password": "secret123", "role": "viewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": "mailview", "password": "secret123"}).json()["access_token"]
    assert client.get("/api/email/config", headers={"Authorization": f"Bearer {tok}"}).status_code == 403

    # ---- test email uses the stored (decrypted) password ----
    assert client.post("/api/email/test", json={"to": "me@example.com"}, headers=H).status_code == 200
    assert inbox.messages[-1]["rcpt"] == ["me@example.com"]

    # ---- decision queues an email; changing the decision cancels the stale one ----
    ideas = [i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW")]
    a, b = ideas[0], ideas[1]
    r = client.post(f"/api/ideas/{a['id']}/transition", json={"to": "SHORTLISTED", "reason": "Clear ROI"}, headers=H)
    email = r.json()["email"]
    assert email["status"] == "pending" and email["to"] == f"{a['employee_id']}@example.com"
    client.post(f"/api/ideas/{a['id']}/transition", json={"to": "REJECTED", "reason": "Duplicate of another idea"}, headers=H)
    notes = client.get(f"/api/notifications?idea_id={a['id']}", headers=H).json()
    assert [n["status"] for n in notes] == ["pending", "cancelled"]
    assert notes[0]["event"] == "REJECTED" and "Duplicate of another idea" in notes[0]["body"]
    row = next(i for i in client.get("/api/ideas", headers=H).json() if i["id"] == a["id"])
    assert row["email_status"] == "rejected: pending"

    # ---- send from the outbox ----
    before = len(inbox.messages)
    job = jobs.run_inline("email_send", {"ids": [notes[0]["id"]]}, "admin")
    assert job.status == "done" and job.result["sent"] == 1, job.result
    m = inbox.messages[before]
    assert set(m["rcpt"]) == {f"{a['employee_id']}@example.com", "office@example.com"}
    assert "AI Hack 2026" in m["msg"]["Subject"] and m["msg"]["From"] == "Hackathon Panel <panel@example.com>"
    assert client.get(f"/api/notifications?idea_id={a['id']}", headers=H).json()[0]["status"] == "sent"
    # sent emails are immutable and are not re-sent
    assert client.patch(f"/api/notifications/{notes[0]['id']}", json={"subject": "x"}, headers=H).status_code == 409
    assert jobs.run_inline("email_send", {"ids": [notes[0]["id"]]}).result["skipped"] == 1

    # ---- missing address -> needs_address -> fixed via idea email ----
    client.put("/api/email/config", json={"address_pattern": ""}, headers=H)
    r = client.post(f"/api/ideas/{b['id']}/transition", json={"to": "SHORTLISTED", "reason": "Strong"}, headers=H)
    assert r.json()["email"]["status"] == "needs_address"
    assert client.patch(f"/api/ideas/{b['id']}", json={"submitter_email": "bad"}, headers=H).status_code == 400
    client.patch(f"/api/ideas/{b['id']}", json={"submitter_email": "owner.b@example.com"}, headers=H)
    nb = client.get(f"/api/notifications?idea_id={b['id']}", headers=H).json()[0]
    assert nb["status"] == "pending" and nb["to_email"] == "owner.b@example.com"
    assert "15 Dec 2026" in nb["body"]  # deadline line in shortlist template

    # ---- template edit + preview ----
    client.put("/api/email/templates", json={"SHORTLISTED": {"subject": "Hi {{first_name}}: {{project_id}}", "body": "x"}}, headers=H)
    pv = client.post("/api/email/preview", json={"idea_id": b["id"], "event": "SHORTLISTED"}, headers=H).json()
    assert pv["subject"].endswith(b["project_id"])

    # ---- generate backfills decided ideas without an email; idempotent ----
    g = client.post("/api/notifications/generate", json={"phase": 1}, headers=H).json()
    assert g["created"] >= 1
    assert client.post("/api/notifications/generate", json={"phase": 1}, headers=H).json()["created"] == 0

    # ---- auto-send ----
    client.put("/api/email/config", json={"auto_send": True, "address_pattern": "{employee_id}@example.com"}, headers=H)
    c = ideas[2]
    before = len(inbox.messages)
    r = client.post(f"/api/ideas/{c['id']}/transition", json={"to": "ON_HOLD", "reason": "x"}, headers=H)
    assert r.json()["email"] is None  # ON_HOLD is not in the default event list
    r = client.post(f"/api/ideas/{c['id']}/transition", json={"to": "SHORTLISTED", "reason": "Good"}, headers=H)
    assert r.json()["email"]["auto_send_job"]
    for _ in range(50):
        if len(inbox.messages) > before:
            break
        time.sleep(0.1)
    assert inbox.messages[-1]["rcpt"][0] == f"{c['employee_id']}@example.com"

    # ---- wrong password is reported, not raised ----
    client.put("/api/email/config", json={"password": "wrong", "auto_send": False, "timeout": 3}, headers=H)
    r = client.post("/api/email/test", json={"to": "me@example.com"}, headers=H)
    assert r.status_code == 400 and r.json()["detail"]  # surfaced to the admin, never a 500
