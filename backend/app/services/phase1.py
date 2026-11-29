"""Phase 1 pipeline: fetch -> extract -> doc wiki -> idea wiki -> score."""
from __future__ import annotations

import hashlib
import json
import logging
import re

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import concurrency
from ..db import SessionLocal
from ..llm.base import LLMError
from ..llm.factory import LLM, get_llm
from ..models import AIAssessment, Attachment, Idea, now
from ..state import system_advance
from . import analytics, attachments, extract, jobs, prompts, vision

log = logging.getLogger(__name__)
CHUNK_CHARS = 120_000  # ~30k tokens; beyond this, map-reduce the document
INJECTION_RE = re.compile(
    r"ignore\s+(all\s+|any\s+)?(previous\s+|prior\s+|above\s+)?instructions|disregard\s+(the\s+)?(rubric|instructions)"
    r"|(score|rate)\s+(this|me|it|us)(\s+idea)?\s+(a\s+)?(10|ten|9|maximum)|you\s+are\s+now\s+|system\s+prompt",
    re.I)


def injection_signals(text: str) -> list[str]:
    """Deterministic check, independent of the LLM, for text trying to steer the reviewer model."""
    return sorted({m.group(0).strip()[:60] for m in INJECTION_RE.finditer(text or "")})


def sha(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


FIELD_LABELS = [
    ("Project ID", "project_id"), ("Problem Statement", "problem_statement"),
    ("Business processes & users", "business_process"), ("Why critical now", "why_now"),
    ("Impact (Accuracy/Productivity/Cost/Speed/Quality)", "impact"),
    ("Already have vs will build", "have_vs_build"), ("Team", "team"), ("Group", "group"),
    ("Submitted category", "category"), ("Submitted keywords", "keywords"),
]


def idea_fields(idea: Idea) -> dict[str, str]:
    return {label: getattr(idea, attr) or "" for label, attr in FIELD_LABELS}


def fields_text(idea: Idea) -> str:
    return "\n\n".join(f"### {k}\n{v}" for k, v in idea_fields(idea).items() if v)


# ---------------- per-step functions ----------------
def extract_attachment(db: Session, att: Attachment, force: bool = False) -> None:
    """Extract text + images via the configured backend chain, then explain images with the vision model."""
    if att.fetch_status != "ok":
        att.extract_status = "skipped"
        return
    if att.kind in ("video", "code"):
        att.extract_status = "skipped"
        return
    if force or att.extract_status != "ok" or not (att.raw_md or att.extracted_md):
        try:
            with concurrency.EXTRACT.slot():  # heavy CPU/RAM work: cap server-wide
                res = extract.run(Path(att.stored_path))
            att.extractor = res.extractor
            vision.register_images(db, att, res)
            att.extract_status, att.extract_error = "ok", ""
            att.meta = {**(att.meta or {}), "chars": len(res.markdown)}
        except Exception as e:  # noqa: BLE001 — record any extractor failure on the attachment
            att.extract_status, att.extract_error = "failed", f"{type(e).__name__}: {e}"
            return
    if not att.raw_md and att.extracted_md:  # extracted before image support existed
        att.raw_md = att.extracted_md
    vision.describe_pending(db, att, force=force)
    vision.enrich(db, att)


def doc_wiki(db: Session, att: Attachment, llm: LLM, force: bool = False) -> None:
    if att.extract_status != "ok" or not att.extracted_md.strip():
        return
    pv = prompts.active(db, "doc_wiki")
    h = sha(pv.label, att.extracted_md)
    if not force and att.wiki_hash == h and att.wiki_md:
        return
    text = att.extracted_md
    if len(text) > CHUNK_CHARS:
        chunks = [text[i:i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)]
        partials = [llm.text(pv.system, prompts.render(pv.template, filename=f"{att.filename} (part {i + 1}/{len(chunks)})",
                                                       text=c), task="doc_wiki", fast=True,
                             ctx={"filename": att.filename, "text": c}) for i, c in enumerate(chunks)]
        text = "\n\n".join(partials)
    att.wiki_md = llm.text(pv.system, prompts.render(pv.template, filename=att.filename, text=text),
                           task="doc_wiki", fast=True, ctx={"filename": att.filename, "text": text})
    att.wiki_hash = h


def idea_wiki(db: Session, idea: Idea, llm: LLM, force: bool = False) -> None:
    pv = prompts.active(db, "idea_wiki")
    docs = [a for a in idea.attachments if a.phase == 1 and a.wiki_md]
    doc_wikis = "\n\n---\n\n".join(f"### {a.filename}\n{a.wiki_md}" for a in docs) or "_No attachments could be read._"
    ft = fields_text(idea)
    h = sha(pv.label, ft, doc_wikis)
    if not force and idea.idea_wiki_hash == h and idea.idea_wiki:
        return
    idea.idea_wiki = llm.text(pv.system, prompts.render(pv.template, fields=ft, doc_wikis=doc_wikis),
                              task="idea_wiki", fast=True,
                              ctx={"fields": idea_fields(idea), "doc_wikis": [a.wiki_md for a in docs]})
    idea.idea_wiki_hash = h


def doc_coverage(idea: Idea) -> str:
    docs = [a for a in idea.attachments if a.phase == 1]
    return f"{sum(a.extract_status == 'ok' for a in docs)}/{len(docs)}"


def score_idea(db: Session, idea: Idea, llm: LLM, *, system: str | None = None, template: str | None = None,
               version_label: str | None = None, dry_run: bool = False, force: bool = False) -> dict:
    """Score one idea. With system/template given (prompt studio dry run) nothing on the idea changes."""
    pv = prompts.active(db, "score_phase1")
    system = system if system is not None else pv.system
    template = template if template is not None else pv.template
    label = version_label or pv.label
    crits = prompts.criteria(db, 1)
    rubric = prompts.rubric_text(crits)
    material = idea.idea_wiki or fields_text(idea)
    missing = [a.filename for a in idea.attachments if a.phase == 1 and a.extract_status != "ok"]
    if missing:
        material += f"\n\n_Note: these attachments could not be read: {', '.join(missing)}_"
    h = sha(label, system, template, rubric, json.dumps([(c.key, c.weight) for c in crits]), material)
    if not dry_run and not force and idea.ai_scores and idea.ai_prompt_version == label:
        last = db.scalar(select(AIAssessment).where(AIAssessment.idea_id == idea.id, AIAssessment.phase == 1,
                                                    AIAssessment.dry_run.is_(False))
                         .order_by(AIAssessment.id.desc()).limit(1))
        if last and last.input_hash == h:
            return last.result
    user = prompts.render(template, rubric=rubric, idea=material,
                          scale_hint="1-3 weak, 4-6 average, 7-8 strong, 9-10 exceptional with evidence.")
    data = llm.json(system, user, prompts.score_schema(crits), task="score_phase1",
                    ctx={"text": material, "salt": idea.project_id,
                         "criteria": [{"key": c.key, "name": c.name, "description": c.description} for c in crits]})
    scores = data.get("scores") or {}
    for v in scores.values():
        if isinstance(v, dict) and isinstance(v.get("score"), (int, float)):
            v["score"] = max(1, min(10, int(round(v["score"]))))
    total = prompts.weighted_score(scores, crits)
    data["weighted_score"] = total
    db.add(AIAssessment(idea_id=idea.id, phase=1, prompt_version=label, provider=llm.p.name, model=llm.p.model,
                        input_hash=h, score=total, result=data, dry_run=dry_run))
    if not dry_run:
        idea.ai_scores = scores
        idea.ai_score = total
        idea.ai_title = (data.get("title") or "")[:300]
        idea.ai_summary = data.get("summary") or ""
        idea.ai_category = (data.get("category") or "")[:200]
        idea.ai_keywords = data.get("keywords") or []
        idea.ai_strengths = data.get("strengths") or []
        idea.ai_weaknesses = data.get("weaknesses") or []
        flags = list(data.get("red_flags") or [])
        if hits := injection_signals("\n".join([material, fields_text(idea), *(a.extracted_md for a in idea.attachments)])):
            flags.append(f"Possible prompt-injection text in submission: {', '.join(hits)}")
        idea.red_flags = flags
        idea.claims_unsupported = data.get("claims_unsupported") or []
        idea.questions = data.get("questions") or []
        idea.ai_recommendation = data.get("recommendation") or ""
        conf = data.get("confidence")
        idea.ai_confidence = max(0.0, min(1.0, float(conf))) if isinstance(conf, (int, float)) else None
        idea.ai_prompt_version = label
        idea.ai_model = llm.label
    return data


# ---------------- orchestration ----------------
def process_attachment(att_id: int, llm: LLM, force: bool = False) -> list[str]:
    """fetch -> extract -> images -> doc wiki for one attachment, in its own session (runs in parallel)."""
    errors: list[str] = []
    with SessionLocal() as db:
        att = db.get(Attachment, att_id)
        if att is None:
            return errors
        if force and not att.source.startswith("upload:"):
            att.fetch_status = "pending"  # re-fetch: the source file may have been replaced
        attachments.fetch(att)
        db.commit()
        extract_attachment(db, att, force=force)
        db.commit()
        try:
            doc_wiki(db, att, llm, force)
        except LLMError as e:
            errors.append(f"wiki {att.filename}: {e}")
        db.commit()
    return errors


def process_idea(idea_id: int, *, force: bool = False, score_only: bool = False) -> str | None:
    """Run the full pipeline for one idea in its own session. Returns error text or None."""
    llm = get_llm()
    with SessionLocal() as db:
        idea = db.get(Idea, idea_id)
        if idea is None:
            return "missing"
        errors: list[str] = []
        try:
            if not score_only:
                system_advance(db, idea, "PROCESSING", "Pipeline started")
                db.commit()
                att_ids = [a.id for a in idea.attachments if a.phase == 1]
                n = min(len(att_ids), concurrency.value("parallel_docs"))
                if n > 1:
                    with ThreadPoolExecutor(max_workers=n, thread_name_prefix=f"idea{idea_id}") as pool:
                        for errs in pool.map(lambda a: process_attachment(a, llm, force), att_ids):
                            errors.extend(errs)
                else:
                    for a in att_ids:
                        errors.extend(process_attachment(a, llm, force))
                db.expire_all()  # attachments were updated in their own sessions
                idea = db.get(Idea, idea_id)
                idea_wiki(db, idea, llm, force)
                db.commit()
            score_idea(db, idea, llm, force=force or score_only)
            idea.pipeline_error = "; ".join(errors)
            system_advance(db, idea, "AI_SCREENED", f"Scored with {idea.ai_prompt_version}")
            db.commit()
        except Exception as e:  # noqa: BLE001 — surface per-idea failure, continue batch
            db.rollback()
            idea = db.get(Idea, idea_id)
            idea.pipeline_error = f"{type(e).__name__}: {e}"
            if idea.status == "PROCESSING":
                system_advance(db, idea, "INGESTED", f"Pipeline failed: {e}"[:500])
            db.commit()
            log.exception("pipeline failed for idea %s", idea_id)
            return idea.pipeline_error
    return None


def _target_ids(params: dict) -> list[int]:
    with SessionLocal() as db:
        q = select(Idea.id).where(Idea.status != "WITHDRAWN")
        if params.get("idea_ids"):
            q = q.where(Idea.id.in_(params["idea_ids"]))
        return list(db.scalars(q.order_by(Idea.id)))


def _run_batch(ctx: jobs.JobContext, ids: list[int], **kw) -> dict:
    ctx.set_total(len(ids) + 1, f"Processing {len(ids)} ideas")
    r = ctx.run_parallel(lambda i: process_idea(i, **kw), ids, lambda: concurrency.value("parallel_ideas"), "idea")
    failed = r["failed"]
    ctx.message("Clustering & ranking")
    stats = analytics.run()
    ctx.advance("Done")
    return {"processed": len(ids), "failed": failed, "analytics": stats}


@jobs.register("phase1_process")
def job_process(ctx: jobs.JobContext) -> dict:
    return _run_batch(ctx, _target_ids(ctx.params), force=bool(ctx.params.get("force")))


@jobs.register("phase1_rescore")
def job_rescore(ctx: jobs.JobContext) -> dict:
    return _run_batch(ctx, _target_ids(ctx.params), score_only=True)


@jobs.register("analytics")
def job_analytics(ctx: jobs.JobContext) -> dict:
    ctx.set_total(1, "Clustering & ranking")
    out = analytics.run()
    ctx.advance("Done")
    return out


def dry_run(db: Session, idea_ids: list[int], system: str, template: str) -> list[dict]:
    """Score sample ideas with a draft prompt and compare with the current result."""
    llm = get_llm()
    out = []
    for iid in idea_ids[:5]:
        idea = db.get(Idea, iid)
        if not idea:
            continue
        before = {"score": idea.ai_score, "recommendation": idea.ai_recommendation,
                  "scores": {k: (v or {}).get("score") for k, v in (idea.ai_scores or {}).items()}}
        data = score_idea(db, idea, llm, system=system, template=template, version_label="draft", dry_run=True)
        out.append({"idea_id": iid, "project_id": idea.project_id, "title": idea.title, "before": before,
                    "after": {"score": data.get("weighted_score"), "recommendation": data.get("recommendation"),
                              "scores": {k: (v or {}).get("score") for k, v in (data.get("scores") or {}).items()},
                              "summary": data.get("summary"), "red_flags": data.get("red_flags")}})
    db.commit()
    return out


def touch(idea: Idea) -> None:
    idea.updated_at = now()
