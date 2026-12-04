"""Phase 2 helpers: unpack + profile the code, and the single-call scoring mode. The pipeline is in finals.py."""
from __future__ import annotations

import json
import logging

from pathlib import Path

from sqlalchemy import select

from .. import concurrency
from ..config import get_settings
from ..db import SessionLocal
from ..llm.factory import get_llm
from ..models import AIAssessment, Idea
from ..state import system_advance
from . import attachments, code_analysis, fields, jobs, prompts
from .phase1 import doc_wiki, extract_attachment, sha

log = logging.getLogger(__name__)


def _video_material(idea: Idea) -> str:
    v = (idea.p2_media or {}).get("video") or {}
    parts = []
    if v.get("segments"):
        parts.append(f"Transcript ({v.get('transcript_engine')}):\n" +
                     "\n".join(f"[{s['start']:.0f}s] {s['text']}" for s in v["segments"])[:40_000])
    tl = (idea.p2_media or {}).get("timeline") or {}
    if tl.get("summary"):
        parts.append(f"Timeline summary: {tl['summary']} (working system shown: {tl.get('working_system_shown')})")
    if not parts and any(a.kind == "video" for a in idea.attachments if a.phase == 2):
        parts.append("Video submitted but not analysed (no transcript). Panel must watch it.")
    if idea.video_url and not any(a.kind == "video" for a in idea.attachments if a.phase == 2):
        parts.append(f"Demo video link: {idea.video_url} (not downloadable; panel must watch it)")
    return "\n\n".join(parts) or "_No demo video or transcript provided._"


def analyse_code(db, idea: Idea) -> tuple[dict, str]:
    srcs = [a for a in idea.attachments if a.phase == 2 and a.kind == "code"]
    if not srcs:
        return {"error": "No source code submitted"}, "_No source code submitted._"
    # prefer an uploaded archive (portal or admin upload) over a repository link
    uploaded = [x for x in srcs if x.stored_path and x.fetch_status == "ok"]
    a = uploaded[-1] if uploaded else srcs[-1]
    dest = get_settings().data_dir / "repos" / str(idea.id)
    try:
        root = code_analysis.acquire(a.source, a.stored_path if a.fetch_status == "ok" else "", dest)
        prof = code_analysis.profile(root)
        prof["tree"] = code_analysis.tree(root)
        samples = code_analysis.sample_files(root, prof)
        a.fetch_status, a.fetch_error = "ok", ""
    except code_analysis.RepoError as e:
        a.fetch_status, a.fetch_error = "failed", str(e)
        prof, samples = {"error": str(e)}, f"_Source code could not be retrieved: {e}_"
    idea.code_profile = prof
    db.commit()
    return prof, samples


def score_single(db, idea: Idea) -> None:
    """Cheaper scoring mode: one call over deck, video transcript and sampled code (no per-criterion citations)."""
    root = get_settings().data_dir / "repos" / str(idea.id)
    prof = idea.code_profile or {}
    samples = code_analysis.sample_files(root, prof) if root.exists() and not prof.get("error") else \
        f"_Source code not available: {prof.get('error', 'not submitted')}_"
    crits = prompts.criteria(db, 2)
    pv = prompts.active(db, "eval_phase2")
    decks = [a for a in idea.attachments if a.phase == 2 and a.kind in ("ppt", "doc")]
    deck = "\n\n".join(f"### {a.filename}\n{a.wiki_md or a.extracted_md[:30_000]}" for a in decks) \
        or "_No presentation submitted._"
    phase1 = (f"Title: {idea.title}\nSummary: {idea.ai_summary}\nClaimed impact: {fields.by_role(idea, 'impact')}\n"
              f"Will build: {fields.by_role(idea, 'plan')}\nPhase 1 AI score: {idea.ai_score}")
    prof_view = {k: v for k, v in prof.items() if k != "tree"}
    user = prompts.render(pv.template, rubric=prompts.rubric_text(crits), phase1=phase1, deck=deck,
                          video=_video_material(idea),
                          code_profile=json.dumps(prof_view, indent=1) + "\n\nFile tree:\n" + prof.get("tree", ""),
                          code_samples=samples)
    llm = get_llm()
    data = llm.json(pv.system, user, prompts.eval_schema(crits), task="eval_phase2",
                    ctx={"text": deck + "\n" + _video_material(idea) + "\n" + samples, "code_profile": prof,
                         "salt": idea.project_id + "p2",
                         "criteria": [{"key": c.key, "name": c.name, "description": c.description} for c in crits]})
    scores = data.get("scores") or {}
    for v in scores.values():
        if isinstance(v, dict) and isinstance(v.get("score"), (int, float)):
            v["score"] = max(1, min(10, int(round(v["score"]))))
    total = prompts.weighted_score(scores, crits)
    idea.p2_scores, idea.p2_ai_score = scores, total
    idea.p2_confidence = data.get("confidence")
    idea.p2_summary = data.get("summary") or ""
    idea.p2_strengths, idea.p2_weaknesses = data.get("strengths") or [], data.get("weaknesses") or []
    idea.p2_promise_check, idea.p2_risks = data.get("promise_check") or [], data.get("risks") or []
    idea.p2_prompt_version = pv.label
    data["weighted_score"] = total
    db.add(AIAssessment(idea_id=idea.id, phase=2, prompt_version=pv.label, provider=llm.p.name,
                        model=llm.p.model, input_hash=sha(pv.label, user), score=total, result=data))
    if idea.status in ("FINAL_SUBMITTED", "AWAITING_FINAL", "SHORTLISTED"):
        system_advance(db, idea, "AI_EVALUATED", f"Evaluated with {pv.label}")
