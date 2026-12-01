"""Final-round curation pipeline: health, code map, video (real ffmpeg), evidence, claims, cited scores, dossier."""
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models import Claim, Evidence, Idea
from app.services import code_map, finals, jobs, media
from app.services.retrieval import Index

SAMPLES = Path(__file__).resolve().parents[2] / "samples" / "out"
HAS_FFMPEG = media.available()

VTT = """WEBVTT

00:00:00.000 --> 00:00:04.000
Hi, this is Ticket Triage. We classify support tickets with an LLM.

00:00:04.000 --> 00:00:08.000
Here we upload a ticket and click route; it goes to billing with 0.9 confidence.

00:00:08.000 --> 00:00:12.000
In the pilot routing time dropped from 6 minutes to 40 seconds.
"""


def _repo_zip(tmp: Path, name: str, with_git: bool) -> bytes:
    root = tmp / name
    (root / "triage").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "README.md").write_text("# Ticket triage\nRoutes tickets to queues using an LLM classifier.\n")
    (root / "requirements.txt").write_text("openai>=1.0\nfastapi\n")
    (root / "triage" / "classifier.py").write_text(
        "from openai import OpenAI\n\nclient = OpenAI()\n\n\n"
        "def classify(ticket: str) -> dict:\n    \"\"\"Ask the model which queue a ticket belongs to.\"\"\"\n"
        "    r = client.chat.completions.create(model='gpt', messages=[{'role': 'user', 'content': ticket}])\n"
        "    return {'queue': r.choices[0].message.content, 'confidence': 0.9}\n\n\n"
        "def route(ticket: str) -> str:\n    c = classify(ticket)\n"
        "    return 'human_review' if c['confidence'] < 0.6 else c['queue']\n")
    (root / "triage" / "app.py").write_text(
        "from fastapi import FastAPI\nfrom .classifier import route\n\napp = FastAPI()\n\n\n"
        "@app.post('/route')\ndef route_ticket(body: dict):\n    return {'queue': route(body['text'])}\n")
    (root / "triage" / "fake_metrics.py").write_text(
        "def accuracy():\n    # hardcoded placeholder until we measure\n    return 0.93  # dummy value\n")
    (root / "tests" / "test_classifier.py").write_text("def test_route():\n    assert True\n")
    (root / "triage" / "queues.py").write_text("QUEUES = {\n" + "".join(
        f"    'queue_{k}': {{'owner': 'team_{k}', 'sla_hours': {k + 4}, 'escalate_to': 'lead_{k}'}},\n" for k in range(30))
        + "}\n\n\ndef owner(queue):\n    return QUEUES[queue]['owner']\n")
    if with_git:
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
               "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_AUTHOR_DATE": "2020-01-02T10:00:00",
               "GIT_COMMITTER_DATE": "2020-01-02T10:00:00"}
        for cmd in (["git", "init", "-q"], ["git", "add", "."], ["git", "commit", "-qm", "first"]):
            subprocess.run(cmd, cwd=root, env=env, check=True, capture_output=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in root.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(tmp).as_posix())
    return buf.getvalue()


def _video(tmp: Path) -> Path:
    out = tmp / "demo.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", "color=c=red:s=640x480:d=4:r=10", "-f", "lavfi", "-i", "color=c=blue:s=640x480:d=4:r=10",
           "-f", "lavfi", "-i", "color=c=green:s=640x480:d=4:r=10", "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
           "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0[v]", "-map", "[v]", "-map", "3:a",
           "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(out)]
    subprocess.run(cmd, check=True, capture_output=True)
    return out


