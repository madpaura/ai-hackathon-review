"""Final-round portal: admin setup, activation, no-login uploads, validation, submit, emails, evaluator."""
import io
import zipfile
from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 2000


def _zip() -> bytes:
    return (SAMPLES / "ticket-triage-repo.zip").read_bytes()


def _ensure_ideas(client, H):
    if not client.get("/api/ideas", headers=H).json():
        from app.services import jobs
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False}, headers=H)
        jobs.run_inline("phase1_process", {})


def test_final_round_portal(client, admin_headers):
    H = admin_headers
    _ensure_ideas(client, H)
    idea = next(i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW"))
    client.put("/api/email/config", json={"enabled": True, "address_pattern": "{employee_id}@example.com"}, headers=H)
    client.post("/api/email/templates/SHORTLISTED/reset", headers=H)

    # ---- admin defines the final round ----
    cfg = client.put("/api/final-round/config", json={
        "portal_open": False, "deadline": "2099-12-15T18:00:00+05:30", "portal_base_url": "https://review.example.com/",
        "guidelines_md": "## Rules\n- **Demo** must show the working product", "contact_email": "hack@example.com",
        "links": [{"label": "Judging rubric", "url": "https://wiki.example.com/rubric"}],
        "max_mb": {"source": 5, "doc": 2, "video": 1}}, headers=H).json()
    assert cfg["portal_base_url"] == "https://review.example.com"
    assert client.put("/api/final-round/config", json={"max_mb": {"video": 500}}, headers=H).status_code == 400
    assert client.put("/api/final-round/config", json={"links": [{"label": "x", "url": "javascript:alert(1)"}]}, headers=H).status_code == 400

    # ---- shortlisting queues an email that carries the link + guide ----
    r = client.post(f"/api/ideas/{idea['id']}/transition", json={"to": "SHORTLISTED", "reason": "Strong"}, headers=H).json()
    note = client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json()[0]
    assert note["event"] == "SHORTLISTED" and "https://review.example.com/submit/" in note["body"]
    assert "**Demo** must show the working product" in note["body"]
    assert "- [Judging rubric](https://wiki.example.com/rubric)" in note["body"]
    assert "15 Dec 2099, 18:00 (UTC+05:30)" in note["body"]
    url = client.get(f"/api/final-round/links/{idea['id']}", headers=H).json()["url"]
    assert url in note["body"]
    token = url.rsplit("/", 1)[1]
    P = f"/api/public/submission/{token}"

    # ---- public page works without auth but is closed until the admin allows it ----
    v = client.get(P).json()
    assert v["can_upload"] is False and v["reason"] == "portal_closed" and v["idea"]["project_id"] == idea["project_id"]
    assert "employee_id" not in str(v) and "@example.com" not in str(v.get("idea"))  # no personal data leaked
    assert client.post(f"{P}/upload/video", files={"file": ("d.mp4", MP4)}).status_code == 403
    client.put("/api/final-round/config", json={"portal_open": True}, headers=H)
    assert client.get(P).json()["reason"] == "link_inactive"
    assert client.post("/api/final-round/links/activate", json={"ids": [idea["id"]], "active": True}, headers=H).json()["updated"] == 1
    v = client.get(P).json()
    assert v["can_upload"] and v["idea"]["status"] == "AWAITING_FINAL"
    assert client.get("/api/public/submission/not-a-real-token").status_code == 404

    # ---- validation ----
    assert client.post(f"{P}/upload/video", files={"file": ("demo.mov", MP4)}).status_code == 400            # wrong type
    assert client.post(f"{P}/upload/video", files={"file": ("demo.mp4", b"not a video" * 10)}).status_code == 400  # spoofed
    assert client.post(f"{P}/upload/video", files={"file": ("big.mp4", MP4 + b"\x00" * 1_100_000)}).status_code == 413
    assert client.post(f"{P}/upload/source", files={"file": ("src.zip", b"plain text pretending")}).status_code == 400
    assert client.post(f"{P}/upload/doc", files={"file": ("x.exe", b"MZ")}).status_code == 400
    assert client.post(f"{P}/upload/bogus", files={"file": ("a.zip", _zip())}).status_code == 400

    # ---- uploads, replace, submit ----
    from app.services import guard
    guard.limiter.reset()  # the checks above used up this minute's uploads for the link
    assert client.post(f"{P}/upload/doc", files={"file": ("deck.md", b"# Old deck")}).status_code == 200
    v = client.post(f"{P}/upload/doc", files={"file": ("deck.md", b"# Final deck\n\nArchitecture and results.")}).json()
    r = client.post(f"{P}/submit")
    assert r.status_code == 400 and "Source code" in r.json()["detail"] and "Demo video" in r.json()["detail"]
    client.post(f"{P}/upload/source", files={"file": ("ticket-triage.zip", _zip())})
    v = client.post(f"{P}/upload/video", files={"file": ("demo.mp4", MP4)}).json()
    assert all(v["artifacts"][k] for k in ("source", "doc", "video"))
    v = client.post(f"{P}/details", json={"notes": "Run with docker compose up", "repo_url": "https://github.com/x/y"}).json()
    assert v["notes"] == "Run with docker compose up"
    assert client.post(f"{P}/details", json={"repo_url": "file:///etc/passwd"}).status_code == 400
    v = client.post(f"{P}/submit").json()
    assert v["submitted_at"] and v["idea"]["status"] == "FINAL_SUBMITTED"
    # submitting locks the entry (default) and emails a confirmation listing what was received
    assert v["locked"] and v["reason"] == "submitted_locked" and not v["can_upload"]
    assert client.post(f"{P}/upload/doc", files={"file": ("x.md", b"# x")}).status_code == 403
    assert client.post(f"{P}/details", json={"notes": "changed"}).status_code == 403
    conf = next(n for n in client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json() if n["event"] == "SUBMISSION_RECEIVED")
    assert "| Presentation / document | deck.md (" in conf["body"] and "ticket-triage.zip" in conf["body"]
    assert "Repository link | https://github.com/x/y" in conf["body"] and "is now locked" in conf["body"]
    assert conf["subject"].startswith("Received: your final submission")
    assert client.post("/api/final-round/links/unlock", json={"ids": [idea["id"]]}, headers=H).json()["updated"] == 1
    assert client.get(P).json()["can_upload"]
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    portal_docs = [a for a in d["attachments"] if a["phase"] == 2 and a["source"].startswith("portal:doc")]
    assert len(portal_docs) == 1 and portal_docs[0]["filename"] == "deck.md"  # replaced, not duplicated
    tl = client.get(f"/api/ideas/{idea['id']}/timeline", headers=H).json()
    assert any(e["type"] == "transition" and e["to"] == "FINAL_SUBMITTED" and e["actor"].startswith("submitter:") for e in tl)
    links = client.get("/api/final-round/links", headers=H).json()["links"]
    row = next(x for x in links if x["idea_id"] == idea["id"])
    assert row["active"] and row["submitted_at"] and row["access_count"] >= 3 and all(row["artifacts"].values())

    # ---- evaluator uses the uploaded zip (not the repo link) ----
    from app.services import jobs
    job = jobs.run_inline("phase2_evaluate", {"idea_ids": [idea["id"]]})
    assert job.status == "done" and not job.result["failed"], job.result
    d = client.get(f"/api/ideas/{idea['id']}", headers=H).json()
    assert d["code_profile"]["test_files"] == 1 and d["p2_ai_score"] is not None

    # ---- invite email, regenerate kills the old link, deadline closes uploads ----
    inv = client.post("/api/final-round/invite", json={"ids": [idea["id"]]}, headers=H).json()
    assert inv["queued"] == 1
    inv_note = next(n for n in client.get(f"/api/notifications?idea_id={idea['id']}", headers=H).json() if n["event"] == "FINAL_INVITE")
    assert token in inv_note["body"] and "max 100 MB" in inv_note["body"]
    new_url = client.post(f"/api/final-round/links/{idea['id']}/regenerate", headers=H).json()["url"]
    assert client.get(P).status_code == 404
    P2 = "/api/public/submission/" + new_url.rsplit("/", 1)[1]
    assert client.get(P2).status_code == 200
    client.put("/api/final-round/config", json={"deadline": "2020-01-01T00:00:00+00:00"}, headers=H)
    assert client.get(P2).json()["reason"] == "deadline_passed"
    assert client.post(f"{P2}/upload/doc", files={"file": ("late.md", b"# late")}).status_code == 403
    client.put("/api/final-round/config", json={"allow_late": True}, headers=H)
    assert client.post(f"{P2}/upload/doc", files={"file": ("late.md", b"# late")}).status_code == 200

    # deactivate -> closed again; cleanup for other tests
    client.post("/api/final-round/links/activate", json={"ids": [idea["id"]], "active": False}, headers=H)
    assert client.get(P2).json()["reason"] == "link_inactive"
    client.put("/api/final-round/config", json={"portal_open": False, "allow_late": False, "deadline": ""}, headers=H)
    client.put("/api/email/config", json={"enabled": False}, headers=H)


def test_admin_preview_is_read_only(client, admin_headers):
    H = admin_headers
    _ensure_ideas(client, H)
    idea = next(i for i in client.get("/api/ideas", headers=H).json() if i["status"] in ("AI_SCREENED", "IN_REVIEW"))
    assert client.get(f"/api/final-round/preview/{idea['id']}", headers=H).status_code == 409  # not shortlisted
    client.post(f"/api/ideas/{idea['id']}/transition", json={"to": "SHORTLISTED", "reason": "ok"}, headers=H)

    p = client.get(f"/api/final-round/preview/{idea['id']}", headers=H).json()
    assert {k: p["preview"][k] for k in ("link_exists", "link_active", "visits")} == {"link_exists": False, "link_active": False, "visits": 0}
    assert p["preview"]["updates"]["allowed"] is False  # and it says idea updates are not allowed for this team
    assert p["idea"]["project_id"] == idea["project_id"] and p["guidelines_md"] and p["can_upload"] is False
    # previewing never creates a link
    row = next(x for x in client.get("/api/final-round/links", headers=H).json()["links"] if x["idea_id"] == idea["id"])
    assert row["has_link"] is False

    # once a link exists, previewing does not count as a team visit
    client.get(f"/api/final-round/links/{idea['id']}", headers=H)
    for _ in range(3):
        client.get(f"/api/final-round/preview/{idea['id']}", headers=H)
    row = next(x for x in client.get("/api/final-round/links", headers=H).json()["links"] if x["idea_id"] == idea["id"])
    assert row["has_link"] and row["access_count"] == 0

    # reviewers and admins only
    client.post("/api/users", json={"username": "prev_rev", "password": "secret123", "role": "viewer"}, headers=H)
    tok = client.post("/api/auth/login", data={"username": "prev_rev", "password": "secret123"}).json()["access_token"]
    assert client.get(f"/api/final-round/preview/{idea['id']}", headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    assert client.get(f"/api/final-round/preview/{idea['id']}").status_code == 401
