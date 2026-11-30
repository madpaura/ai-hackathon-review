"""Email notifications to idea submitters: SMTP config, templates, outbox, sending.

Decisions queue an outbox entry (status `pending`). An admin reviews and sends,
unless `auto_send` is on. Changing a decision cancels any unsent email for the
earlier decision, so a submitter never gets a stale message.
"""
from __future__ import annotations

import base64
import hashlib
import html
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import AppSetting, AuditEvent, Idea, Notification, User, now
from . import jobs
from .prompts import render

log = logging.getLogger(__name__)

PHASE1_EVENTS = ("SHORTLISTED", "REJECTED", "ON_HOLD")
PHASE2_EVENTS = ("WINNER", "FINALIST", "NOT_SELECTED")
INVITE_EVENTS = ("FINAL_INVITE",)  # manual: "here is your submission link"
ALL_EVENTS = PHASE1_EVENTS + INVITE_EVENTS + PHASE2_EVENTS
LINK_EVENTS = ("SHORTLISTED", "FINAL_INVITE")
UNSENT = ("pending", "needs_address", "failed")
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")

DEFAULT_CONFIG: dict = {
    "enabled": False,            # queue emails when decisions are made
    "auto_send": False,          # send immediately instead of waiting in the outbox
    "events": ["SHORTLISTED", "REJECTED", "WINNER", "FINALIST", "NOT_SELECTED"],
    "host": "", "port": 587, "security": "starttls",  # starttls | ssl | none
    "username": "", "password_enc": "",
    "from_email": "", "from_name": "AI Hackathon Panel", "reply_to": "",
    "cc": "",                    # comma-separated, added to every email
    "cc_team_members": False,    # also CC team members whose address can be resolved
    "address_pattern": "",       # fallback when no email column, e.g. {employee_id}@example.com
    "include_reason": False,     # put the panel's decision reason into {{feedback}}
    "hackathon_name": "AI Hackathon",
    "final_deadline": "",
    "app_url": "",
    "timeout": 20,
}

DEFAULT_TEMPLATES: dict[str, dict[str, str]] = {
    "SHORTLISTED": {
        "subject": "Congratulations! \"{{title}}\" is shortlisted for the {{hackathon_name}} final round",
        "body": """Hi {{first_name}},

Great news: your idea "{{title}}" ({{project_id}}) has been shortlisted for the final round of the {{hackathon_name}}.

{{feedback}}== Final round ==

{{final_round_guide}}

Submit your final artifacts (source code, presentation and demo video) here. No login is needed:
{{submission_link}}
(This link is personal to your team. It becomes active when the panel opens final submissions.)
{{deadline_line}}
Good luck. We look forward to seeing what you build!

{{from_name}}""",
    },
    "FINAL_INVITE": {
        "subject": "Your final submission link: \"{{title}}\" · {{hackathon_name}}",
        "body": """Hi {{first_name}},

The final round of the {{hackathon_name}} is open for "{{title}}" ({{project_id}}).

Upload your source code (zip/tar), presentation (PPT/DOC/MD/HTML/PDF) and demo video (MP4, max 100 MB) here. No login is needed:
{{submission_link}}
{{deadline_line}}
{{final_round_guide}}

Keep this link private: anyone with it can upload on behalf of your team.

{{from_name}}""",
    },
    "REJECTED": {
        "subject": "Update on your {{hackathon_name}} idea \"{{title}}\"",
        "body": """Hi {{first_name}},

Thank you for submitting "{{title}}" ({{project_id}}) to the {{hackathon_name}}.

We received many strong ideas, and after careful review the panel has not shortlisted yours for the final round this time.

{{feedback}}We really appreciate the effort you put in and encourage you to keep developing the idea and to take part in future events.

{{from_name}}""",
    },
    "ON_HOLD": {
        "subject": "Your {{hackathon_name}} idea \"{{title}}\" is on hold",
        "body": """Hi {{first_name}},

The panel has placed your idea "{{title}}" ({{project_id}}) on hold while we complete the review. We will update you soon.

{{feedback}}{{from_name}}""",
    },
    "WINNER": {
        "subject": "🏆 \"{{title}}\" is a winner of the {{hackathon_name}}!",
        "body": """Hi {{first_name}},

Congratulations! The panel has selected "{{title}}" ({{project_id}}) as a winner of the {{hackathon_name}}.

{{feedback}}We will be in touch shortly about recognition and next steps for taking the solution forward.

{{from_name}}""",
    },
    "FINALIST": {
        "subject": "\"{{title}}\" is a finalist of the {{hackathon_name}}",
        "body": """Hi {{first_name}},

Congratulations! "{{title}}" ({{project_id}}) has been recognised as a finalist of the {{hackathon_name}}.

{{feedback}}Thank you for an excellent final submission.

{{from_name}}""",
    },
    "NOT_SELECTED": {
        "subject": "Final results for \"{{title}}\": {{hackathon_name}}",
        "body": """Hi {{first_name}},

Thank you for taking "{{title}}" ({{project_id}}) all the way to the final round of the {{hackathon_name}}.

The panel has completed the final evaluation, and your entry was not among the selected solutions this time.

{{feedback}}Reaching the final round is a real achievement. Thank you for your work.

{{from_name}}""",
    },
}
PLACEHOLDERS = ["first_name", "name", "title", "project_id", "decision", "feedback", "reason", "team",
                "hackathon_name", "deadline_line", "final_deadline", "app_url", "from_name",
                "submission_link", "final_round_guide"]


