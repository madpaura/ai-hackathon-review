"""Final round: admin setup + per-idea links (auth) and the public no-login submission portal."""
from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import require_admin, require_reviewer
from ..db import get_db
from ..deps import get_idea
from ..config import get_settings
from ..models import Attachment, AuditEvent, Idea, SubmissionActivity, SubmissionLink, User, now
from ..services import final_round as fr
from ..services import fields, guard, idea_updates, jobs, notify
from ..state import PHASE2_STATES

admin = APIRouter(prefix="/api/final-round", tags=["final-round"])
public = APIRouter(prefix="/api/public/submission", tags=["public"])
LINK_STATES = ("SHORTLISTED", "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW")
log = logging.getLogger(__name__)


# ======================= admin =======================
@admin.get("/config")
def get_config(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return {"config": fr.get_config(db), "artifacts": fr.ARTIFACTS, "email_ready": notify.email_ready(db)}


@admin.put("/config")
def put_config(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return fr.save_config(db, body, user.username)


@admin.get("/links")
def list_links(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    cfg = fr.get_config(db)
    ucfg = idea_updates.get_config(db)
    links = {lk.idea_id: lk for lk in db.scalars(select(SubmissionLink))}
    out = []
    flags = fr.alerts(db, [lk.id for lk in links.values()]) if links else {}
    for idea in db.scalars(select(Idea).where(Idea.status.in_(PHASE2_STATES)).order_by(Idea.project_id)):
        lk = links.get(idea.id)
        arts = fr.artifacts_of(db, idea)
        can, reason = fr.access_state(cfg, lk, idea) if lk else (False, "no_link")
        can_edit, edit_reason = idea_updates.access_state(db, ucfg, lk, idea)
        out.append({"idea_id": idea.id, "project_id": idea.project_id, "title": idea.title, "status": idea.status,
                    "submitter": idea.employee_name, "email": idea.submitter_email,
                    "has_link": bool(lk), "active": bool(lk and lk.active), "can_upload": can, "reason": reason,
                    "locked": bool(lk and lk.locked), "alerts": flags.get(lk.id, []) if lk else [],
                    "last_access_at": fr.iso(lk.last_access_at) if lk else None,
                    "access_count": lk.access_count if lk else 0,
                    "submitted_at": fr.iso(lk.submitted_at) if lk else None,
                    "artifacts": {k: bool(v) for k, v in arts.items()},
                    "edit_enabled": bool(lk and lk.edit_enabled), "can_edit": can_edit, "edit_reason": edit_reason,
                    "edited_at": fr.iso(lk.edited_at) if lk else None})
    return {"updates": {"open": ucfg["open"], "deadline": ucfg["deadline"],
                        "deadline_passed": idea_updates.deadline_passed(ucfg), "fields": len(idea_updates.editable(db, ucfg))},
            "portal_open": cfg["portal_open"], "deadline": cfg["deadline"], "deadline_passed": fr.deadline_passed(cfg),
            "require_email_code": cfg["require_email_code"], "lock_after_submit": cfg["lock_after_submit"],
            "proxy_hint": _proxy_hint(db), "links": out}


def _proxy_hint(db: Session) -> str:
    """Every team seeming to come from one address usually means a proxy: limits would then hit them all at once."""
    if get_settings().proxy_hops:
        return ""
    since = now() - timedelta(days=7)
    n_links, n_ips, ip = db.execute(select(func.count(func.distinct(SubmissionActivity.link_id)),
                                           func.count(func.distinct(SubmissionActivity.ip)), func.max(SubmissionActivity.ip))
                                    .where(SubmissionActivity.at >= since, SubmissionActivity.ip != "")).one()
    if n_links >= 3 and n_ips == 1:
        return (f"Every team's visits come from one address ({ip}). If this app is behind a proxy or load balancer, "
                "set HRS_PROXY_HOPS=1 and restart, so rate limits apply to each team separately.")
    return ""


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


# ---- idea updates: teams correct chosen fields of their submission ----
@admin.get("/updates/config")
def get_updates_config(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return {"config": idea_updates.get_config(db),
            "candidates": [{"key": f.key, "label": f.label, "kind": f.kind, "builtin": f.builtin,
                            "team": f in idea_updates.TEAM_FIELDS} for f in idea_updates.candidates(db)],
            "questions": [fields.out(f) for f in fields.all_defs(db) if f.scope == "update"],
            "email_ready": notify.email_ready(db)}


@admin.put("/updates/config")
def put_updates_config(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return idea_updates.save_config(db, body, user.username)


@admin.post("/updates/enable")
def enable_updates(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Let the selected teams (or stop them) update their idea through their link."""
    n = 0
    for iid in body.ids:
        idea = db.get(Idea, iid)
        if not idea or idea.status not in LINK_STATES:
            continue
        link, _ = fr.ensure_link(db, idea)  # a new link stays inactive for uploads
        if link.edit_enabled != body.active:
            link.edit_enabled = body.active
            db.add(AuditEvent(actor_name=user.username, target=idea.project_id,
                              action="idea_updates." + ("enable" if body.active else "disable")))
            fr.log(db, link, "updates_on" if body.active else "updates_off", detail=f"by {user.username}")
        n += 1
    db.commit()
    return {"updated": n}


@admin.post("/updates/invite")
def invite_updates(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Queue 'review and update your idea' emails (UPDATE_INVITE) for selected teams that may update."""
    queued, need_addr, skipped = [], 0, 0
    for iid in body.ids:
        idea = db.get(Idea, iid)
        link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == iid)) if idea else None
        if not idea or idea.status not in LINK_STATES or not link or not link.edit_enabled:
            skipped += 1
            continue
        n = notify.queue(db, idea, "UPDATE_INVITE", "", user.username, force=True)
        if n:
            queued.append(n)
            need_addr += n.status == "needs_address"
    db.commit()
    job_id = None
    if notify.auto_send_enabled(db) and (ids := [n.id for n in queued if n.status == "pending"]):
        job_id = jobs.submit("email_send", {"ids": ids}, user.username).id
    return {"queued": len(queued), "need_address": need_addr, "skipped": skipped, "auto_send_job": job_id}


@admin.post("/links/unlock")
def unlock(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Let teams that submitted (and were locked) change their entry again."""
    n = 0
    for iid in body.ids:
        idea = db.get(Idea, iid)
        link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == iid)) if idea else None
        if link and fr.unlock(db, idea, link, user.username):
            n += 1
    db.commit()
    return {"updated": n}


@admin.get("/links/{idea_id}/activity")
def activity(idea_id: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    idea = get_idea(db, idea_id)
    link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == idea.id))
    if not link:
        return {"events": [], "addresses": [], "alerts": [], "locked": False, "active": False}
    rows = list(db.scalars(select(SubmissionActivity).where(SubmissionActivity.link_id == link.id)
                           .order_by(SubmissionActivity.id.desc()).limit(300)))
    ips = db.execute(select(SubmissionActivity.ip, func.count(), func.max(SubmissionActivity.at))
                     .where(SubmissionActivity.link_id == link.id, SubmissionActivity.ip != "")
                     .group_by(SubmissionActivity.ip).order_by(func.max(SubmissionActivity.at).desc())).all()
    changes = _update_changes(db, idea, rows, show_values=user.role == "admin")
    return {"project_id": idea.project_id, "title": idea.title, "active": link.active, "locked": link.locked,
            "submitted_at": fr.iso(link.submitted_at), "alerts": fr.alerts(db, [link.id]).get(link.id, []),
            "addresses": [{"ip": ip, "count": n, "last": fr.iso(last)} for ip, n, last in ips],
            "values_shown": user.role == "admin",
            "events": [{"at": fr.iso(a.at), "ip": a.ip, "user_agent": a.user_agent, "action": a.action,
                        "detail": a.detail, "changes": changes.get(a.id)} for a in rows]}


def _update_changes(db: Session, idea: Idea, rows: list[SubmissionActivity], show_values: bool) -> dict[int, list[dict]]:
    """What each "idea_update" activity entry changed, from the audit log (one audit entry per save, same order).
    Like the idea's timeline, only admins see the values; reviewers see which fields changed."""
    acts = sorted((a for a in rows if a.action == "idea_update"), key=lambda a: a.id)
    if not acts:
        return {}
    audits = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "idea_updates.change",
                                                      AuditEvent.target == idea.project_id)
                             .order_by(AuditEvent.id.desc()).limit(len(acts) + 50)))[::-1]
    out: dict[int, list[dict]] = {}
    for a in reversed(acts):  # newest first: pair each save with the newest unused audit entry not after it
        while audits and fr._aware(audits[-1].created_at) > fr._aware(a.at) + timedelta(seconds=5):
            audits.pop()
        if not audits:
            break
        ev = audits.pop()
        d = ev.details or {}
        labels = d.get("labels") or {}
        out[a.id] = [{"field": labels.get(k, k), **({"old": o, "new": n} if show_values else {})}
                     for k, (o, n) in (d.get("changes") or {}).items()]
    return out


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
    # admins see the idea's values even when teams must first enter an emailed code
    out = _view(db, link, idea, cfg, verified=True)
    out["verified"] = not cfg.get("require_email_code")
    ucfg = idea_updates.get_config(db)
    can_edit, reason = idea_updates.access_state(db, ucfg, link, idea)
    out["preview"] = {"link_exists": exists, "link_active": bool(link.active), "visits": link.access_count or 0,
                      "updates": {"allowed": bool(link.edit_enabled), "open": bool(ucfg["open"]), "can_edit": can_edit,
                                  "reason": reason, "fields": len(idea_updates.editable(db, ucfg))},
                      "code_required": bool(cfg.get("require_email_code"))}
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
@dataclass
class Ctx:
    link: SubmissionLink
    idea: Idea
    cfg: dict
    ip: str
    ua: str


def _ctx(db: Session, token: str, request: Request) -> Ctx:
    ip = guard.client_ip(request)
    guard.check_blocked(ip)
    hit = fr.resolve(db, token)
    if not hit:
        guard.bad_token(ip)  # many unknown links from one address: block it for a while
        raise HTTPException(404, "This submission link is not valid. Check the link in your email or contact the organisers.")
    link, idea = hit
    return Ctx(link, idea, fr.get_config(db), ip, guard.user_agent(request))


def _limit(db: Session, c: Ctx, *rules: tuple[str, object]) -> None:
    """Apply rate limits; a refusal is logged (at most once a minute per link) so admins can see it."""
    try:
        for rule, key in rules:
            guard.check(rule, str(key))
    except HTTPException:
        if not guard.limiter.hit(f"log-limited|{c.link.id}", 1, 60):
            fr.log(db, c.link, "rate_limited", c.ip, c.ua, detail=rules[0][0].split(":")[0])
            db.commit()
        raise


def _require_edit_open(db: Session, c: Ctx) -> None:
    can, reason = idea_updates.access_state(db, idea_updates.get_config(db), c.link, c.idea)
    if not can:
        msg = {"not_enabled": "Updating your idea has not been opened for your team.",
               "closed": "Updates to your idea are closed.", "deadline_passed": "The deadline for updating your idea has passed.",
               "no_fields": "There is nothing to update right now.",
               "closed_decided": "Updates are closed for this idea."}.get(reason, "Updates are closed.")
        raise HTTPException(403, msg)


def _can_change_something(db: Session, c: Ctx) -> bool:
    return fr.access_state(c.cfg, c.link, c.idea)[0] or \
        idea_updates.access_state(db, idea_updates.get_config(db), c.link, c.idea)[0]


def _require_open(c: Ctx) -> None:
    can, reason = fr.access_state(c.cfg, c.link, c.idea)
    if not can:
        msg = {"portal_closed": "Submissions are not open yet.", "link_inactive": "Your submission link has not been activated yet.",
               "deadline_passed": "The submission deadline has passed.",
               "submitted_locked": "Your entry has been submitted and is locked. Contact the organisers if you need to change it.",
               "closed_decided": "Submissions are closed for this idea."}.get(reason, "Submissions are closed.")
        raise HTTPException(403, msg)


SESSION_HEADER = "x-submit-session"


def _verified(c: Ctx, request: Request) -> bool:
    return not c.cfg.get("require_email_code") or fr.session_ok(c.link, request.headers.get(SESSION_HEADER))


def _require_verified(c: Ctx, request: Request) -> None:
    if not _verified(c, request):
        raise HTTPException(401, "Enter the code we email you before making changes.")


def _email_hint(db: Session, idea: Idea) -> str:
    return fr.mask_email(notify.resolve_recipient(idea, notify.get_config(db)))


def _view(db: Session, link: SubmissionLink, idea: Idea, cfg: dict, verified: bool = False) -> dict:
    can, reason = fr.access_state(cfg, link, idea)
    first = (idea.employee_name or "").split(" ")[0]
    code = bool(cfg.get("require_email_code"))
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
        "submitted_at": fr.iso(link.submitted_at), "locked": bool(link.locked),
        "lock_after_submit": bool(cfg.get("lock_after_submit")), "confirm_email": bool(cfg.get("confirm_email")),
        "code_required": code, "verified": verified or not code,
        "email_hint": _email_hint(db, idea) if code else "", "code_minutes": fr.CODE_MINUTES,
        "updates": idea_updates.view(db, idea_updates.get_config(db), link, idea, show_values=verified or not code)
        if link.edit_enabled else None,
    }


@public.get("/{token}")
def view(token: str, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("view:ip", c.ip))
    c.link.last_access_at, c.link.access_count = now(), (c.link.access_count or 0) + 1
    fr.log_view(db, c.link, c.ip, c.ua)
    db.commit()
    return _view(db, c.link, c.idea, c.cfg, _verified(c, request))


# ---- one-time email code ----
@public.post("/{token}/code")
def send_code(token: str, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    if not c.cfg.get("require_email_code"):
        raise HTTPException(400, "This portal does not use email codes.")
    if not _can_change_something(db, c):
        _require_open(c)  # explains why nothing can be changed
    ncfg = notify.get_config(db)
    to = notify.resolve_recipient(c.idea, ncfg)
    if not to:
        raise HTTPException(409, "There is no email address on file for your team. Contact the organisers.")
    _limit(db, c, ("code_send:link", c.link.id), ("code_send:link:hour", c.link.id), ("code_send:ip:hour", c.ip))
    code = fr.new_code(c.link)
    db.commit()  # don't hold the database while talking to the mail server
    first = (c.idea.employee_name or "").split(" ")[0] or "there"
    what = "final submission" if fr.access_state(c.cfg, c.link, c.idea)[0] else "idea details"
    body = (f"Hi {first},\n\nYour code for the {what} of **\"{c.idea.title}\"** ({c.idea.project_id}) is:\n\n"
            f"## {code}\n\nIt works for {fr.CODE_MINUTES} minutes. Do not share it.\n\n"
            "If you did not ask for this code, ignore this email and tell the organisers: "
            "someone else may have your team's submission link.\n\n"
            f"{ncfg.get('from_name') or 'The review panel'}")
    try:
        notify.send_direct(db, to, f"{code} is your submission code · {ncfg.get('hackathon_name') or 'AI Hackathon'}", body)
    except (notify.SMTPConfigError, smtplib.SMTPException, OSError) as e:
        log.warning("Could not send a submission code for %s: %s", c.idea.project_id, e)
        fr.log(db, c.link, "code_failed", c.ip, c.ua, detail=str(e)[:200])
        db.commit()
        raise HTTPException(503, "We could not send the email right now. Try again in a minute, or contact the organisers.") from e
    hint = fr.mask_email(to)
    fr.log(db, c.link, "code_sent", c.ip, c.ua, detail=f"to {hint}")
    db.commit()
    return {"sent_to": hint, "minutes": fr.CODE_MINUTES}


class CodeIn(BaseModel):
    code: str = Field(max_length=12)


@public.post("/{token}/code/verify")
def verify_code(token: str, body: CodeIn, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("code_check:ip", c.ip))
    result = fr.check_code(c.link, body.code)
    if result == "ok":
        fr.log(db, c.link, "code_ok", c.ip, c.ua)
        db.commit()
        return {"session": fr.new_session(c.link), "hours": fr.SESSION_HOURS}
    if result != "expired":
        fr.log(db, c.link, "code_wrong", c.ip, c.ua)
    db.commit()
    left = fr.CODE_TRIES - (c.link.code_attempts or 0)
    raise HTTPException(400, {
        "wrong": f"That code is not right. {left} {'try' if left == 1 else 'tries'} left.",
        "spent": "Too many wrong codes. Ask for a new code.",
        "expired": "That code has expired or was already used. Ask for a new code.",
    }[result])


# ---- changes ----
@public.post("/{token}/upload/{artifact}")
async def upload(token: str, artifact: str, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("upload:ip", c.ip), ("upload:ip:hour", c.ip), ("upload:link", c.link.id), ("upload:link:hour", c.link.id))
    _require_open(c)
    _require_verified(c, request)
    if artifact not in fr.ARTIFACTS:
        raise HTTPException(400, "Unknown artifact type")
    # decide before reading the body, so oversized or unwanted uploads are refused cheaply
    cl = request.headers.get("content-length", "")
    if not cl.isdigit():
        raise HTTPException(411, "Upload size missing. Please upload from the submission page.")
    cap = int(c.cfg["max_mb"][artifact] * 1024 * 1024)
    if int(cl) > cap + 1024 * 1024:
        raise HTTPException(413, f"{fr.ARTIFACTS[artifact]['label']} is larger than {c.cfg['max_mb'][artifact]} MB")
    allowance = 3 * sum(int(mb * 1024 * 1024) for mb in c.cfg["max_mb"].values())  # per team per 24 h
    if wait := guard.limiter.hit(f"bytes|{c.link.id}", allowance, 86400, cost=int(cl)):
        fr.log(db, c.link, "rate_limited", c.ip, c.ua, detail="daily upload allowance")
        db.commit()
        raise guard.too_many(wait, "Your team has uploaded a lot today")
    with guard.upload_slot(c.link.id):
        from starlette.datastructures import UploadFile as StarletteUpload
        form = await request.form(max_files=1, max_fields=4)
        try:
            file = form.get("file")
            if not isinstance(file, StarletteUpload):
                raise HTTPException(400, "No file received")
            att = await fr.save_upload(db, c.idea, c.link, artifact, file, int(cl), c.cfg)
        finally:
            await form.close()
    fr.log(db, c.link, "upload", c.ip, c.ua, detail=f"{fr.ARTIFACTS[artifact]['label']}: {att.filename} ({fr._fmt_size(att.size_bytes)})")
    db.commit()
    # quick checks the team can act on before the deadline (no lock held, off the event loop)
    from pathlib import Path
    from starlette.concurrency import run_in_threadpool
    from ..services.finals import check_file
    checks = await run_in_threadpool(check_file, att.kind, Path(att.stored_path))
    att.meta = {**(att.meta or {}), "checks": checks}
    db.commit()
    return _view(db, c.link, c.idea, c.cfg, True)


@public.delete("/{token}/files/{artifact}")
def remove(token: str, artifact: str, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("write:ip", c.ip), ("write:link", c.link.id))
    _require_open(c)
    _require_verified(c, request)
    from pathlib import Path
    for a in db.scalars(select(Attachment).where(Attachment.idea_id == c.idea.id, Attachment.phase == 2,
                                                 Attachment.source.like(f"portal:{artifact}:%"))):
        if a.stored_path:
            Path(a.stored_path).unlink(missing_ok=True)
        db.delete(a)
    db.add(AuditEvent(actor_name=f"submitter:{c.idea.project_id}", action="final_round.remove", target=c.idea.project_id,
                      details={"artifact": artifact}))
    fr.log(db, c.link, "remove", c.ip, c.ua, detail=fr.ARTIFACTS.get(artifact, {}).get("label", artifact))
    db.commit()
    return _view(db, c.link, c.idea, c.cfg, True)


class DetailsIn(BaseModel):
    repo_url: str = Field(default="", max_length=500)
    video_url: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=5000)


@public.post("/{token}/details")
def details(token: str, body: DetailsIn, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("write:ip", c.ip), ("write:link", c.link.id))
    _require_open(c)
    _require_verified(c, request)
    idea, link = c.idea, c.link
    for u in (body.repo_url, body.video_url):
        if u and not (u.startswith("https://") or u.startswith("http://") or u.startswith("git@")):
            raise HTTPException(400, "Links must start with https://, http:// or git@")
    changed = (idea.repo_url or "", idea.video_url or "", link.notes or "") != \
        (body.repo_url.strip(), body.video_url.strip(), body.notes.strip())
    idea.repo_url, idea.video_url, link.notes = body.repo_url.strip(), body.video_url.strip(), body.notes.strip()
    # keep phase-2 link attachments in sync for the evaluator (source = the URL itself)
    for a in db.scalars(select(Attachment).where(Attachment.idea_id == idea.id, Attachment.phase == 2)):
        if (a.meta or {}).get("artifact") in ("repo_link", "video_link"):
            db.delete(a)
    for kind, url, tag in (("code", idea.repo_url, "repo_link"), ("video", idea.video_url, "video_link")):
        if url:
            db.add(Attachment(idea_id=idea.id, phase=2, kind=kind, source=url[:2000], filename=url[-200:], meta={"artifact": tag}))
    if changed:
        fr.log(db, link, "details", c.ip, c.ua)
    db.commit()
    return _view(db, link, idea, c.cfg, True)


@public.post("/{token}/submit")
def submit(token: str, request: Request, db: Session = Depends(get_db)):
    c = _ctx(db, token, request)
    _limit(db, c, ("submit:link", c.link.id))
    _require_open(c)
    _require_verified(c, request)
    fr.submit(db, c.idea, c.link, c.cfg)
    fr.log(db, c.link, "submit", c.ip, c.ua, detail="locked" if c.link.locked else "")
    note = None
    last = fr._aware(c.link.confirm_sent_at)
    if c.cfg.get("confirm_email") and (not last or (now() - last).total_seconds() >= fr.CONFIRM_EVERY):
        note = notify.queue(db, c.idea, "SUBMISSION_RECEIVED", "", f"submitter:{c.idea.project_id}", force=True)
        c.link.confirm_sent_at = now()
    db.commit()
    out = _view(db, c.link, c.idea, c.cfg, True)
    out["confirmation_to"] = ""
    if note is not None and note.status == "pending":  # sent straight away, whatever the Outbox setting
        jobs.submit("email_send", {"ids": [note.id]}, f"submitter:{c.idea.project_id}")
        out["confirmation_to"] = fr.mask_email(note.to_email)
    return out


class UpdatesIn(BaseModel):
    values: dict[str, str | None] = Field(max_length=60)


@public.post("/{token}/idea")
def update_idea(token: str, body: UpdatesIn, request: Request, db: Session = Depends(get_db)):
    """The team saves changes to the fields they may update."""
    c = _ctx(db, token, request)
    _limit(db, c, ("write:ip", c.ip), ("write:link", c.link.id))
    _require_edit_open(db, c)
    _require_verified(c, request)
    ucfg = idea_updates.get_config(db)
    changed = idea_updates.apply(db, ucfg, c.link, c.idea, body.values)
    note = None
    if changed:
        fr.log(db, c.link, "idea_update", c.ip, c.ua, detail="changed " + ", ".join(changed))
        if ucfg.get("confirm_email"):  # one email per save that changed something (saves are rate-limited)
            db.flush()  # the audit entry for this save must be in the email's summary
            note = notify.queue(db, c.idea, "UPDATE_RECEIVED", "", f"submitter:{c.idea.project_id}", force=True)
    db.commit()
    out = _view(db, c.link, c.idea, c.cfg, True)
    out["changed"] = changed
    out["confirmation_to"] = ""
    if note is not None and note.status == "pending":  # sent straight away, whatever the Outbox setting
        jobs.submit("email_send", {"ids": [note.id]}, f"submitter:{c.idea.project_id}")
        out["confirmation_to"] = fr.mask_email(note.to_email)
    return out
