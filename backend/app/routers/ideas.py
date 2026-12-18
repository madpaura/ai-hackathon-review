from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import settings_store
from ..auth import get_current_user, require_admin, require_reviewer
from ..db import get_db
from ..deps import get_idea
from ..llm.base import LLMError
from ..llm.factory import get_llm
from ..models import (AIAssessment, Attachment, AuditEvent, Comment, Idea, ImageAsset, Notification, Review,
                      Transition, User)
from ..services import attachments as att_svc
from ..services import external, fields, jobs, notify, panel, prompts, reference, vision
from ..services.ingest import guess_kind, split_attachments
from ..services.serialize import attachment_summary, blind_for, idea_row
from ..state import ALLOWED, PHASE1_DECISIONS, PHASE2_STATES, PHASE2_VERDICTS, system_advance, transition
from .workflow import assignments_by_idea

router = APIRouter(prefix="/api", tags=["ideas"])
MAX_UPLOAD = 100 * 1024 * 1024


def _coi(user: User, idea: Idea, db: Session) -> bool:
    return bool(settings_store.get("coi_enforced", db)) and panel.is_conflicted(user, idea)


@router.get("/ideas")
def list_ideas(phase: int = 1, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    q = select(Idea).options(selectinload(Idea.attachments)).order_by(Idea.id)
    if phase == 2:
        q = q.where(Idea.status.in_(PHASE2_STATES))
    ideas = list(db.scalars(q))
    s1 = panel.panel_stats(db, 1, user)
    s2 = panel.panel_stats(db, 2, user) if phase == 2 else {}
    blind = blind_for(user, db)
    coi = bool(settings_store.get("coi_enforced", db))
    latest = _latest_notifications(db)
    assigned = assignments_by_idea(db, phase)
    refs = reference.visible_fields(db, user)
    rows = []
    for i in ideas:
        r = idea_row(i, s1.get(i.id, {}), blind, s2.get(i.id, {}) if phase == 2 else None,
                     conflicted=coi and panel.is_conflicted(user, i), refs=refs)
        n = latest.get(i.id)
        r["email_status"] = f"{n.event.replace('_', ' ').lower()}: {n.status.replace('_', ' ')}" if n else ""
        _add_assignees(r, assigned.get(i.id, []), user)
        rows.append(r)
    return rows


def _add_assignees(row: dict, items: list, user: User) -> None:
    row["assigned_users"] = sorted(a.user.username for a in items if a.user)
    row["assigned_to"] = ", ".join(sorted((a.user.full_name or a.user.username) for a in items if a.user))
    row["assigned_to_me"] = any(a.user_id == user.id for a in items)


def _latest_notifications(db: Session) -> dict[int, Notification]:
    out: dict[int, Notification] = {}
    for n in db.scalars(select(Notification).where(Notification.status != "cancelled").order_by(Notification.id)):
        out[n.idea_id] = n
    return out


@router.get("/ideas/{idea_id}")
def idea_detail(idea_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    idea = get_idea(db, idea_id)
    blind = blind_for(user, db)
    s1 = panel.panel_stats(db, 1, user).get(idea.id, {})
    s2 = panel.panel_stats(db, 2, user).get(idea.id, {})
    refs = reference.visible_fields(db, user)
    row = idea_row(idea, s1, blind, s2, conflicted=_coi(user, idea, db), refs=refs)
    ref_headers = {reference.norm(f.source_header) for f in reference.all_fields(db)}
    _add_assignees(row, assignments_by_idea(db, 1).get(idea.id, []), user)
    by_id = {i.id: i for i in db.scalars(select(Idea).where(Idea.id.in_([s["id"] for s in idea.similar or []])))}
    row.update({
        "idea_wiki": idea.idea_wiki,
        "ai_scores": idea.ai_scores, "ai_strengths": idea.ai_strengths, "ai_weaknesses": idea.ai_weaknesses,
        "red_flags_list": idea.red_flags, "questions": idea.questions, "claims_unsupported": idea.claims_unsupported,
        "ai_model": idea.ai_model,
        "similar": [{**s, "status": by_id[s["id"]].status if s["id"] in by_id else "",
                     "ai_score": by_id[s["id"]].ai_score if s["id"] in by_id else None} for s in idea.similar or []],
        "attachments": [attachment_summary(a) for a in idea.attachments],
        "extra_columns": {} if blind else {k: v for k, v in ((idea.raw_json or {}).get("extra_columns") or {}).items()
                                           if reference.norm(k) not in ref_headers},
        "reference": reference.detail(idea, refs, blind),
        "form": fields.detail(idea, fields.for_idea(idea), blind),
        "p2_scores": idea.p2_scores, "p2_summary": idea.p2_summary, "p2_strengths": idea.p2_strengths,
        "p2_weaknesses": idea.p2_weaknesses, "p2_promise_check": idea.p2_promise_check, "p2_risks": idea.p2_risks,
        "code_profile": idea.code_profile, "verdict_reason": idea.verdict_reason,
        "final_submitted_at": idea.final_submitted_at.isoformat() if idea.final_submitted_at else None,
        "allowed_transitions": sorted(ALLOWED.get(idea.status, set())),
        "criteria": {p: [{"key": c.key, "name": c.name, "weight": c.weight, "description": c.description}
                         for c in prompts.criteria(db, p)] for p in (1, 2)},
        "blind": blind,
        "external": external.for_idea(db, idea.id),
        "assignees": [{"user_id": a.user_id, "username": a.user.username, "name": a.user.full_name,
                       "assigned_by": a.assigned_by, "created_at": a.created_at.isoformat()}
                      for a in assignments_by_idea(db, 1).get(idea.id, []) if a.user],
        "submitter_email_resolved": "" if blind else notify.resolve_recipient(idea, notify.get_config(db)),
        "notifications": [] if blind else [
            {"id": n.id, "event": n.event, "label": notify.template_label(db, n.event), "status": n.status, "to_email": n.to_email, "error": n.error,
             "created_at": n.created_at.isoformat(), "sent_at": n.sent_at.isoformat() if n.sent_at else None}
            for n in db.scalars(select(Notification).where(Notification.idea_id == idea.id)
                                .order_by(Notification.id.desc()))],
    })
    return row


class IdeaPatch(BaseModel):
    tags: list[str] | None = None
    submitter_email: str | None = None


@router.patch("/ideas/{idea_id}")
def patch_idea(idea_id: int, body: IdeaPatch, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    if body.tags is not None:
        idea.tags = sorted({t.strip() for t in body.tags if t.strip()})
    if body.submitter_email is not None:
        if user.role not in ("admin", "reviewer"):
            raise HTTPException(403, "Only reviewers and admins can change the submitter email")
        email = body.submitter_email.strip()
        if email and not notify.EMAIL_RE.match(email):
            raise HTTPException(400, "Invalid email address")
        idea.submitter_email = email
        # fill in unsent emails that were waiting for an address
        for n in db.scalars(select(Notification).where(Notification.idea_id == idea.id,
                                                       Notification.status == "needs_address")):
            if email:
                n.to_email, n.status, n.error = email, "pending", ""
        db.add(AuditEvent(actor_name=user.username, action="idea.email", target=idea.project_id))
    db.commit()
    return {"ok": True, "tags": idea.tags, "submitter_email": idea.submitter_email}


class TransitionIn(BaseModel):
    to: str
    reason: str = ""


def _apply_transition(db: Session, idea: Idea, to: str, reason: str, user: User) -> Notification | None:
    if (to in PHASE1_DECISIONS | PHASE2_VERDICTS) and not reason.strip():
        raise HTTPException(400, "A reason is required for decisions")
    transition(db, idea, to, user, reason)
    if to in PHASE1_DECISIONS:
        idea.final_decision, idea.decision_reason = to, reason
    if to in PHASE2_VERDICTS:
        idea.final_verdict, idea.verdict_reason = to, reason
    if to in ("IN_REVIEW",) and idea.final_decision:  # re-opened
        idea.final_decision = ""
    if to == "IN_FINAL_REVIEW" and idea.final_verdict:
        idea.final_verdict = ""
    return notify.on_transition(db, idea, to, reason, user)


def _maybe_autosend(db: Session, notes: list[Notification | None], user: User) -> int | None:
    ids = [n.id for n in notes if n is not None and n.status == "pending"]
    if ids and notify.auto_send_enabled(db):
        return jobs.submit("email_send", {"ids": ids}, user.username).id
    return None


@router.post("/ideas/{idea_id}/transition")
def do_transition(idea_id: int, body: TransitionIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    note = _apply_transition(db, idea, body.to, body.reason, user)
    db.commit()
    job_id = _maybe_autosend(db, [note], user)
    email = None
    if note is not None:
        email = {"id": note.id, "status": note.status, "to": note.to_email, "auto_send_job": job_id}
    return {"status": idea.status, "email": email}


class BulkIn(BaseModel):
    ids: list[int] = Field(min_length=1)
    action: str  # tag | untag | transition
    value: str
    reason: str = ""


@router.post("/ideas/bulk")
def bulk(body: BulkIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    # require_reviewer already excludes viewers; reviewers may record decisions too
    done, errors, notes = 0, {}, []
    for iid in body.ids:
        idea = db.get(Idea, iid)
        if not idea:
            continue
        try:
            if body.action == "tag":
                idea.tags = sorted(set(idea.tags or []) | {body.value})
            elif body.action == "untag":
                idea.tags = [t for t in idea.tags or [] if t != body.value]
            elif body.action == "transition":
                with db.begin_nested():
                    notes.append(_apply_transition(db, idea, body.value, body.reason, user))
            else:
                raise HTTPException(400, f"Unknown action {body.action}")
            done += 1
        except HTTPException as e:
            errors[iid] = e.detail
    db.commit()
    queued = [n for n in notes if n is not None]
    job_id = _maybe_autosend(db, queued, user)
    return {"updated": done, "errors": errors, "emails_queued": len(queued),
            "emails_need_address": sum(n.status == "needs_address" for n in queued), "auto_send_job": job_id}


# ---------------- attachments ----------------
@router.get("/ideas/{idea_id}/attachments/{att_id}")
def attachment_detail(idea_id: int, att_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    a = db.get(Attachment, att_id)
    if not a or a.idea_id != idea_id:
        raise HTTPException(404, "Attachment not found")
    return {**attachment_summary(a), "extracted_md": a.extracted_md, "wiki_md": a.wiki_md, "meta": a.meta,
            "images": [vision.asset_out(x) for x in db.scalars(select(ImageAsset).where(ImageAsset.attachment_id == a.id)
                                                                .order_by(ImageAsset.idx))]}


@router.get("/ideas/{idea_id}/images")
def idea_images(idea_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [vision.asset_out(a) for a in db.scalars(select(ImageAsset).where(ImageAsset.idea_id == idea_id)
                                                     .order_by(ImageAsset.attachment_id, ImageAsset.idx))]


@router.get("/ideas/{idea_id}/images/{image_id}/file")
def image_file(idea_id: int, image_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    a = db.get(ImageAsset, image_id)
    if not a or a.idea_id != idea_id or not a.path or not Path(a.path).is_file():
        raise HTTPException(404, "Image not available")
    return FileResponse(a.path, media_type=a.mime or "image/png")


@router.get("/ideas/{idea_id}/attachments/{att_id}/file")
def attachment_file(idea_id: int, att_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    a = db.get(Attachment, att_id)
    if not a or a.idea_id != idea_id or not a.stored_path or not Path(a.stored_path).is_file():
        raise HTTPException(404, "File not available")
    return FileResponse(a.stored_path, filename=a.filename or Path(a.stored_path).name)


@router.post("/ideas/{idea_id}/attachments")
async def upload_attachment(idea_id: int, file: UploadFile = File(...), phase: int = Form(1),
                            kind: str = Form(""), db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large")
    a = Attachment(idea_id=idea.id, phase=phase, kind=kind or guess_kind(file.filename or ""),
                   source=f"upload:{file.filename}", filename=file.filename or "upload")
    db.add(a)
    db.flush()
    att_svc.store_upload(a, data, file.filename or "upload")
    db.add(AuditEvent(actor_name=user.username, action="attachment.upload", target=idea.project_id,
                      details={"file": file.filename, "phase": phase}))
    db.commit()
    return attachment_summary(a)


@router.delete("/ideas/{idea_id}/attachments/{att_id}")
def delete_attachment(idea_id: int, att_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    a = db.get(Attachment, att_id)
    if not a or a.idea_id != idea_id:
        raise HTTPException(404, "Attachment not found")
    if a.stored_path:
        Path(a.stored_path).unlink(missing_ok=True)
    idea = a.idea
    if idea is not None:  # the idea's links point at what was deleted: forget them too
        if a.kind == "code" and idea.repo_url and a.source == idea.repo_url:
            idea.repo_url = ""
        if a.kind == "video" and idea.video_url and a.source == idea.video_url:
            idea.video_url = ""
    db.delete(a)
    db.add(AuditEvent(actor_name=user.username, action="attachment.delete", target=str(idea_id),
                      details={"file": a.filename}))
    db.commit()
    return {"ok": True}


@router.post("/ideas/{idea_id}/attachments/{att_id}/retry")
def retry_attachment(idea_id: int, att_id: int, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    from ..services.phase1 import doc_wiki, extract_attachment
    a = db.get(Attachment, att_id)
    if not a or a.idea_id != idea_id:
        raise HTTPException(404, "Attachment not found")
    if not a.source.startswith("upload:"):
        a.fetch_status = "pending"
    att_svc.fetch(a)
    extract_attachment(db, a, force=True)
    try:
        doc_wiki(db, a, get_llm(), force=True)
    except LLMError as e:
        a.extract_error = f"wiki: {e}"
    db.commit()
    return attachment_summary(a)


# ---------------- AI ----------------
class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)


@router.post("/ideas/{idea_id}/ask")
def ask(idea_id: int, body: AskIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    idea = get_idea(db, idea_id)
    pv = prompts.active(db, "ask")
    docs = "\n\n".join(f"## {a.filename}\n{a.extracted_md[:60_000]}" for a in idea.attachments if a.extracted_md)
    context = f"# Idea wiki\n{idea.idea_wiki}\n\n# Source documents\n{docs}"
    if idea.code_profile:
        context += f"\n\n# Code profile\n{idea.code_profile}"
    try:
        answer = get_llm().text(pv.system, prompts.render(pv.template, question=body.question, context=context),
                                task="ask", ctx={"question": body.question, "text": context})
    except LLMError as e:
        raise HTTPException(502, str(e)) from e
    db.add(AuditEvent(actor_name=user.username, action="ai.ask", target=idea.project_id,
                      details={"question": body.question}))
    db.commit()
    return {"answer": answer}


@router.get("/ideas/{idea_id}/assessments")
def assessments(idea_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.scalars(select(AIAssessment).where(AIAssessment.idea_id == idea_id).order_by(AIAssessment.id.desc()))
    return [{"id": a.id, "phase": a.phase, "prompt_version": a.prompt_version, "provider": a.provider,
             "model": a.model, "score": a.score, "dry_run": a.dry_run, "created_at": a.created_at.isoformat(),
             "recommendation": (a.result or {}).get("recommendation"),
             "scores": {k: (v or {}).get("score") for k, v in ((a.result or {}).get("scores") or {}).items()}}
            for a in rows]


def _audit_text(e: AuditEvent, admin: bool) -> str:
    if e.action == "idea_updates.change":  # the team corrected their submission
        ch = (e.details or {}).get("changes") or {}
        label = ((e.details or {}).get("labels") or {}).get
        if not admin:
            return "Team updated: " + ", ".join(label(k, k) for k in ch)
        return "Team updated: " + "; ".join(f"{label(k, k)}: \"{o[:300]}\" → \"{n[:300]}\"" for k, (o, n) in ch.items())
    return f"{e.action} {e.details or ''}"


@router.get("/ideas/{idea_id}/timeline")
def timeline(idea_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    idea = get_idea(db, idea_id)
    events = [{"type": "transition", "at": t.created_at.isoformat(), "actor": t.actor_name,
               "from": t.from_state, "to": t.to_state, "text": t.reason}
              for t in db.scalars(select(Transition).where(Transition.idea_id == idea_id))]
    events += [{"type": "ai", "at": a.created_at.isoformat(), "actor": f"{a.provider}:{a.model}",
                "text": f"Phase {a.phase} AI score {a.score} ({a.prompt_version})"}
               for a in db.scalars(select(AIAssessment).where(AIAssessment.idea_id == idea_id,
                                                              AIAssessment.dry_run.is_(False)))]
    events += [{"type": "review", "at": r.updated_at.isoformat(), "actor": r.user.username,
                "text": f"Phase {r.phase} review {'submitted' if r.submitted else 'draft'}: "
                        f"{r.recommendation or '-'} ({r.overall})"}
               for r in db.scalars(select(Review).where(Review.idea_id == idea_id))]
    events += [{"type": "comment", "at": c.created_at.isoformat(), "actor": c.user.username, "text": c.body[:200]}
               for c in db.scalars(select(Comment).where(Comment.idea_id == idea_id))]
    events += [{"type": "audit", "at": e.created_at.isoformat(), "actor": e.actor_name,
                "text": _audit_text(e, user.role == "admin")}
               for e in db.scalars(select(AuditEvent).where(AuditEvent.target == idea.project_id))]
    events += [{"type": "email", "at": (n.sent_at or n.created_at).isoformat(),
                "actor": n.sent_by or n.created_by,
                "text": f"Email ({n.event.replace('_', ' ').lower()}) to {n.to_email or '—'}: {n.status}"
                        + (f" ({n.error})" if n.error else "")}
               for n in db.scalars(select(Notification).where(Notification.idea_id == idea_id))]
    return sorted(events, key=lambda e: e["at"])


# ---------------- reviews ----------------
class ReviewIn(BaseModel):
    phase: int = 1
    scores: dict[str, int] = {}
    override_reasons: dict[str, str] = {}
    recommendation: str = ""
    comment: str = ""
    submit: bool = False


def review_out(r: Review, blind_reviewers: bool = False) -> dict:
    return {"id": r.id, "user_id": r.user_id, "reviewer": "Reviewer" if blind_reviewers else r.user.username,
            "reviewer_name": "" if blind_reviewers else r.user.full_name, "phase": r.phase, "scores": r.scores,
            "override_reasons": r.override_reasons, "overall": r.overall, "recommendation": r.recommendation,
            "comment": r.comment, "submitted": r.submitted, "updated_at": r.updated_at.isoformat()}


@router.get("/ideas/{idea_id}/reviews")
def list_reviews(idea_id: int, phase: int = 1, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = list(db.scalars(select(Review).where(Review.idea_id == idea_id, Review.phase == phase)))
    mine = next((r for r in rows if r.user_id == user.id), None)
    # Anti-anchoring: reviewers see others' reviews only once they've submitted their own.
    can_see_others = user.role in ("admin", "viewer") or (mine is not None and mine.submitted)
    others = [review_out(r) for r in rows if r.user_id != user.id and r.submitted] if can_see_others else []
    return {"mine": review_out(mine) if mine else None, "others": others, "others_hidden": not can_see_others,
            "submitted_count": sum(r.submitted for r in rows)}


@router.put("/ideas/{idea_id}/reviews/me")
def save_review(idea_id: int, body: ReviewIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    if _coi(user, idea, db):
        raise HTTPException(403, "Conflict of interest: you are part of this idea's team")
    if body.phase == 2 and idea.status not in PHASE2_STATES:
        raise HTTPException(409, "Idea is not in the final round")
    crits = prompts.criteria(db, body.phase)
    keys = {c.key for c in crits}
    scores = {k: max(1, min(10, int(v))) for k, v in body.scores.items() if k in keys}
    if body.submit:
        if missing := keys - scores.keys():
            raise HTTPException(400, f"Score every criterion before submitting (missing: {', '.join(sorted(missing))})")
        if body.recommendation not in ("ACCEPT", "REJECT", "HOLD"):
            raise HTTPException(400, "Choose a recommendation: ACCEPT, REJECT or HOLD")
    r = db.scalar(select(Review).where(Review.idea_id == idea.id, Review.user_id == user.id, Review.phase == body.phase))
    if not r:
        r = Review(idea_id=idea.id, user_id=user.id, phase=body.phase)
        db.add(r)
    was_submitted = r.submitted
    r.scores, r.override_reasons = scores, {k: v for k, v in body.override_reasons.items() if k in keys and v}
    r.overall = prompts.weighted_score(scores, crits)
    r.recommendation, r.comment = body.recommendation, body.comment
    r.submitted = body.submit or was_submitted
    r.updated_at = datetime.now(timezone.utc)
    if r.submitted:
        if body.phase == 1 and idea.status == "AI_SCREENED":
            system_advance(db, idea, "IN_REVIEW", f"First review by {user.username}")
        elif body.phase == 2 and idea.status == "AI_EVALUATED":
            system_advance(db, idea, "IN_FINAL_REVIEW", f"Final review by {user.username}")
        db.add(AuditEvent(actor_name=user.username, action="review.submit" if not was_submitted else "review.update",
                          target=idea.project_id, details={"phase": body.phase, "overall": r.overall,
                                                           "recommendation": r.recommendation}))
    db.commit()
    db.refresh(r)
    return review_out(r)


# ---------------- comments ----------------
class CommentIn(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)
    phase: int = 1


@router.get("/ideas/{idea_id}/comments")
def list_comments(idea_id: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [{"id": c.id, "user": c.user.username, "full_name": c.user.full_name, "body": c.body, "phase": c.phase,
             "created_at": c.created_at.isoformat()}
            for c in db.scalars(select(Comment).where(Comment.idea_id == idea_id).order_by(Comment.id))]


@router.post("/ideas/{idea_id}/comments")
def add_comment(idea_id: int, body: CommentIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    get_idea(db, idea_id)
    c = Comment(idea_id=idea_id, user_id=user.id, body=body.body, phase=body.phase)
    db.add(c)
    db.commit()
    return {"id": c.id}


# ---------------- phase 2 final submission ----------------
@router.post("/ideas/{idea_id}/final")
async def final_submission(idea_id: int, video_url: str = Form(""), repo_url: str = Form(""),
                           notes: str = Form(""), files: list[UploadFile] = File(default=[]),
                           db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    if idea.status not in PHASE2_STATES:
        raise HTTPException(409, "Only shortlisted ideas can receive a final submission")
    if not (video_url or repo_url or files):
        raise HTTPException(400, "Provide at least a video, a repository or files")
    existing = {a.source for a in idea.attachments if a.phase == 2}
    if video_url:
        idea.video_url = video_url
        for v in split_attachments(video_url):
            if v not in existing:
                db.add(Attachment(idea_id=idea.id, phase=2, kind="video", source=v, filename=Path(v).name[:400]))
    if repo_url:
        idea.repo_url = repo_url
        if repo_url not in existing:
            db.add(Attachment(idea_id=idea.id, phase=2, kind="code", source=repo_url, filename=Path(repo_url).name[:400]))
    for f in files:
        data = await f.read()
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, f"{f.filename} too large")
        kind = guess_kind(f.filename or "")
        a = Attachment(idea_id=idea.id, phase=2, kind=kind if kind != "doc" else "ppt",
                       source=f"upload:{f.filename}", filename=f.filename or "upload")
        db.add(a)
        db.flush()
        att_svc.store_upload(a, data, f.filename or "upload")
    idea.final_submitted_at = datetime.now(timezone.utc)
    if idea.status in ("SHORTLISTED", "AWAITING_FINAL"):
        transition(db, idea, "FINAL_SUBMITTED", user, notes or "Final artifacts submitted")
    db.add(AuditEvent(actor_name=user.username, action="final.submit", target=idea.project_id,
                      details={"video": video_url, "repo": repo_url, "files": [f.filename for f in files]}))
    db.commit()
    return {"status": idea.status}


@router.get("/compare")
def compare(ids: str = Query(..., description="comma separated idea ids"), db: Session = Depends(get_db),
            user: User = Depends(get_current_user)):
    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()][:4]
    blind = blind_for(user, db)
    stats = panel.panel_stats(db, 1, user)
    refs = reference.visible_fields(db, user)
    out = []
    for iid in id_list:
        idea = db.get(Idea, iid)
        if idea:
            row = idea_row(idea, stats.get(iid, {}), blind, refs=refs)
            row.update({"ai_scores": idea.ai_scores, "ai_strengths": idea.ai_strengths,
                        "ai_weaknesses": idea.ai_weaknesses, "p2_scores": idea.p2_scores})
            out.append(row)
    return {"ideas": out, "criteria": [{"key": c.key, "name": c.name} for c in prompts.criteria(db, 1)],
            "reference": [{"key": f.key, "label": f.label, "kind": f.kind} for f in refs]}