@pytest.fixture(scope="module")
def finalists(client, admin_headers, tmp_path_factory):
    H = admin_headers
    if not client.get("/api/ideas", headers=H).json():
        with open(SAMPLES / "ideas.xlsx", "rb") as fh:
            p = client.post("/api/imports/preview", files={"file": ("ideas.xlsx", fh)}, headers=H).json()
        client.post("/api/imports/commit", json={"token": p["token"], "mapping": p["mapping"], "auto_process": False},
                    headers=H)
    ideas = sorted(client.get("/api/ideas", headers=H).json(), key=lambda i: i["project_id"])
    picked = [i for i in ideas if i["status"] not in ("REJECTED", "WITHDRAWN") and not i.get("p2_ai_score")][-2:]
    tmp = tmp_path_factory.mktemp("finals")
    original = {i["id"]: i["status"] for i in picked}
    with SessionLocal() as db:
        for i in picked:
            db.get(Idea, i["id"]).status = "SHORTLISTED"
        db.commit()
    a, b = picked
    files = [("files", ("repo.zip", _repo_zip(tmp, "a", with_git=True))),
             ("files", ("demo.vtt", VTT.encode())),
             ("files", ("deck.pptx", (SAMPLES / "attachments" / "hack-1001_pitch.pptx").read_bytes()))]
    if HAS_FFMPEG:
        files.append(("files", ("demo.mp4", _video(tmp).read_bytes())))
    r = client.post(f"/api/ideas/{a['id']}/final", data={}, files=files, headers=H)
    assert r.status_code == 200, r.text
    # team B submits the same code (copied) and nothing else
    r = client.post(f"/api/ideas/{b['id']}/final", data={}, files=[("files", ("repo.zip", _repo_zip(tmp, "b", False)))],
                    headers=H)
    assert r.status_code == 200, r.text
    client.put("/api/settings", json={"hackathon_start": "2026-01-01", "stt_engine": "off"}, headers=H)
    job = jobs.run_inline("phase2_evaluate", {"idea_ids": [a["id"], b["id"]]})
    assert job.status == "done", job.error
    yield a["id"], b["id"]
    with SessionLocal() as db:  # leave the shared test database as other test modules expect it
        for iid, st in original.items():
            db.get(Idea, iid).status = st
        db.commit()


def test_pipeline_builds_a_cited_dossier(client, admin_headers, finalists):
    H = admin_headers
    a, b = finalists
    with SessionLocal() as db:
        idea = db.get(Idea, a)
        st = idea.p2_state
        assert all(st[s]["status"] == "ok" for s in finals.STEPS), {k: v.get("error") for k, v in st.items()}
        # code map: AI usage from imports and requirements, stub words, git before the hackathon
        ol = idea.p2_code["outline"]
        assert "OpenAI API" in ol["ai_usage"] and any(m["file"].endswith("fake_metrics.py") for m in ol["mock_signals"])
        assert idea.p2_code["git"]["available"] and idea.p2_code["git"]["commits"] == 1, idea.p2_code["git"]
        assert any(s["path"].endswith("classifier.py") for s in idea.p2_code["selected"])
        assert len(idea.p2_code["selected"]) >= 4  # small files must not stop the reading early
        assert idea.p2_code["wiki"] and idea.p2_code["modules"]
        # video: uploaded transcript wins; frames at the colour changes
        v = idea.p2_media["video"]
        assert v["transcript_engine"] == "uploaded transcript" and len(v["segments"]) == 3
        if HAS_FFMPEG:
            assert v["probe"]["has_audio"] and 11 < v["probe"]["duration"] < 13
            assert len(v["frames"]) >= 3 and idea.p2_media["timeline"]["segments"]
            assert any("12 seconds" in h["message"] for h in idea.p2_health)
        # evidence of every kind, with locators
        evs = list(db.scalars(select(Evidence).where(Evidence.idea_id == a)))
        kinds = {e.kind for e in evs}
        assert {"form", "doc", "speech", "code", "fact"} <= kinds and (not HAS_FFMPEG or "frame" in kinds)
        code_ev = next(e for e in evs if e.kind == "code" and "classifier.py" in e.locator)
        assert code_ev.ref["start"] >= 1 and code_ev.ref["end"] >= code_ev.ref["start"]
        ids = {e.id for e in evs}
        # claims verified with evidence from this idea only
        claims = list(db.scalars(select(Claim).where(Claim.idea_id == a)))
        assert claims and all(c.status != "unchecked" for c in claims)
        assert all(set(c.evidence_ids) <= ids for c in claims)
        # every criterion cites evidence; the AI score is the weighted mean
        assert idea.p2_scores and all(set(s["evidence_ids"]) <= ids and s["evidence_ids"] for s in idea.p2_scores.values())
        assert idea.p2_ai_score is not None and idea.p2_confidence is not None and idea.status == "AI_EVALUATED"
        d = idea.p2_dossier
        assert d["claims"] and d["questions"] and d["code"]["ai_usage"]
        flags = {f["kind"] for f in idea.p2_flags}
        assert "git" in flags and "similarity" in flags  # commits from 2020; same code as team B
        b_idea = db.get(Idea, b)
        assert any(f["kind"] == "similarity" and f["other_id"] == a for f in b_idea.p2_flags)
        assert any(h["message"] == "No demo video submitted" for h in b_idea.p2_health)

    # API: dossier with evidence, one evidence item, code view, overview
    r = client.get(f"/api/finals/{a}/dossier", headers=H)
    assert r.status_code == 200, r.text
    dj = r.json()
    assert dj["dossier"]["scores"] and dj["evidence"] and dj["claims"]
    eid = dj["dossier"]["scores"][next(iter(dj["dossier"]["scores"]))]["evidence_ids"][0]
    assert client.get(f"/api/finals/{a}/evidence/{eid}", headers=H).json()["id"] == eid
    code = client.get(f"/api/finals/{a}/code", params={"path": code_ev.ref["path"]}, headers=H).json()
    assert "def classify" in code["text"]
    assert client.get(f"/api/finals/{a}/code", params={"path": "../../etc/passwd"}, headers=H).status_code in (400, 404)
    ov = client.get("/api/finals/overview", headers=H).json()
    assert ov["steps"] and any(r["id"] == a for r in ov["rows"])