# ---------------- config storage ----------------
def _fernet():
    from cryptography.fernet import Fernet
    key = base64.urlsafe_b64encode(hashlib.sha256(("smtp:" + get_settings().secret_key).encode()).digest())
    return Fernet(key)


def encrypt(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode() if secret else ""


def decrypt(token: str) -> str:
    if not token:
        return ""
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        log.warning("SMTP password cannot be decrypted (secret key changed?); re-enter it in Admin > Email")
        return ""


def _get(db: Session, key: str, default):
    row = db.get(AppSetting, key)
    return row.value if row and row.value is not None else default


def _put(db: Session, key: str, value) -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value))


def get_config(db: Session) -> dict:
    cfg = {**DEFAULT_CONFIG, **(_get(db, "email_config", {}) or {})}
    return cfg


def public_config(db: Session) -> dict:
    cfg = get_config(db)
    out = {k: v for k, v in cfg.items() if k != "password_enc"}
    out["password_set"] = bool(cfg.get("password_enc"))
    return out


def save_config(db: Session, data: dict, actor: str) -> dict:
    cfg = get_config(db)
    for k in DEFAULT_CONFIG:
        if k in data and k != "password_enc":
            cfg[k] = data[k]
    if data.get("password"):
        cfg["password_enc"] = encrypt(data["password"])
    if data.get("clear_password"):
        cfg["password_enc"] = ""
    cfg["port"] = int(cfg.get("port") or 0)
    if cfg["security"] not in ("starttls", "ssl", "none"):
        raise ValueError("security must be starttls, ssl or none")
    cfg["events"] = [e for e in cfg.get("events", []) if e in ALL_EVENTS]
    for k in ("from_email", "reply_to"):
        if cfg.get(k) and not EMAIL_RE.match(cfg[k]):
            raise ValueError(f"{k} is not a valid email address")
    if cfg.get("address_pattern") and "{" not in cfg["address_pattern"]:
        raise ValueError("address_pattern must contain a placeholder such as {employee_id}")
    _put(db, "email_config", cfg)
    safe = {k: v for k, v in data.items() if k not in ("password", "password_enc")}
    db.add(AuditEvent(actor_name=actor, action="email.config", details=safe))
    db.commit()
    return public_config(db)


def get_templates(db: Session) -> dict[str, dict[str, str]]:
    stored = _get(db, "email_templates", {}) or {}
    return {e: {**DEFAULT_TEMPLATES[e], **stored.get(e, {})} for e in ALL_EVENTS}


