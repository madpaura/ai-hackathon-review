"""Final round: admin setup + per-idea links (auth) and the public no-login submission portal."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_admin, require_reviewer
from ..db import get_db
from ..deps import get_idea
from ..models import Attachment, AuditEvent, Idea, SubmissionLink, User, now
from ..services import final_round as fr
from ..services import jobs, notify
from ..state import PHASE2_STATES

admin = APIRouter(prefix="/api/final-round", tags=["final-round"])
public = APIRouter(prefix="/api/public/submission", tags=["public"])
LINK_STATES = ("SHORTLISTED", "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW")


# ======================= admin =======================
@admin.get("/config")
def get_config(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return {"config": fr.get_config(db), "artifacts": fr.ARTIFACTS}


@admin.put("/config")
def put_config(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return fr.save_config(db, body, user.username)


@admin.get("/links")
def list_links(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    cfg = fr.get_config(db)
    links = {lk.idea_id: lk for lk in db.scalars(select(SubmissionLink))}
    out = []
    for idea in db.scalars(select(Idea).where(Idea.status.in_(PHASE2_STATES)).order_by(Idea.project_id)):
        lk = links.get(idea.id)
        arts = fr.artifacts_of(db, idea)
        can, reason = fr.access_state(cfg, lk, idea) if lk else (False, "no_link")
        out.append({"idea_id": idea.id, "project_id": idea.project_id, "title": idea.title, "status": idea.status,
                    "submitter": idea.employee_name, "email": idea.submitter_email,
                    "has_link": bool(lk), "active": bool(lk and lk.active), "can_upload": can, "reason": reason,
                    "last_access_at": fr.iso(lk.last_access_at) if lk else None,
                    "access_count": lk.access_count if lk else 0,
                    "submitted_at": fr.iso(lk.submitted_at) if lk else None,
                    "artifacts": {k: bool(v) for k, v in arts.items()}})
    return {"portal_open": cfg["portal_open"], "deadline": cfg["deadline"], "deadline_passed": fr.deadline_passed(cfg),
            "links": out}


class IdsIn(BaseModel):
    ids: list[int] = Field(min_length=1)
    active: bool = True


@admin.post("/links/activate")
def activate(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    n = 0
    for iid in body.ids:
        idea = db.get(Idea, iid)
        if idea and idea.status in LINK_STATES:
            fr.set_active(db, idea, body.active, user)
            n += 1
    db.commit()
    return {"updated": n}


@admin.get("/links/{idea_id}")
def get_link(idea_id: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    if idea.status not in PHASE2_STATES:
        raise HTTPException(409, "Only shortlisted ideas have submission links")
    link, token = fr.ensure_link(db, idea)
    db.add(AuditEvent(actor_name=user.username, action="final_round.link.view", target=idea.project_id))
    db.commit()
    return {"url": fr.url_for(fr.get_config(db), token, notify.get_config(db)), "active": link.active}


@admin.post("/links/{idea_id}/regenerate")
def regenerate(idea_id: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    if idea.status not in PHASE2_STATES:
        raise HTTPException(409, "Only shortlisted ideas have submission links")
    token = fr.regenerate(db, idea, user.username)
    db.commit()
    return {"url": fr.url_for(fr.get_config(db), token, notify.get_config(db))}


@admin.get("/preview/{idea_id}")
def preview(idea_id: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """What the team sees on their portal page. Read-only: no visit is counted and no link is created."""
    idea = get_idea(db, idea_id)
    if idea.status not in PHASE2_STATES:
        raise HTTPException(409, "Only shortlisted ideas have a submission page")
    cfg = fr.get_config(db)
    link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == idea.id))
    exists = link is not None
    if link is None:  # transient, never saved
        link = SubmissionLink(idea_id=idea.id, token_hash="", active=False, access_count=0, notes="")
    out = _view(db, link, idea, cfg)
    out["preview"] = {"link_exists": exists, "link_active": bool(link.active), "visits": link.access_count or 0}
    return out


@admin.post("/invite")
def invite(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Queue 'your submission link' emails (FINAL_INVITE) for the selected shortlisted ideas."""
    queued, need_addr, skipped = [], 0, 0
    for iid in body.ids:
        idea = db.get(Idea, iid)
        if not idea or idea.status not in LINK_STATES:
            skipped += 1
            continue
        n = notify.queue(db, idea, "FINAL_INVITE", "", user.username, force=True)
        if n:
            queued.append(n)
            need_addr += n.status == "needs_address"
    db.commit()
    job_id = None
    if notify.auto_send_enabled(db) and (ids := [n.id for n in queued if n.status == "pending"]):
        job_id = jobs.submit("email_send", {"ids": ids}, user.username).id
    return {"queued": len(queued), "need_address": need_addr, "skipped": skipped, "auto_send_job": job_id}


# ======================= public portal (no login) =======================
def _ctx(db: Session, token: str):
    hit = fr.resolve(db, token)
    if not hit:
        raise HTTPException(404, "This submission link is not valid. Check the link in your email or contact the organisers.")
    link, idea = hit
    cfg = fr.get_config(db)
    return link, idea, cfg