def test_rerun_reuses_unchanged_steps(finalists):
    a, _ = finalists
    with SessionLocal() as db:
        before = {k: v["at"] for k, v in db.get(Idea, a).p2_state.items()}
    assert finals.process_idea(a, list(finals.STEPS)) is None
    with SessionLocal() as db:
        after = db.get(Idea, a).p2_state
    reused = [k for k in finals.STEPS if after[k]["at"] == before[k]]
    assert set(reused) >= {"health", "code", "docs", "video", "curate", "index", "claims", "score"}


def test_final_score_weights_and_discussion(client, admin_headers, finalists):
    H = admin_headers
    a, _ = finalists
    client.put("/api/settings", json={"final_ai_weight": 0.5, "final_min_reviews": 1, "disagreement_gap": 10}, headers=H)
    with SessionLocal() as db:
        ai = db.get(Idea, a).p2_ai_score
    keys = [c["key"] for c in client.get(f"/api/ideas/{a}", headers=H).json()["criteria"]["2"]]
    low = 1 if ai > 50 else 10
    r = client.put(f"/api/ideas/{a}/reviews/me", json={"phase": 2, "scores": {k: low for k in keys}, "submit": True,
                                                       "recommendation": "ACCEPT"}, headers=H)
    assert r.status_code == 200, r.text
    row = next(x for x in client.get("/api/finals/overview", headers=H).json()["rows"] if x["id"] == a)
    panel = row["p2_panel_avg"]
    assert row["final_score"] == pytest.approx(round(0.5 * ai + 0.5 * panel, 1))
    assert row["final_basis"] == "AI + panel" and any("differ" in d for d in row["discuss"])
    client.put("/api/settings", json={"final_ai_weight": 0.4, "final_min_reviews": 2, "disagreement_gap": 15,
                                      "hackathon_start": "", "stt_engine": "auto"}, headers=H)


def test_pieces():
    segs = media.parse_transcript(VTT)
    assert [s["start"] for s in segs] == [0, 4, 8] and "LLM" in segs[0]["text"]
    assert media.parse_transcript("[0s] hi\n[20s] there")[0]["end"] == 20
    assert media.windows([{"start": 0, "end": 5, "text": "a"}, {"start": 10, "end": 15, "text": "b"},
                          {"start": 60, "end": 65, "text": "c"}], 45)[0]["text"] == "a b"
    chunks = code_map.chunk_file("x.py", "import os\n\ndef a():\n    return 1\n\n\ndef b():\n    return 2\n",
                                 code_map.symbols("import os\n\ndef a():\n    return 1\n\n\ndef b():\n    return 2\n", ".py"))
    assert chunks[0]["start"] == 1 and chunks[-1]["end"] >= 8
    idx = Index([(1, "classify tickets with openai"), (2, "dockerfile base image"), (3, "routing time dropped minutes")])
    assert idx.search("ticket classification openai", k=1) == [1]
    assert media.fmt_t(75) == "01:15" and finals.normalize_steps(["score", "health"]) == ["health", "score"]
    with pytest.raises(ValueError):
        finals.normalize_steps(["nope"])
    from types import SimpleNamespace as NS
    vids = [NS(phase=2, kind="video", source=src, meta=meta) for src, meta in
            (("https://youtu.be/x", {}), ("https://cdn.example.com/demo.mp4?sig=1", {}),
             ("portal:video:demo.mp4", {"artifact": "video"}), ("https://drive/x", {"artifact": "video_link"}))]
    assert [v.source for v in finals._video_files(NS(attachments=vids))] == \
        ["https://cdn.example.com/demo.mp4?sig=1", "portal:video:demo.mp4"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_check_file_video(tmp_path):
    issues = finals.check_file("video", _video(tmp_path))
    assert any("12 seconds" in i["message"] for i in issues)
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    assert finals.check_file("code", bad)[0]["level"] == "error"
