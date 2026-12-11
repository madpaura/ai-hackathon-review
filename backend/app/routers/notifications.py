"""Admin email settings, templates and the notification outbox."""
from __future__ import annotations

import smtplib

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_admin, require_reviewer
from ..db import get_db
from ..deps import get_idea
from ..models import AuditEvent, Idea, Notification, User
from ..services import jobs, notify

router = APIRouter(prefix="/api", tags=["email"])


@router.get("/email/config")
def get_config(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return {"config": notify.public_config(db), "events": list(notify.ALL_EVENTS),
            "placeholders": notify.PLACEHOLDERS, "catalog": notify.placeholder_catalog(db)}


@router.put("/email/config")
def put_config(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    try:
        return notify.save_config(db, body, user.username)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/email/templates")
def get_templates(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return notify.get_templates(db)


@router.put("/email/templates")
def put_templates(body: dict[str, dict], db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return notify.save_templates(db, body, user.username)


@router.post("/email/templates/{event}/reset")
def reset_template(event: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    if event not in notify.ALL_EVENTS:
        raise HTTPException(404, "Unknown event")
    return notify.save_templates(db, {event: notify.DEFAULT_TEMPLATES[event]}, user.username)


class CustomIn(BaseModel):
    name: str = Field("", max_length=120)
    copy_of: str | None = None  # start from another template's text


@router.post("/email/templates/custom")
def create_custom(body: CustomIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    key = notify.create_custom_template(db, body.name, user.username, body.copy_of)
    return {"key": key, "templates": notify.get_templates(db)}


@router.post("/email/templates/{key}/delete")
def delete_custom(key: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Delete a custom template. Emails already queued from it keep their text."""
    if not notify.delete_custom_template(db, key, user.username):
        raise HTTPException(404, "Only custom templates can be deleted")
    return notify.get_templates(db)


def _template_or_404(db: Session, key: str) -> dict:
    t = notify.get_templates(db).get(key)
    if not t:
        raise HTTPException(404, "Unknown email template")
    return t


class CustomQueueIn(BaseModel):
    template: str
    idea_ids: list[int] = Field(min_length=1, max_length=5000)
    skip_repeats: bool = True  # skip teams that already have this email queued or sent


@router.post("/email/custom/queue")
def queue_custom(body: CustomQueueIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Queue a custom email for the chosen final-round participants (review and send in the Email Outbox)."""
    from ..state import PHASE2_STATES
    if not notify.is_custom(body.template):
        raise HTTPException(400, "Choose a custom email template")
    tpl = _template_or_404(db, body.template)
    queued, need_addr, repeats, not_final = [], 0, 0, 0
    for idea in db.scalars(select(Idea).where(Idea.id.in_(body.idea_ids)).order_by(Idea.project_id)):
        if idea.status not in PHASE2_STATES:
            not_final += 1
            continue
        if body.skip_repeats and db.scalar(select(Notification.id).where(
                Notification.idea_id == idea.id, Notification.event == body.template,
                Notification.status.in_(["pending", "needs_address", "sending", "sent"]))):
            repeats += 1
            continue
        n = notify.queue_custom(db, idea, body.template, user.username)
        queued.append(n)
        need_addr += n.status == "needs_address"
    db.add(AuditEvent(actor_name=user.username, action="email.custom_queue", target=tpl["name"],
                      details={"template": body.template, "queued": len(queued), "skipped_repeats": repeats}))
    db.commit()
    job_id = None
    if notify.auto_send_enabled(db) and (ids := [n.id for n in queued if n.status == "pending"]):
        job_id = jobs.submit("email_send", {"ids": ids}, user.username).id
    return {"queued": len(queued), "need_address": need_addr, "skipped_repeats": repeats,
            "not_final": not_final, "auto_send_job": job_id}


@router.get("/email/custom/recipients")
def custom_recipients(template: str = "", db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Final-round participants, with their address and whether they already have this email."""
    from ..state import PHASE2_STATES
    cfg = notify.get_config(db)
    had: dict[int, str] = {}
    if template:
        for n in db.scalars(select(Notification).where(Notification.event == template,
                                                       Notification.status != "cancelled")):
            had[n.idea_id] = n.status
    out = []
    for i in db.scalars(select(Idea).where(Idea.status.in_(PHASE2_STATES)).order_by(Idea.project_id)):
        out.append({"id": i.id, "project_id": i.project_id, "title": i.title[:160], "status": i.status,
                    "submitter": i.employee_name, "to_email": notify.resolve_recipient(i, cfg),
                    "submitted": bool(i.final_submitted_at), "this_email": had.get(i.id, "")})
    return out


class TestIn(BaseModel):
    to: str


@router.post("/email/test")
def send_test(body: TestIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    try:
        notify.send_test(db, body.to)
    except notify.SMTPConfigError as e:
        raise HTTPException(400, str(e)) from e
    except smtplib.SMTPAuthenticationError as e:
        raise HTTPException(400, f"SMTP login failed: {e.smtp_error.decode(errors='replace') if isinstance(e.smtp_error, bytes) else e}") from e
    except (smtplib.SMTPException, OSError) as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}") from e
    db.add(AuditEvent(actor_name=user.username, action="email.test", details={"to": body.to}))
    db.commit()
    return {"ok": True}


class PreviewIn(BaseModel):
    idea_id: int | None = None  # None: an idea that fits the event
    event: str
    reason: str = ""
    subject: str | None = None  # unsaved template text; None uses the saved template
    body: str | None = None
    cc: str | None = None


@router.post("/email/preview")
def preview(body: PreviewIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if body.event not in notify.get_templates(db):
        raise HTTPException(400, "Unknown event")
    idea = get_idea(db, body.idea_id) if body.idea_id else notify.sample_idea(db, body.event)
    if not idea:
        raise HTTPException(404, "Import ideas first to preview an email")
    saved = notify.get_templates(db)[body.event]
    tpl = {"name": saved.get("name", ""),"subject": saved["subject"] if body.subject is None else body.subject,
           "body": saved["body"] if body.body is None else body.body,
           "cc": saved.get("cc", "") if body.cc is None else body.cc}
    reason = body.reason or (notify.latest_reason(idea) if notify.is_custom(body.event) else
                             idea.verdict_reason if body.event in notify.PHASE2_EVENTS else idea.decision_reason) or ""
    out = notify.preview(db, idea, body.event, reason, tpl)
    db.rollback()  # a preview never changes anything
    return out


class MarkdownIn(BaseModel):
    body: str = Field("", max_length=200_000)


@router.post("/email/render")
def render_markdown(body: MarkdownIn, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    """How an email body (Markdown) looks when sent: the HTML part (in the event theme) and the plain-text part."""
    from ..services import email_md
    return {"html": notify.html_body(body.body, db), "text": email_md.to_text(body.body)}


@router.get("/email/preview-ideas")
def preview_ideas(event: str = "", q: str = "", db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Ideas to preview a template with; ideas that have this decision come first."""
    query = select(Idea)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(Idea.project_id.ilike(like) | Idea.ai_title.ilike(like) | Idea.employee_name.ilike(like)
                            | Idea.problem_statement.ilike(like))
    from ..state import PHASE2_STATES
    want = "SHORTLISTED" if event in notify.INVITE_EVENTS + notify.UPDATE_EVENTS else event
    rows = list(db.scalars(query.order_by(Idea.id).limit(400)))
    if notify.is_custom(event):  # custom emails go to final-round participants
        rows.sort(key=lambda i: (i.status not in PHASE2_STATES, i.id))
    elif event in notify.SUBMIT_EVENTS:  # teams that have submitted
        rows.sort(key=lambda i: (i.final_submitted_at is None, i.status not in PHASE2_STATES, i.id))
    elif event in notify.UPDATED_EVENTS:  # teams that have changed their idea
        edited = set(db.scalars(select(AuditEvent.target).where(AuditEvent.action == "idea_updates.change")))
        rows.sort(key=lambda i: (i.project_id not in edited, i.id))
    else:
        rows.sort(key=lambda i: (want not in (i.final_decision, i.final_verdict), i.id))
    return [{"id": i.id, "project_id": i.project_id, "title": i.title[:120],
             "decision": i.final_verdict or i.final_decision or i.status} for i in rows[:60]]


# ---------------- outbox ----------------
def note_out(n: Notification, idea: Idea | None, labels: dict[str, str] | None = None) -> dict:
    return {"id": n.id, "idea_id": n.idea_id, "project_id": idea.project_id if idea else "",
            "label": (labels or {}).get(n.event, ""),
            "title": idea.title if idea else "", "submitter": idea.employee_name if idea else "",
            "event": n.event, "to_email": n.to_email, "cc": n.cc, "subject": n.subject, "body": n.body,
            "status": n.status, "error": n.error, "attempts": n.attempts, "created_by": n.created_by,
            "sent_by": n.sent_by, "created_at": n.created_at.isoformat(),
            "sent_at": n.sent_at.isoformat() if n.sent_at else None}


@router.get("/notifications")
def list_notifications(status: str | None = None, idea_id: int | None = None, db: Session = Depends(get_db),
                       _: User = Depends(get_current_user)):
    q = select(Notification, Idea).join(Idea, Idea.id == Notification.idea_id).order_by(Notification.id.desc())
    if status:
        q = q.where(Notification.status.in_(status.split(",")))
    if idea_id:
        q = q.where(Notification.idea_id == idea_id)
    rows = db.execute(q.limit(1000)).all()
    labels = {e: notify.template_label(db, e) for e in {n.event for n, _ in rows}}
    return [note_out(n, i, labels) for n, i in rows]


class NoteEdit(BaseModel):
    to_email: str | None = None
    cc: str | None = None
    subject: str | None = Field(default=None, max_length=500)
    body: str | None = None
    save_address_to_idea: bool = False


@router.patch("/notifications/{note_id}")
def edit_notification(note_id: int, body: NoteEdit, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    n = db.get(Notification, note_id)
    if not n:
        raise HTTPException(404, "Not found")
    if n.status not in notify.UNSENT:
        raise HTTPException(409, f"Cannot edit a {n.status} email")
    if body.to_email is not None:
        to = body.to_email.strip()
        if to and not notify.EMAIL_RE.match(to):
            raise HTTPException(400, "Invalid recipient address")
        n.to_email = to
        if body.save_address_to_idea and to:
            db.get(Idea, n.idea_id).submitter_email = to
    if body.cc is not None:
        bad = [c for c in body.cc.split(",") if c.strip() and not notify.EMAIL_RE.match(c.strip())]
        if bad:
            raise HTTPException(400, f"Invalid CC address: {bad[0]}")
        n.cc = body.cc
    if body.subject is not None:
        n.subject = body.subject
    if body.body is not None:
        n.body = body.body
    n.status = "pending" if n.to_email else "needs_address"
    n.error = ""
    db.commit()
    return note_out(n, db.get(Idea, n.idea_id), {n.event: notify.template_label(db, n.event)})


class IdsIn(BaseModel):
    ids: list[int] = Field(min_length=1)


@router.post("/notifications/send")
def send(body: IdsIn, user: User = Depends(require_reviewer)):
    job = jobs.submit("email_send", {"ids": body.ids}, user.username)
    return {"job_id": job.id}


@router.post("/notifications/cancel")
def cancel(body: IdsIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    n = 0
    for note in db.scalars(select(Notification).where(Notification.id.in_(body.ids),
                                                      Notification.status.in_(notify.UNSENT))):
        note.status, note.error = "cancelled", f"Cancelled by {user.username}"
        n += 1
    db.commit()
    return {"cancelled": n}


class GenerateIn(BaseModel):
    idea_ids: list[int] | None = None
    phase: int | None = None  # 1 = shortlist/reject decisions, 2 = final verdicts, None = both


@router.post("/notifications/generate")
def generate(body: GenerateIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Queue emails for ideas that already have a decision but no pending/sent email for it."""
    q = select(Idea)
    if body.idea_ids:
        q = q.where(Idea.id.in_(body.idea_ids))
    created, skipped = 0, 0
    for idea in db.scalars(q):
        targets = []
        if body.phase in (None, 1) and idea.final_decision in notify.PHASE1_EVENTS:
            targets.append((idea.final_decision, idea.decision_reason))
        if body.phase in (None, 2) and idea.final_verdict in notify.PHASE2_EVENTS:
            targets.append((idea.final_verdict, idea.verdict_reason))
        for event, reason in targets:
            exists = db.scalar(select(Notification.id).where(
                Notification.idea_id == idea.id, Notification.event == event,
                Notification.status.in_(["pending", "needs_address", "sending", "sent"])))
            if exists:
                skipped += 1
                continue
            if notify.queue(db, idea, event, reason, user.username, force=True):
                created += 1
    db.commit()
    return {"created": created, "skipped": skipped}
