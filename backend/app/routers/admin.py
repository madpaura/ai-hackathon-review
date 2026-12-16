"""Imports, pipeline jobs, prompts & rubric, settings, dashboard, export, audit, saved views."""
from __future__ import annotations

import re
import statistics
from datetime import datetime
import tempfile
import uuid
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .. import settings_store
from ..auth import get_current_user, require_admin, require_reviewer
from ..config import get_settings
from ..db import get_db
from ..llm.base import LLMError
from ..llm.factory import PROVIDERS, build_provider
from ..models import (AuditEvent, Criterion, Idea, ImportBatch, Job, JobLog, LLMUsage, PromptVersion, Review,
                      ReviewAssignment, SavedView, Transition, User)
from ..services import cleanup, export, extract, finals, github, ingest, jobs, panel, phase1, prompts, reference
from ..services.extract import docling_available

router = APIRouter(prefix="/api", tags=["admin"])


# ---------------- imports ----------------
def _upload_dir() -> Path:
    d = get_settings().data_dir / "imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/imports/preview")
async def import_preview(file: UploadFile = File(...), db: Session = Depends(get_db),
                         _: User = Depends(require_reviewer)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm", ".xls", ".csv"):
        raise HTTPException(400, "Upload an .xlsx or .csv file")
    token = uuid.uuid4().hex
    path = _upload_dir() / f"{token}{suffix}"
    path.write_bytes(await file.read())
    try:
        result = ingest.preview(db, path, ingest.existing_ids(db))
        df = ingest.read_table(path)
    except Exception as e:  # noqa: BLE001 — return parse errors to the UI
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read file: {e}") from e
    # every column gets a suggestion: the page lists the ones not mapped to a portal field
    cols = [h for h in result["headers"] if h != result["mapping"].get("project_id")]
    result["reference"] = reference.suggest(db, cols, {h: list(df[h].astype(str)) for h in cols})
    return {"token": f"{token}{suffix}", "filename": file.filename, **result}


class CommitIn(BaseModel):
    token: str
    filename: str = ""
    mapping: dict[str, str | None]
    auto_process: bool = True
    pipeline_steps: list[str] | None = None  # None = full pipeline
    reference_columns: list[dict] = []  # [{header, keep, field_key?, label, kind, hide_blind, admin_only, show_ai}]
    replace_reference: bool = False  # admin only: overwrite kept values that differ in this file (logged)


@router.post("/imports/commit")
def import_commit(body: CommitIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    if "/" in body.token or ".." in body.token:
        raise HTTPException(400, "Bad token")
    try:
        steps = phase1.normalize_steps(body.pipeline_steps)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if body.replace_reference and user.role != "admin":
        raise HTTPException(403, "Only admins can replace kept reference values")
    path = _upload_dir() / body.token
    if not path.exists():
        raise HTTPException(404, "Upload expired; preview again")
    stats = reference.new_stats()
    try:
        batch = ingest.commit(db, path, body.mapping, user, body.filename or body.token,
                              ref_columns=body.reference_columns, replace_refs=body.replace_reference, ref_stats=stats)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.add(AuditEvent(actor_name=user.username, action="import", target=batch.filename,
                      details={"rows": batch.rows, "created": batch.created, "updated": batch.updated}))
    db.commit()
    job = None
    if body.auto_process:
        ids = list(db.scalars(select(Idea.id).where(Idea.import_batch_id == batch.id)))
        if ids:  # an empty list would mean "every idea" to the pipeline
            job = jobs.submit("phase1_process", {"idea_ids": ids, "steps": steps}, user.username)
    return {"batch_id": batch.id, "rows": batch.rows, "created": batch.created, "updated": batch.updated,
            "issues": batch.issues, "job_id": job.id if job else None,
            "reference": {k: stats[k] for k in ("filled", "unchanged", "kept", "replaced", "conflicts")}}


@router.get("/imports")
def list_imports(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    counts = dict(db.execute(select(Idea.import_batch_id, func.count()).group_by(Idea.import_batch_id)).all())
    return [{"id": b.id, "filename": b.filename, "rows": b.rows, "created": b.created, "updated": b.updated,
             "issues": len(b.issues or []), "by": b.created_by, "at": b.created_at.isoformat(),
             "ideas_now": counts.get(b.id, 0)}
            for b in db.scalars(select(ImportBatch).order_by(ImportBatch.id.desc()).limit(50))]


# ---------------- removing ideas (development iterations) ----------------
@router.get("/data/status")
def data_status(db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    # deleting stays admin-only, so only admins are told it is available
    return {"delete_allowed": cleanup.allowed() and user.role == "admin",
            "ideas": db.scalar(select(func.count()).select_from(Idea)) or 0}


class DeleteIn(BaseModel):
    ids: list[int] = Field(default_factory=list)
    confirm: str = ""


def _after_delete(user: User, db: Session, out: dict) -> dict:
    remaining = db.scalar(select(func.count()).select_from(Idea)) or 0
    out["remaining"] = remaining
    if remaining and out["deleted"]:
        out["analytics_job"] = jobs.submit("analytics", {}, user.username).id  # re-rank / re-cluster the rest
    return out


@router.post("/ideas/delete")
def delete_selected(body: DeleteIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    cleanup.require_allowed()
    if not body.ids:
        raise HTTPException(400, "No ideas selected")
    expected = f"DELETE {len(body.ids)}"
    if body.confirm.strip() != expected:
        raise HTTPException(400, f"Type {expected} to confirm")
    cleanup.require_no_running_jobs(db)
    return _after_delete(user, db, cleanup.delete_ideas(db, body.ids, user, "selected"))


@router.post("/imports/{batch_id}/delete")
def delete_import(batch_id: int, body: DeleteIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    cleanup.require_allowed()
    b = db.get(ImportBatch, batch_id)
    if not b:
        raise HTTPException(404, "Import not found")
    ids = list(db.scalars(select(Idea.id).where(Idea.import_batch_id == batch_id)))
    expected = f"DELETE {len(ids)}"
    if body.confirm.strip() != expected:
        raise HTTPException(400, f"Type {expected} to confirm")
    cleanup.require_no_running_jobs(db)
    if not ids:
        db.delete(b)
        db.commit()
        return _after_delete(user, db, {"deleted": 0, "backup": None})
    return _after_delete(user, db, cleanup.delete_ideas(db, ids, user, f"import:{b.filename}"))


@router.post("/ideas/delete-all")
def delete_all(body: DeleteIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    cleanup.require_allowed()
    if body.confirm.strip() != "DELETE ALL IDEAS":
        raise HTTPException(400, "Type DELETE ALL IDEAS to confirm")
    cleanup.require_no_running_jobs(db)
    ids = list(db.scalars(select(Idea.id)))
    out = cleanup.delete_ideas(db, ids, user, "all") if ids else {"deleted": 0, "backup": None}
    for b in db.scalars(select(ImportBatch)):  # fresh start: clear the import history as well
        db.delete(b)
    db.commit()
    return _after_delete(user, db, out)


# ---------------- pipeline & jobs ----------------
class PipelineIn(BaseModel):
    idea_ids: list[int] | None = None
    force: bool = False
    steps: list[str] | None = None  # phase1 only; None = every step
    scope: str = "all"  # phase1: all | unscored | errors


@router.get("/pipeline/options")
def pipeline_options(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    """Steps, presets and how much of each step's output already exists, so admins can skip what is done."""
    ideas = list(db.scalars(select(Idea).where(Idea.status != "WITHDRAWN")))
    docs = [a for i in ideas for a in i.attachments if a.phase == 1]
    readable = [a for a in docs if a.kind not in ("video", "code")]
    return {
        "steps": [{"key": k, "label": v} for k, v in phase1.STEPS.items()],
        "presets": [{"key": k, **v} for k, v in phase1.PRESETS.items()],
        "scopes": [{"key": k, "label": v} for k, v in phase1.SCOPES.items()],
        "status": {
            "ideas": len(ideas),
            "docs": len(docs), "fetched": sum(a.fetch_status == "ok" for a in docs),
            "readable_docs": len(readable), "extracted": sum(a.extract_status == "ok" for a in readable),
            "doc_wikis": sum(bool(a.wiki_md) for a in readable),
            "idea_wikis": sum(bool(i.idea_wiki) for i in ideas),
            "scored": sum(i.ai_score is not None for i in ideas),
            "themed": sum(bool(i.cluster_label) for i in ideas),
            "similarity": sum(bool(i.similar) for i in ideas),
            "errors": sum(bool(i.pipeline_error) or any(a.phase == 1 and "failed" in (a.fetch_status, a.extract_status)
                                                          for a in i.attachments) for i in ideas),
        },
    }


@router.post("/pipeline/{kind}")
def run_pipeline(kind: str, body: PipelineIn, user: User = Depends(require_reviewer)):
    kinds = {"phase1": "phase1_process", "rescore": "phase1_rescore", "analytics": "analytics",
             "phase2": "phase2_evaluate"}
    if kind not in kinds:
        raise HTTPException(404, f"Unknown pipeline {kind}")
    if body.scope not in phase1.SCOPES:
        raise HTTPException(400, f"scope must be one of {', '.join(phase1.SCOPES)}")
    params = body.model_dump()
    try:
        if kind == "phase1":
            params["steps"] = phase1.normalize_steps(body.steps)
        elif kind == "phase2":
            params["steps"] = finals.normalize_steps(body.steps)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    job = jobs.submit(kinds[kind], params, user.username)
    return {"job_id": job.id}


def job_out(j: Job) -> dict:
    return {"id": j.id, "kind": j.kind, "status": j.status, "progress": j.progress, "total": j.total,
            "message": j.message, "error": j.error[:2000], "result": j.result, "created_by": j.created_by,
            "created_at": j.created_at.isoformat(), "finished_at": j.finished_at.isoformat() if j.finished_at else None}


@router.get("/jobs")
def list_jobs(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """The latest 30 jobs, plus any older job that is still running or paused."""
    rows = list(db.scalars(select(Job).order_by(Job.id.desc()).limit(30)))
    ids = {j.id for j in rows}
    rows += [j for j in db.scalars(select(Job).where(Job.status.in_(jobs.BUSY)).order_by(Job.id.desc()))
             if j.id not in ids]
    rows.sort(key=lambda j: -j.id)
    counts: dict[int, dict[str, int]] = {}
    for jid, level, n in db.execute(select(JobLog.job_id, JobLog.level, func.count())
                                    .where(JobLog.job_id.in_([j.id for j in rows])).group_by(JobLog.job_id, JobLog.level)):
        counts.setdefault(jid, {})[level] = n
    return [{**job_out(j), "log_counts": counts.get(j.id, {})} for j in rows]


@router.get("/jobs/{job_id}/logs")
def job_logs(job_id: int, after: int = 0, level: str = "all", limit: int = 1000,
             db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    """Log lines of a job after line id `after` (for live tailing). level: all | warning (warnings + errors) | error."""
    if not db.get(Job, job_id):
        raise HTTPException(404, "Job not found")
    q = select(JobLog).where(JobLog.job_id == job_id, JobLog.id > after)
    if level == "warning":
        q = q.where(JobLog.level.in_(["warning", "error"]))
    elif level == "error":
        q = q.where(JobLog.level == "error")
    rows = list(db.scalars(q.order_by(JobLog.id).limit(max(1, min(limit, 5000)))))
    return [{"id": r.id, "ts": r.ts.isoformat(), "level": r.level, "message": r.message} for r in rows]


@router.get("/jobs/{job_id}")
def get_job(job_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    j = db.get(Job, job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return job_out(j)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: User = Depends(require_reviewer)):
    jobs.cancel(job_id, user.username)
    return {"ok": True}


@router.post("/jobs/{job_id}/pause")
def pause_job(job_id: int, user: User = Depends(require_reviewer)):
    """Items in progress finish, nothing new starts; the job waits as paused until resumed."""
    if not jobs.pause(job_id, user.username):
        raise HTTPException(409, "Only a queued or running job can be paused")
    return {"ok": True}


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: int, user: User = Depends(require_reviewer)):
    try:
        if not jobs.resume(job_id, user.username):
            raise HTTPException(409, "Only a paused job can be resumed")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@router.post("/jobs/pause-all")
def pause_all(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Pause every queued or running job, e.g. before restarting the server to deploy a new version."""
    ids = list(db.scalars(select(Job.id).where(Job.status.in_(["queued", "running"]))))
    n = sum(jobs.pause(i, user.username) for i in ids)
    db.add(AuditEvent(actor_name=user.username, action="jobs.pause_all", details={"jobs": ids}))
    db.commit()
    return {"paused": n}


@router.post("/jobs/resume-all")
def resume_all(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    ids = list(db.scalars(select(Job.id).where(Job.status == "paused").order_by(Job.id)))
    n, errors = 0, {}
    for i in ids:
        try:
            n += jobs.resume(i, user.username)
        except ValueError as e:
            errors[i] = str(e)
    db.add(AuditEvent(actor_name=user.username, action="jobs.resume_all", details={"jobs": ids}))
    db.commit()
    return {"resumed": n, "errors": errors}


# ---------------- prompts & rubric ----------------
def pv_out(p: PromptVersion) -> dict:
    return {"id": p.id, "key": p.key, "version": p.version, "system": p.system, "template": p.template,
            "notes": p.notes, "active": p.active, "created_by": p.created_by, "created_at": p.created_at.isoformat()}


@router.get("/prompts")
def list_prompts(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    out = []
    for key, d in prompts.DEFAULTS.items():
        versions = list(db.scalars(select(PromptVersion).where(PromptVersion.key == key)
                                   .order_by(PromptVersion.version.desc())))
        stage, section, name = prompts.PROMPT_META.get(key, ("curate", "Other", key.replace("_", " ")))
        out.append({"key": key, "description": d["description"], "placeholders": d["placeholders"],
                    "stage": stage, "section": section, "name": name,
                    "versions": [pv_out(v) for v in versions]})
    return out


@router.get("/prompt-stages")
def prompt_stages(_: User = Depends(get_current_user)):
    return [{"key": k, "label": label, "description": desc} for k, (label, desc) in prompts.STAGES.items()]


class PromptIn(BaseModel):
    system: str = Field(min_length=10)
    template: str = Field(min_length=10)
    notes: str = ""
    activate: bool = True


@router.post("/prompts/{key}/versions")
def new_prompt_version(key: str, body: PromptIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    try:
        pv = prompts.create_version(db, key, body.system, body.template, body.notes, user.username, body.activate)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return pv_out(pv)


@router.post("/prompts/{key}/activate/{version}")
def activate_prompt(key: str, version: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    prompts.get_version(db, key, version)
    prompts.set_active(db, key, version, user.username)
    return {"ok": True}


class DryRunIn(BaseModel):
    system: str
    template: str
    idea_ids: list[int] = Field(min_length=1, max_length=5)


@router.post("/prompts/score_phase1/dry-run")
def dry_run(body: DryRunIn, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    try:
        return phase1.dry_run(db, body.idea_ids, body.system, body.template)
    except LLMError as e:
        raise HTTPException(502, str(e)) from e


class CriterionIn(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    name: str
    description: str = ""
    weight: float = Field(ge=0, le=100)
    active: bool = True


@router.get("/rubric/{phase}")
def get_rubric(phase: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(Criterion).where(Criterion.phase == phase).order_by(Criterion.order))
    return [{"id": c.id, "key": c.key, "name": c.name, "description": c.description, "weight": c.weight,
             "active": c.active} for c in rows]


@router.put("/rubric/{phase}")
def put_rubric(phase: int, body: list[CriterionIn], db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    if phase not in (1, 2):
        raise HTTPException(400, "phase must be 1 or 2")
    if not any(c.active and c.weight > 0 for c in body):
        raise HTTPException(400, "At least one active criterion with weight > 0 is required")
    if len({c.key for c in body}) != len(body):
        raise HTTPException(400, "Criterion keys must be unique")
    existing = {c.key: c for c in db.scalars(select(Criterion).where(Criterion.phase == phase))}
    for i, c in enumerate(body):
        row = existing.pop(c.key, None) or Criterion(phase=phase, key=c.key)
        row.name, row.description, row.weight, row.active, row.order = c.name, c.description, c.weight, c.active, i
        db.add(row)
    for leftover in existing.values():
        leftover.active = False
    db.add(AuditEvent(actor_name=user.username, action="rubric.update", target=f"phase{phase}",
                      details={"criteria": [c.model_dump() for c in body]}))
    db.commit()
    return get_rubric(phase, db, user)


# ---------------- settings ----------------
@router.get("/settings")
def get_app_settings(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"values": settings_store.all_settings(db), "providers": list(PROVIDERS),
            "docling": docling_available(), "backends": extract.BACKENDS}


@router.put("/settings")
def put_app_settings(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    if "llm_provider" in body and body["llm_provider"] not in PROVIDERS:
        raise HTTPException(400, f"llm_provider must be one of {PROVIDERS}")
    if body.get("vision_provider") and body["vision_provider"] not in PROVIDERS:
        raise HTTPException(400, f"vision_provider must be blank or one of {PROVIDERS}")
    if "extractor_chain" in body:
        chain = body["extractor_chain"]
        if not isinstance(chain, list) or any(c not in extract.BACKENDS for c in chain) or not chain:
            raise HTTPException(400, f"extractor_chain must be a non-empty list of {list(extract.BACKENDS)}")
    if body.get("image_mode") not in (None, "vision", "off"):
        raise HTTPException(400, "image_mode must be vision or off")
    for k in ("mineru_command", "custom_command"):
        if body.get(k) and ("{input}" not in body[k]):
            raise HTTPException(400, f"{k} must contain {{input}}")
    if body.get("stt_engine") not in (None, "auto", "faster-whisper", "openai", "off", "mock"):
        raise HTTPException(400, "stt_engine must be auto, faster-whisper, openai or off")
    if body.get("eval_mode") not in (None, "per_criterion", "single"):
        raise HTTPException(400, "eval_mode must be per_criterion or single")
    for k, lo, hi in (("final_ai_weight", 0, 1), ("disagreement_gap", 0, 100), ("final_min_reviews", 0, 20),
                      ("video_max_frames", 1, 200), ("video_scene_threshold", 0.01, 1), ("code_read_budget", 5000, 2_000_000),
                      ("code_max_modules", 1, 50)):
        if body.get(k) is not None:
            try:
                v = float(body[k])
            except (TypeError, ValueError) as e:
                raise HTTPException(400, f"{k} must be a number") from e
            if not lo <= v <= hi:
                raise HTTPException(400, f"{k} must be between {lo} and {hi}")
    for k in ("hackathon_start", "hackathon_end"):
        if body.get(k):
            try:
                datetime.fromisoformat(str(body[k]))
            except ValueError as e:
                raise HTTPException(400, f"{k} must be a date like 2026-03-01") from e
    if "github_host" in body:
        body["github_host"] = github.normalize_host(body["github_host"])
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", body["github_host"]):
            raise HTTPException(400, "github_host must be a host name such as github.com or github.example.com")
    if "custom_http_auth" in body:
        settings_store.set_secret(db, "custom_http_auth", body.pop("custom_http_auth") or "")
    audit = dict(body)
    if "github_token" in body:
        tok = (body.pop("github_token") or "").strip()
        settings_store.set_secret(db, "github_token", tok)
        audit.pop("github_token")
        audit["github_token"] = "(replaced)" if tok else "(removed)"
    settings_store.set_many(db, body)
    db.add(AuditEvent(actor_name=user.username, action="settings.update", details=audit))
    db.commit()
    return settings_store.all_settings(db)


# ---------------- GitHub token (private repositories) ----------------
@router.get("/github/status")
def github_status(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    h = github.host(db)
    return {"host": h, "api_url": github.api_base(h), "token_set": bool(github.token(db))}


class GithubTestIn(BaseModel):
    token: str = Field(default="", max_length=500)   # blank: test the saved token
    host: str = Field(default="", max_length=200)    # blank: the saved host
    repo: str = Field(default="", max_length=500)    # optional org/repo or URL to check access to


@router.post("/github/test")
def github_test(body: GithubTestIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    h = github.normalize_host(body.host) if body.host.strip() else github.host(db)
    return github.test(body.token.strip() or github.token(db), h, body.repo)


@router.get("/extraction/status")
def extraction_status(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    vp = settings_store.get("vision_provider", db) or settings_store.get("llm_provider", db)
    return {"backends": extract.availability(),
            "custom_http_auth_set": bool(settings_store.get_secret("custom_http_auth", db)),
            "vision": {"provider": vp, "model": settings_store.get("vision_model", db) or "(provider default)",
                       "mode": settings_store.get("image_mode", db)}}


@router.post("/extraction/test")
async def extraction_test(file: UploadFile = File(...), _: User = Depends(require_admin)):
    """Run the configured chain on a sample file (no vision calls) to see what each backend produces."""
    import asyncio
    suffix = Path(file.filename or "x").suffix.lower()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / f"sample{suffix}"
        p.write_bytes(await file.read())
        try:
            res = await asyncio.to_thread(extract.run, p)
        except extract.ExtractError as e:
            return {"ok": False, "error": str(e)}
    from ..services.extractors.base import normalize
    imgs = []
    for img in res.images[:60]:
        n = normalize(img, min_px=int(settings_store.get("image_min_px") or 80))
        imgs.append({"location": img.location, "source": img.source, "width": n.width, "height": n.height,
                     "skip": n.skip_reason})
    return {"ok": True, "extractor": res.extractor, "notes": res.notes, "chars": len(res.markdown),
            "markdown": res.markdown[:20000], "images": imgs, "image_count": len(res.images)}


@router.post("/settings/test-llm")
def test_llm(_: User = Depends(require_admin)):
    try:
        p = build_provider()
        res = p.complete_json("You are a health check.", "Return ok=true.",
                              {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                               "additionalProperties": False}, task="health", max_tokens=2000)
        return {"ok": True, "provider": p.name, "model": res.model or p.model, "response": res.data}
    except (LLMError, Exception) as e:  # noqa: BLE001 — show any failure to the admin
        return {"ok": False, "error": str(e)}


# ---------------- dashboard ----------------
@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    ideas = list(db.scalars(select(Idea)))
    status = Counter(i.status for i in ideas)
    clusters = Counter((i.cluster_label or "Unclustered") for i in ideas)
    scores = [i.ai_score for i in ideas if i.ai_score is not None]
    bins = [0] * 10
    for s in scores:
        bins[min(int(s // 10), 9)] += 1
    quota = int(settings_store.get("shortlist_quota", db) or 0)
    ranked = sorted(scores, reverse=True)
    cut = ranked[quota - 1] if quota and len(ranked) >= quota else None
    min_reviews = int(settings_store.get("min_reviews", db) or 0)
    stats = panel.panel_stats(db, 1)
    users = {u.id: u for u in db.scalars(select(User))}
    cal = panel.calibration(db, 1)
    reviewer_progress = []
    total_reviewable = sum(1 for i in ideas if i.status not in ("WITHDRAWN",))
    assigned: dict[int, set[int]] = {}
    for uid, iid in db.execute(select(ReviewAssignment.user_id, ReviewAssignment.idea_id)
                               .where(ReviewAssignment.phase == 1)).all():
        assigned.setdefault(uid, set()).add(iid)
    for uid, u in users.items():
        if u.role not in ("admin", "reviewer"):
            continue
        mine = set(db.scalars(select(Review.idea_id).where(Review.user_id == uid, Review.phase == 1,
                                                           Review.submitted.is_(True))))
        a = assigned.get(uid, set())
        if u.role == "admin" and not mine and not a:
            continue
        reviewer_progress.append({"user": u.username, "name": u.full_name, "submitted": len(mine),
                                  "total": total_reviewable, "assigned": len(a), "assigned_done": len(a & mine),
                                  **cal.get(uid, {})})
    usage = db.execute(select(LLMUsage.provider, LLMUsage.model, func.count(), func.sum(LLMUsage.input_tokens),
                              func.sum(LLMUsage.output_tokens), func.sum(case((LLMUsage.ok.is_(False), 1), else_=0)))
                       .group_by(LLMUsage.provider, LLMUsage.model)).all()
    gaps = [(i, stats[i.id]["panel_avg"] - i.ai_score) for i in ideas
            if i.ai_score is not None and stats.get(i.id, {}).get("panel_avg") is not None]
    return {
        "total": len(ideas), "status": dict(status), "clusters": dict(clusters.most_common()),
        "score_histogram": [{"bucket": f"{b * 10}-{b * 10 + 9 if b < 9 else 100}", "count": c, "lo": b * 10,
                             "hi": b * 10 + 10 if b < 9 else 100.001} for b, c in enumerate(bins)],
        "score_mean": round(statistics.fmean(scores), 1) if scores else None,
        "shortlist_quota": quota, "cut_score": cut,
        "shortlisted": status.get("SHORTLISTED", 0) + sum(status.get(s, 0) for s in
                                                          ("AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED",
                                                           "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED")),
        "min_reviews": min_reviews,
        "under_reviewed": sum(1 for i in ideas if stats.get(i.id, {}).get("reviews_count", 0) < min_reviews
                              and i.status not in ("REJECTED", "WITHDRAWN")),
        "duplicates": sum(i.duplicate_flag for i in ideas),
        "outliers": sum(bool(i.outlier_flag) for i in ideas),
        "docs_failed": sum(1 for i in ideas for a in i.attachments if a.phase == 1 and
                           (a.fetch_status == "failed" or a.extract_status == "failed")),
        "pipeline_errors": sum(bool(i.pipeline_error) for i in ideas),
        "reviewers": reviewer_progress,
        "biggest_disagreements": [{"id": i.id, "title": i.title, "ai_score": i.ai_score,
                                   "panel_avg": stats[i.id]["panel_avg"], "gap": round(g, 1)}
                                  for i, g in sorted(gaps, key=lambda x: -abs(x[1]))[:8]],
        "llm_usage": [{"provider": p, "model": m, "calls": n, "input_tokens": it or 0, "output_tokens": ot or 0,
                       "failures": int(f or 0)} for p, m, n, it, ot, f in usage],
    }


# ---------------- export & audit ----------------
@router.get("/export/ideas.xlsx")
def export_xlsx(db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    data = export.build_xlsx(db, user)
    db.add(AuditEvent(actor_name=user.username, action="export.xlsx"))
    db.commit()
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="hackathon_review.xlsx"'})


@router.get("/audit")
def audit(limit: int = 300, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    pid = dict(db.execute(select(Idea.id, Idea.project_id)).all())
    ev = [{"at": t.created_at.isoformat(), "actor": t.actor_name, "action": "transition",
           "target": pid.get(t.idea_id, str(t.idea_id)), "idea_id": t.idea_id,
           "details": f"{t.from_state} → {t.to_state}" + (f": {t.reason}" if t.reason else "")}
          for t in db.scalars(select(Transition).order_by(Transition.id.desc()).limit(limit))]
    ev += [{"at": e.created_at.isoformat(), "actor": e.actor_name, "action": e.action, "target": e.target,
            "idea_id": None, "details": e.details}
           for e in db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit))]
    return sorted(ev, key=lambda e: e["at"], reverse=True)[:limit]


# ---------------- saved grid views ----------------
class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    state: dict
    shared: bool = False
    page: str = Field(default="ideas", pattern=r"^[a-z0-9_-]{1,40}$")


class ViewPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    state: dict | None = None
    shared: bool | None = None


def view_out(v: SavedView, user: User) -> dict:
    return {"id": v.id, "name": v.name, "page": v.page, "state": v.state, "shared": v.shared,
            "mine": v.user_id == user.id, "owner": v.owner.username if v.owner else "",
            "updated_at": (v.updated_at or v.created_at).isoformat()}


@router.get("/views")
def list_views(page: str = "ideas", db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.scalars(select(SavedView).where(SavedView.page == page,
                                              (SavedView.user_id == user.id) | SavedView.shared.is_(True))
                      .order_by(SavedView.name))
    return [view_out(v, user) for v in rows]


@router.post("/views")
def save_view(body: ViewIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if db.scalar(select(SavedView.id).where(SavedView.user_id == user.id, SavedView.page == body.page,
                                            SavedView.name == body.name)):
        raise HTTPException(409, f"You already have a view called '{body.name}'")
    v = SavedView(user_id=user.id, name=body.name, state=body.state, shared=body.shared, page=body.page)
    db.add(v)
    db.commit()
    db.refresh(v)
    return view_out(v, user)


@router.patch("/views/{view_id}")
def update_view(view_id: int, body: ViewPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    v = db.get(SavedView, view_id)
    if not v:
        raise HTTPException(404, "View not found")
    if v.user_id != user.id and user.role != "admin":
        raise HTTPException(403, "Only the owner (or an admin) can change this view")
    if body.name is not None and body.name != v.name:
        if db.scalar(select(SavedView.id).where(SavedView.user_id == v.user_id, SavedView.page == v.page,
                                                SavedView.name == body.name)):
            raise HTTPException(409, f"A view called '{body.name}' already exists")
        v.name = body.name
    if body.state is not None:
        v.state = body.state
    if body.shared is not None:
        v.shared = body.shared
    db.commit()
    db.refresh(v)
    return view_out(v, user)


@router.delete("/views/{view_id}")
def delete_view(view_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    v = db.get(SavedView, view_id)
    if not v:
        raise HTTPException(404, "View not found")
    if v.user_id != user.id and user.role != "admin":
        raise HTTPException(403, "Only the owner (or an admin) can delete this view")
    db.delete(v)
    db.commit()
    return {"ok": True}