def _view(db: Session, link: SubmissionLink, idea: Idea, cfg: dict) -> dict:
    can, reason = fr.access_state(cfg, link, idea)
    first = (idea.employee_name or "").split(" ")[0]
    return {
        "idea": {"project_id": idea.project_id, "title": idea.title, "team": idea.team_name or idea.team,
                 "submitter_first_name": first, "status": idea.status},
        "can_upload": can, "reason": reason,
        "title": cfg["title"], "guidelines_md": cfg["guidelines_md"], "links": cfg["links"],
        "contact_email": cfg["contact_email"], "deadline": cfg["deadline"], "deadline_passed": fr.deadline_passed(cfg),
        "allow_late": cfg["allow_late"], "required": cfg["required"], "max_mb": cfg["max_mb"],
        "artifacts_spec": {k: {"label": v["label"], "ext": v["ext"], "hint": v["hint"]} for k, v in fr.ARTIFACTS.items()},
        "artifacts": fr.artifacts_of(db, idea),
        "repo_url": idea.repo_url, "video_url": idea.video_url, "notes": link.notes,
        "submitted_at": fr.iso(link.submitted_at),
    }


@public.get("/{token}")
def view(token: str, db: Session = Depends(get_db)):
    link, idea, cfg = _ctx(db, token)
    link.last_access_at, link.access_count = now(), (link.access_count or 0) + 1
    db.commit()
    return _view(db, link, idea, cfg)


def _require_open(link, idea, cfg):
    can, reason = fr.access_state(cfg, link, idea)
    if not can:
        msg = {"portal_closed": "Submissions are not open yet.", "link_inactive": "Your submission link has not been activated yet.",
               "deadline_passed": "The submission deadline has passed.",
               "closed_decided": "Submissions are closed for this idea."}.get(reason, "Submissions are closed.")
        raise HTTPException(403, msg)


@public.post("/{token}/upload/{artifact}")
async def upload(token: str, artifact: str, request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    link, idea, cfg = _ctx(db, token)
    _require_open(link, idea, cfg)
    cl = request.headers.get("content-length")
    att = await fr.save_upload(db, idea, link, artifact, file, int(cl) if cl and cl.isdigit() else None, cfg)
    db.commit()
    # quick checks the team can act on before the deadline (no lock held, off the event loop)
    from pathlib import Path
    from starlette.concurrency import run_in_threadpool
    from ..services.finals import check_file
    checks = await run_in_threadpool(check_file, att.kind, Path(att.stored_path))
    att.meta = {**(att.meta or {}), "checks": checks}
    db.commit()
    return _view(db, link, idea, cfg)


@public.delete("/{token}/files/{artifact}")
def remove(token: str, artifact: str, db: Session = Depends(get_db)):
    link, idea, cfg = _ctx(db, token)
    _require_open(link, idea, cfg)
    from pathlib import Path
    for a in db.scalars(select(Attachment).where(Attachment.idea_id == idea.id, Attachment.phase == 2,
                                                 Attachment.source.like(f"portal:{artifact}:%"))):
        if a.stored_path:
            Path(a.stored_path).unlink(missing_ok=True)
        db.delete(a)
    db.add(AuditEvent(actor_name=f"submitter:{idea.project_id}", action="final_round.remove", target=idea.project_id,
                      details={"artifact": artifact}))
    db.commit()
    return _view(db, link, idea, cfg)


class DetailsIn(BaseModel):
    repo_url: str = Field(default="", max_length=500)
    video_url: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=5000)


@public.post("/{token}/details")
def details(token: str, body: DetailsIn, db: Session = Depends(get_db)):
    link, idea, cfg = _ctx(db, token)
    _require_open(link, idea, cfg)
    for u in (body.repo_url, body.video_url):
        if u and not (u.startswith("https://") or u.startswith("http://") or u.startswith("git@")):
            raise HTTPException(400, "Links must start with https://, http:// or git@")
    idea.repo_url, idea.video_url, link.notes = body.repo_url.strip(), body.video_url.strip(), body.notes.strip()
    # keep phase-2 link attachments in sync for the evaluator (source = the URL itself)
    for a in db.scalars(select(Attachment).where(Attachment.idea_id == idea.id, Attachment.phase == 2)):
        if (a.meta or {}).get("artifact") in ("repo_link", "video_link"):
            db.delete(a)
    for kind, url, tag in (("code", idea.repo_url, "repo_link"), ("video", idea.video_url, "video_link")):
        if url:
            db.add(Attachment(idea_id=idea.id, phase=2, kind=kind, source=url[:2000], filename=url[-200:], meta={"artifact": tag}))
    db.commit()
    return _view(db, link, idea, cfg)


@public.post("/{token}/submit")
def submit(token: str, db: Session = Depends(get_db)):
    link, idea, cfg = _ctx(db, token)
    _require_open(link, idea, cfg)
    fr.submit(db, idea, link, cfg)
    db.commit()
    return _view(db, link, idea, cfg)
