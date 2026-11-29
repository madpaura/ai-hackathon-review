"""Full flow on the mock provider: import -> pipeline -> review -> shortlist -> final -> evaluate -> export."""
import io

import openpyxl

from pathlib import Path

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"


def test_full_flow(client, admin_headers):
    H = admin_headers
    from app.services import jobs

    # ---- import ----
    with open(SAMPLES / "ideas.xlsx", "rb") as fh:
        r = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H)
    assert r.status_code == 200, r.text
    prev = r.json()
    assert prev["rows"] == 24
    assert prev["mapping"]["team_name"] == "Team.1"
    r = client.post("/api/imports/commit", json={"token": prev["token"], "filename": "ideas.xlsx",
                                                 "mapping": prev["mapping"], "auto_process": False}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 24

    # re-import is an upsert
    with open(SAMPLES / "ideas.xlsx", "rb") as fh:
        prev2 = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
    r = client.post("/api/imports/commit", json={"token": prev2["token"], "mapping": prev2["mapping"],
                                                 "auto_process": False}, headers=H)
    assert r.json()["created"] == 0 and r.json()["updated"] == 24

    # ---- phase 1 pipeline ----
    job = jobs.run_inline("phase1_process", {})
    assert job.status == "done", job.error
    assert job.result["processed"] == 24

    ideas = client.get("/api/ideas", headers=H).json()
    assert len(ideas) == 24
    assert all(i["ai_score"] is not None for i in ideas)
    assert all(i["cluster_label"] for i in ideas)
    assert sorted(i["rank_overall"] for i in ideas) == list(range(1, 25))
    assert {i["tier"] for i in ideas} == {"Top", "Middle", "Bottom"}
    by_pid = {i["project_id"]: i for i in ideas}
    assert by_pid["HACK-1005"]["docs_failed"] == 1  # missing file
    assert by_pid["HACK-1011"]["docs_failed"] == 1  # unreachable URL
    assert by_pid["HACK-1001"]["docs_ok"] == 3
    assert any("injection" in f.lower() for f in client.get(f"/api/ideas/{by_pid['HACK-1015']['id']}",
                                                            headers=H).json()["red_flags_list"])

    detail = client.get(f"/api/ideas/{by_pid['HACK-1001']['id']}", headers=H).json()
    assert detail["idea_wiki"] and detail["similar"]
    assert all(a["extract_status"] == "ok" for a in detail["attachments"])
    att = client.get(f"/api/ideas/{detail['id']}/attachments/{detail['attachments'][0]['id']}", headers=H).json()
    assert att["wiki_md"] and att["extracted_md"]

    # ---- images: extracted, filtered, described (mock vision) and written into the text ----
    pitch = next(a for a in detail["attachments"] if a["filename"].endswith("pitch.pptx"))
    assert pitch["images_found"] == 7 and pitch["images_described"] == 2
    pdet = client.get(f"/api/ideas/{detail['id']}/attachments/{pitch['id']}", headers=H).json()
    assert "**Figure (Slide 7)" in pdet["extracted_md"] and "[[IMG:" not in pdet["extracted_md"]
    assert "| Month 3 | 1400 |" in pdet["extracted_md"]
    imgs = client.get(f"/api/ideas/{detail['id']}/images", headers=H).json()
    described = [i for i in imgs if i["status"] == "described"]
    assert described and all(i["intent"] for i in described)
    assert client.get(f"/api/ideas/{detail['id']}/images/{described[0]['id']}/file", headers=H).headers["content-type"] == "image/png"
    scanned = client.get(f"/api/ideas/{by_pid['HACK-1009']['id']}/images", headers=H).json()
    assert any(i["source"] == "page_render" and i["status"] == "described" for i in scanned)
    png_idea = client.get(f"/api/ideas/{by_pid['HACK-1016']['id']}", headers=H).json()
    assert any(a["filename"].endswith(".png") and a["images_described"] == 1 for a in png_idea["attachments"])

    # ---- reviewers, COI, anti-anchoring ----
    for u, emp in (("rev1", "X1"), ("rev2", "X2"), ("conflicted", "E20000")):
        r = client.post("/api/users", json={"username": u, "password": "secret123", "role": "reviewer",
                                            "employee_id": emp}, headers=H)
        assert r.status_code == 200, r.text

    def login(u):
        tok = client.post("/api/auth/login", data={"username": u, "password": "secret123"}).json()["access_token"]
        return {"Authorization": f"Bearer {tok}"}

    R1, R2, RC = login("rev1"), login("rev2"), login("conflicted")
    iid = detail["id"]
    crit_keys = [c["key"] for c in detail["criteria"]["1"]]
    r = client.put(f"/api/ideas/{iid}/reviews/me", json={"scores": {k: 8 for k in crit_keys}, "submit": True,
                                                         "recommendation": "ACCEPT"}, headers=RC)
    assert r.status_code == 403  # own idea
    r = client.put(f"/api/ideas/{iid}/reviews/me", json={"scores": {crit_keys[0]: 8}, "submit": True,
                                                         "recommendation": "ACCEPT"}, headers=R1)
    assert r.status_code == 400  # incomplete
    r = client.put(f"/api/ideas/{iid}/reviews/me", json={"scores": {k: 8 for k in crit_keys}, "submit": True,
                                                         "recommendation": "ACCEPT", "comment": "Strong"}, headers=R1)
    assert r.status_code == 200 and r.json()["overall"] == 80.0
    assert client.get(f"/api/ideas/{iid}/reviews", headers=R2).json()["others_hidden"] is True
    client.put(f"/api/ideas/{iid}/reviews/me", json={"scores": {k: 6 for k in crit_keys}, "submit": True,
                                                     "recommendation": "ACCEPT"}, headers=R2)
    assert len(client.get(f"/api/ideas/{iid}/reviews", headers=R2).json()["others"]) == 1
    row = next(i for i in client.get("/api/ideas", headers=H).json() if i["id"] == iid)
    assert row["panel_avg"] == 70.0 and row["reviews_count"] == 2 and row["status"] == "IN_REVIEW"

    # ---- decisions ----
    assert client.post(f"/api/ideas/{iid}/transition", json={"to": "SHORTLISTED"}, headers=H).status_code == 400
    assert client.post(f"/api/ideas/{iid}/transition", json={"to": "SHORTLISTED", "reason": "x"},
                       headers=R1).status_code == 403
    r = client.post(f"/api/ideas/{iid}/transition", json={"to": "SHORTLISTED", "reason": "Top impact"}, headers=H)
    assert r.status_code == 200
    bottom = [i["id"] for i in ideas if i["tier"] == "Bottom"]
    r = client.post("/api/ideas/bulk", json={"ids": bottom, "action": "transition", "value": "REJECTED",
                                             "reason": "Bottom tier"}, headers=H)
    assert r.json()["updated"] == len(bottom)

    # ---- prompt studio dry run ----
    prompts = {p["key"]: p for p in client.get("/api/prompts", headers=H).json()}
    act = next(v for v in prompts["score_phase1"]["versions"] if v["active"])
    r = client.post("/api/prompts/score_phase1/dry-run", json={"system": act["system"],
                                                               "template": act["template"] + "\nBe strict.",
                                                               "idea_ids": [iid]}, headers=H)
    assert r.status_code == 200 and r.json()[0]["after"]["score"] is not None
    r = client.post("/api/prompts/score_phase1/versions", json={"system": act["system"],
                                                                "template": act["template"] + "\nBe strict.",
                                                                "notes": "stricter"}, headers=H)
    assert r.json()["version"] == 2 and r.json()["active"]

    # ---- phase 2 ----
    with open(SAMPLES / "ticket-triage-repo.zip", "rb") as z, open(SAMPLES / "demo_transcript.txt", "rb") as t, \
            open(SAMPLES / "attachments" / "hack-1001_pitch.pptx", "rb") as p:
        r = client.post(f"/api/ideas/{iid}/final", data={"video_url": "https://example.com/demo.mp4"},
                        files=[("files", ("repo.zip", z)), ("files", ("demo_transcript.txt", t)),
                               ("files", ("final.pptx", p))], headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "FINAL_SUBMITTED"
    job = jobs.run_inline("phase2_evaluate", {})
    assert job.status == "done", job.error
    assert not job.result["failed"], job.result
    d = client.get(f"/api/ideas/{iid}", headers=H).json()
    assert d["status"] == "AI_EVALUATED"
    assert d["p2_ai_score"] is not None and d["code_profile"]["test_files"] == 1
    assert d["code_profile"]["has_readme"] and d["code_profile"]["languages"].get("Python")
    keys2 = [c["key"] for c in d["criteria"]["2"]]
    r = client.put(f"/api/ideas/{iid}/reviews/me", json={"phase": 2, "scores": {k: 7 for k in keys2},
                                                         "submit": True, "recommendation": "ACCEPT"}, headers=R1)
    assert r.status_code == 200
    r = client.post(f"/api/ideas/{iid}/transition", json={"to": "WINNER", "reason": "Best overall"}, headers=H)
    assert r.status_code == 200

    # ---- timeline / audit / dashboard / export ----
    tl = client.get(f"/api/ideas/{iid}/timeline", headers=H).json()
    states = [e["to"] for e in tl if e["type"] == "transition"]
    assert states[:2] == ["INGESTED", "PROCESSING"] and states[-1] == "WINNER"
    assert "SHORTLISTED" in states and "FINAL_SUBMITTED" in states and "IN_FINAL_REVIEW" in states
    dash = client.get("/api/dashboard", headers=H).json()
    assert dash["total"] == 24 and dash["status"]["WINNER"] == 1
    r = client.get("/api/export/ideas.xlsx", headers=H)
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    hdr = [c.value for c in wb["Ideas"][1]]
    assert "AI Score (0-100)" in hdr and "Cluster" in hdr and "Project ID" in hdr
    assert wb["Ideas"].max_row == 25

    # blind mode hides identity from reviewers but not admins
    client.put("/api/settings", json={"blind_mode": True}, headers=H)
    assert client.get("/api/ideas", headers=R1).json()[0]["employee_name"] == "•••"
    assert client.get("/api/ideas", headers=H).json()[0]["employee_name"] != "•••"
    client.put("/api/settings", json={"blind_mode": False}, headers=H)