def save_templates(db: Session, data: dict, actor: str) -> dict:
    stored = _get(db, "email_templates", {}) or {}
    for e, t in data.items():
        if e in ALL_EVENTS and isinstance(t, dict):
            stored[e] = {"subject": str(t.get("subject", "")), "body": str(t.get("body", ""))}
    _put(db, "email_templates", stored)
    db.add(AuditEvent(actor_name=actor, action="email.templates", details={"events": list(data)}))
    db.commit()
    return get_templates(db)


# ---------------- recipients & rendering ----------------
def _split_name(name: str) -> tuple[str, str]:
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p]
    return (parts[0] if parts else ""), (parts[-1] if len(parts) > 1 else "")


def _from_pattern(pattern: str, name: str, employee_id: str) -> str:
    if not pattern:
        return ""
    first, last = _split_name(name)
    if ("{employee_id}" in pattern and not employee_id) or ("{first}" in pattern and not first):
        return ""
    clean = lambda s: re.sub(r"[^a-z0-9._-]", "", s.lower())  # noqa: E731
    try:
        addr = pattern.format(employee_id=employee_id.strip(), first=clean(first), last=clean(last),
                              name=clean(name.replace(" ", ".")))
    except (KeyError, IndexError):
        return ""
    return addr if EMAIL_RE.match(addr) else ""


def resolve_recipient(idea: Idea, cfg: dict) -> str:
    if idea.submitter_email and EMAIL_RE.match(idea.submitter_email.strip()):
        return idea.submitter_email.strip()
    return _from_pattern(cfg.get("address_pattern", ""), idea.employee_name, idea.employee_id)


def team_member_emails(idea: Idea, cfg: dict) -> list[str]:
    out = []
    for m in re.split(r"[,;\n]+", idea.team_members or ""):
        m = m.strip()
        if not m:
            continue
        if EMAIL_RE.match(m):
            out.append(m)
            continue
        hit = re.match(r"(.+?)\s*[(<](.+?)[)>]$", m)  # "Name (E123)" or "Name <a@b.c>"
        name, ident = (hit.group(1), hit.group(2)) if hit else (m, "")
        if EMAIL_RE.match(ident):
            out.append(ident)
        elif addr := _from_pattern(cfg.get("address_pattern", ""), name, ident):
            out.append(addr)
    return out


def _fmt_deadline(iso: str) -> str:
    from .final_round import parse_deadline
    try:
        d = parse_deadline(iso)
    except ValueError:
        return iso
    if not d:
        return ""
    off = d.strftime("%z")
    return d.strftime("%d %b %Y, %H:%M") + (f" (UTC{off[:3]}:{off[3:]})" if off else "")


def context(idea: Idea, event: str, reason: str, cfg: dict, db: Session | None = None) -> dict[str, str]:
    first, _ = _split_name(idea.employee_name)
    include = cfg.get("include_reason") and reason.strip()
    return {
        "first_name": first or "there", "name": idea.employee_name or "", "title": idea.title,
        "project_id": idea.project_id, "decision": event.replace("_", " ").title(),
        "reason": reason if cfg.get("include_reason") else "",
        "feedback": f"Panel feedback: {reason.strip()}\n\n" if include else "",
        "team": idea.team_name or idea.team, "hackathon_name": cfg.get("hackathon_name") or "AI Hackathon",
        "final_deadline": cfg.get("final_deadline") or "",
        "deadline_line": f"Please submit by {cfg['final_deadline']}.\n" if cfg.get("final_deadline") else "",
        "app_url": cfg.get("app_url") or "", "from_name": cfg.get("from_name") or "The review panel",
        "submission_link": "", "final_round_guide": "",
    } | (_final_round_ctx(db, idea, event, cfg) if db is not None and event in LINK_EVENTS else {})


