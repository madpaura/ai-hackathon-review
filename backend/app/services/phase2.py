"""Phase 2: final-submission artifacts -> evaluator agent -> scores with evidence."""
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
from . import attachments, code_analysis, jobs, prompts
from .phase1 import doc_wiki, extract_attachment, sha

log = logging.getLogger(__name__)


def transcribe(path: Path) -> tuple[str, str]:
    """Optional local speech-to-text. Returns (text, engine) or ('', reason)."""
    try:
        from faster_whisper import WhisperModel  # type: ignore
        model = WhisperModel("base", compute_type="int8")
        segs, _ = model.transcribe(str(path))
        return "\n".join(f"[{s.start:.0f}s] {s.text.strip()}" for s in segs), "faster-whisper"
    except ImportError:
        pass
    try:
        import whisper  # type: ignore
        res = whisper.load_model("base").transcribe(str(path))
        return res.get("text", ""), "whisper"
    except ImportError:
        return "", "no transcriber installed (pip install faster-whisper)"


def _video_material(idea: Idea) -> str:
    parts = []
    for a in idea.attachments:
        if a.phase != 2:
            continue
        if a.kind == "transcript" and a.extracted_md:
            parts.append(f"Transcript ({a.filename}):\n{a.extracted_md[:40_000]}")
        elif a.kind == "video":
            t = (a.meta or {}).get("transcript")
            if t:
                parts.append(f"Auto-transcript of {a.filename} ({a.meta.get('transcriber')}):\n{t[:40_000]}")
            else:
                parts.append(f"Video {a.filename or a.source}: not analysed "
                             f"({(a.meta or {}).get('transcriber', 'no transcript')}). Panel must watch it.")
    if idea.video_url and not any(a.kind == "video" for a in idea.attachments if a.phase == 2):
        parts.append(f"Demo video link: {idea.video_url} (not downloadable; panel must watch it)")
    return "\n\n".join(parts) or "_No demo video or transcript provided._"


def prepare_artifacts(db, idea: Idea) -> None:
    llm = get_llm()
    for a in [a for a in idea.attachments if a.phase == 2]:
        if a.kind == "code" and a.source.startswith(("http://", "https://", "git@", "ssh://")) and \
                not a.source.lower().endswith((".zip", ".tar.gz", ".tgz")):
            continue  # git remote; handled by code step
        attachments.fetch(a)
        if a.kind in ("ppt", "doc", "transcript"):
            extract_attachment(db, a)
            doc_wiki(db, a, llm)
        elif a.kind == "video" and a.fetch_status == "ok" and not (a.meta or {}).get("transcript"):
            text, engine = transcribe(Path(a.stored_path))
            a.meta = {**(a.meta or {}), "transcript": text, "transcriber": engine}
        db.commit()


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


def evaluate_idea(idea_id: int, force: bool = False) -> str | None:
    with SessionLocal() as db:
        idea = db.get(Idea, idea_id)
        try:
            prepare_artifacts(db, idea)
            prof, samples = analyse_code(db, idea)
            crits = prompts.criteria(db, 2)
            pv = prompts.active(db, "eval_phase2")
            decks = [a for a in idea.attachments if a.phase == 2 and a.kind in ("ppt", "doc")]
            deck = "\n\n".join(f"### {a.filename}\n{a.wiki_md or a.extracted_md[:30_000]}" for a in decks) \
                or "_No presentation submitted._"
            phase1 = (f"Title: {idea.title}\nSummary: {idea.ai_summary}\nClaimed impact: {idea.impact}\n"
                      f"Will build: {idea.have_vs_build}\nPhase 1 AI score: {idea.ai_score}")
            prof_view = {k: v for k, v in prof.items() if k != "tree"}
            user = prompts.render(pv.template, rubric=prompts.rubric_text(crits), phase1=phase1, deck=deck,
                                  video=_video_material(idea),
                                  code_profile=json.dumps(prof_view, indent=1) + "\n\nFile tree:\n" + prof.get("tree", ""),
                                  code_samples=samples)
            h = sha(pv.label, user)
            if not force and idea.p2_prompt_version == pv.label and idea.p2_scores:
                last = db.scalar(select(AIAssessment).where(AIAssessment.idea_id == idea.id, AIAssessment.phase == 2)
                                 .order_by(AIAssessment.id.desc()).limit(1))
                if last and last.input_hash == h:
                    return None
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
            idea.p2_summary = data.get("summary") or ""
            idea.p2_strengths, idea.p2_weaknesses = data.get("strengths") or [], data.get("weaknesses") or []
            idea.p2_promise_check, idea.p2_risks = data.get("promise_check") or [], data.get("risks") or []
            if prof.get("secrets_found"):
                idea.p2_risks = idea.p2_risks + [f"Possible secret in {s['file']} ({s['type']})" for s in prof["secrets_found"][:5]]
            idea.p2_prompt_version = pv.label
            data["weighted_score"] = total
            db.add(AIAssessment(idea_id=idea.id, phase=2, prompt_version=pv.label, provider=llm.p.name,
                                model=llm.p.model, input_hash=h, score=total, result=data))
            if idea.status in ("FINAL_SUBMITTED", "AWAITING_FINAL", "SHORTLISTED"):
                system_advance(db, idea, "AI_EVALUATED", f"Evaluated with {pv.label}")
            db.commit()
        except Exception as e:  # noqa: BLE001
            db.rollback()
            log.exception("phase2 evaluation failed for %s", idea_id)
            idea = db.get(Idea, idea_id)
            idea.pipeline_error = f"Phase 2: {type(e).__name__}: {e}"
            db.commit()
            return idea.pipeline_error
    return None


def rank_phase2() -> None:
    with SessionLocal() as db:
        ideas = list(db.scalars(select(Idea).where(Idea.p2_ai_score.is_not(None)).order_by(Idea.p2_ai_score.desc())))
        for r, i in enumerate(ideas, 1):
            i.p2_rank = r
        db.commit()


@jobs.register("phase2_evaluate")
def job_evaluate(ctx: jobs.JobContext) -> dict:
    with SessionLocal() as db:
        q = select(Idea.id).where(Idea.status.in_(["FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW"]))
        if ctx.params.get("idea_ids"):
            q = select(Idea.id).where(Idea.id.in_(ctx.params["idea_ids"]))
        ids = list(db.scalars(q))
    ctx.set_total(len(ids), f"Evaluating {len(ids)} final submissions")
    force = bool(ctx.params.get("force"))
    try:
        with SessionLocal() as db:
            labels = {i: p for i, p in db.execute(select(Idea.id, Idea.project_id).where(Idea.id.in_(ids)))}
        r = ctx.run_parallel(lambda i: evaluate_idea(i, force), ids, lambda: concurrency.value("parallel_eval"),
                             "submission", labels=labels)
    finally:
        rank_phase2()  # keep the leaderboard consistent with whatever was evaluated, even on cancel
    failed = r["failed"]
    return {"evaluated": len(ids), "failed": failed}