def _final_round_ctx(db: Session, idea: Idea, event: str, cfg: dict) -> dict[str, str]:
    from . import final_round as fr
    fcfg = fr.get_config(db)
    _, token = fr.ensure_link(db, idea)
    deadline = _fmt_deadline(fcfg.get("deadline", "")) or cfg.get("final_deadline") or ""
    return {"submission_link": fr.url_for(fcfg, token, cfg), "final_round_guide": fr.guide_text(fcfg),
            "final_deadline": deadline, "deadline_line": f"Deadline: {deadline}\n" if deadline else ""}


def build(db: Session, idea: Idea, event: str, reason: str) -> dict:
    cfg = get_config(db)
    tpl = get_templates(db)[event]
    ctx = context(idea, event, reason, cfg, db)
    cc = [c.strip() for c in (cfg.get("cc") or "").split(",") if c.strip()]
    if cfg.get("cc_team_members"):
        cc += team_member_emails(idea, cfg)
    to = resolve_recipient(idea, cfg)
    cc = [c for c in dict.fromkeys(cc) if c.lower() != to.lower()]
    return {"to_email": to, "cc": ", ".join(cc), "subject": render(tpl["subject"], **ctx).strip(),
            "body": render(tpl["body"], **ctx).strip() + "\n"}


# ---------------- outbox ----------------
def _group(event: str) -> tuple[str, ...]:
    if event in INVITE_EVENTS:
        return INVITE_EVENTS
    return PHASE1_EVENTS if event in PHASE1_EVENTS else PHASE2_EVENTS


def cancel_unsent(db: Session, idea_id: int, events: tuple[str, ...], why: str) -> int:
    n = 0
    for note in db.scalars(select(Notification).where(Notification.idea_id == idea_id,
                                                      Notification.event.in_(events),
                                                      Notification.status.in_(UNSENT))):
        note.status, note.error = "cancelled", why
        n += 1
    return n


def queue(db: Session, idea: Idea, event: str, reason: str, actor: str, force: bool = False) -> Notification | None:
    """Create an outbox entry for a decision. Returns None if email is off for this event."""
    cfg = get_config(db)
    if event not in ALL_EVENTS:
        return None
    if not force and (not cfg.get("enabled") or event not in cfg.get("events", [])):
        return None
    cancel_unsent(db, idea.id, _group(event), f"Superseded by {event}")
    msg = build(db, idea, event, reason)
    note = Notification(idea_id=idea.id, event=event, created_by=actor,
                        status="pending" if msg["to_email"] else "needs_address", **msg)
    db.add(note)
    db.flush()
    return note


def on_transition(db: Session, idea: Idea, to_state: str, reason: str, actor: User) -> Notification | None:
    """Hook called by the transition endpoint (inside its transaction)."""
    if to_state in ALL_EVENTS:
        return queue(db, idea, to_state, reason, actor.username)
    if to_state == "IN_REVIEW":
        cancel_unsent(db, idea.id, PHASE1_EVENTS, "Decision re-opened")
    elif to_state == "IN_FINAL_REVIEW":
        cancel_unsent(db, idea.id, PHASE2_EVENTS, "Verdict re-opened")
    return None


def auto_send_enabled(db: Session) -> bool:
    return bool(get_config(db).get("auto_send"))


# ---------------- SMTP ----------------
class SMTPConfigError(Exception):
    pass


def _connect(cfg: dict) -> smtplib.SMTP:
    if not cfg.get("host") or not cfg.get("from_email"):
        raise SMTPConfigError("SMTP host and From address must be configured in Admin > Email")
    timeout = int(cfg.get("timeout") or 20)
    ctx = ssl.create_default_context()
    if cfg["security"] == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(cfg["host"], int(cfg["port"] or 465), timeout=timeout, context=ctx)
    else:
        server = smtplib.SMTP(cfg["host"], int(cfg["port"] or 587), timeout=timeout)
        server.ehlo()
        if cfg["security"] == "starttls":
            server.starttls(context=ctx)
            server.ehlo()
    password = decrypt(cfg.get("password_enc", ""))
    if cfg.get("username"):
        server.login(cfg["username"], password)
    return server


def _message(cfg: dict, to: str, cc: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.get("from_name") or "", cfg["from_email"]))
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if cfg.get("reply_to"):
        msg["Reply-To"] = cfg["reply_to"]
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=cfg["from_email"].split("@")[-1])
    msg.set_content(body)
    msg.add_alternative(
        "<div style=\"font-family:Segoe UI,Arial,sans-serif;font-size:14px;line-height:1.5;color:#0f172a\">"
        + html.escape(body).replace("\n", "<br>") + "</div>", subtype="html")
    return msg


def send_test(db: Session, to: str) -> None:
    cfg = get_config(db)
    if not EMAIL_RE.match(to or ""):
        raise SMTPConfigError("Enter a valid test address")
    with _connect(cfg) as server:
        server.send_message(_message(cfg, to, "", f"Test email from {cfg.get('hackathon_name')} review system",
                                     "This is a test message. SMTP settings are working."))


def send_ids(ids: list[int], actor: str, progress=None, should_stop=None) -> dict:
    """Send the given outbox entries over one SMTP connection. Returns counts."""
    sent = failed = skipped = 0
    stopped = False
    with SessionLocal() as db:
        cfg = get_config(db)
        notes = list(db.scalars(select(Notification).where(Notification.id.in_(ids))
                                .order_by(Notification.id)))
        todo = [n for n in notes if n.status in ("pending", "failed")]
        skipped = len(notes) - len(todo)
        if not todo:
            return {"sent": 0, "failed": 0, "skipped": skipped}
        try:
            server = _connect(cfg)
        except (SMTPConfigError, smtplib.SMTPException, OSError) as e:
            for n in todo:
                n.status, n.error, n.attempts = "failed", f"Connection failed: {e}", n.attempts + 1
            db.commit()
            jobs.job_log(f"Could not connect to the mail server: {e}", "error")
            return {"sent": 0, "failed": len(todo), "skipped": skipped, "error": str(e)}
        try:
            for n in todo:
                if should_stop and should_stop():
                    stopped = True
                    break
                n.attempts += 1
                if not EMAIL_RE.match(n.to_email or ""):
                    n.status, n.error = "needs_address", "No valid recipient address"
                    failed += 1
                    jobs.job_log(f"✗ email #{n.id} ({n.event}): no valid recipient address", "warning")
                    continue
                try:
                    server.send_message(_message(cfg, n.to_email, n.cc, n.subject, n.body))
                    n.status, n.error, n.sent_at, n.sent_by = "sent", "", now(), actor
                    idea = db.get(Idea, n.idea_id)
                    db.add(AuditEvent(actor_name=actor, action="email.sent", target=idea.project_id if idea else "",
                                      details={"event": n.event, "to": n.to_email}))
                    sent += 1
                    jobs.job_log(f"✓ email #{n.id} ({n.event}) sent to {n.to_email}")
                except smtplib.SMTPRecipientsRefused as e:
                    n.status, n.error = "failed", f"Recipient refused: {e.recipients}"
                    failed += 1
                    jobs.job_log(f"✗ email #{n.id} to {n.to_email}: {n.error}", "error")
                except (smtplib.SMTPException, OSError) as e:
                    n.status, n.error = "failed", f"{type(e).__name__}: {e}"
                    failed += 1
                    jobs.job_log(f"✗ email #{n.id} to {n.to_email}: {n.error}", "error")
                db.commit()
                if progress:
                    progress()
        finally:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                pass
    out = {"sent": sent, "failed": failed, "skipped": skipped}
    if stopped:
        out["not_sent"] = len(todo) - sent - failed  # still pending in the Outbox
    return out


@jobs.register("email_send")
def job_send(ctx: jobs.JobContext) -> dict:
    ids = list(ctx.params.get("ids") or [])
    ctx.set_total(len(ids), f"Sending {len(ids)} emails")
    r = send_ids(ids, ctx.actor, progress=lambda: ctx.advance(), should_stop=ctx.is_cancelled)
    if "not_sent" in r:
        raise jobs.Cancelled({**r, "done": r["sent"] + r["failed"], "skipped": r["not_sent"]})
    return r
