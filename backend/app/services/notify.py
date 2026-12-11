"""Email notifications to idea submitters: SMTP config, templates, outbox, sending.

Decisions queue an outbox entry (status `pending`). An admin reviews and sends,
unless `auto_send` is on. Changing a decision cancels any unsent email for the
earlier decision, so a submitter never gets a stale message.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from datetime import datetime
from email.utils import formataddr, make_msgid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import AppSetting, AuditEvent, Idea, Notification, User, now
from . import email_md, jobs
from .prompts import render

log = logging.getLogger(__name__)

PHASE1_EVENTS = ("SHORTLISTED", "REJECTED", "ON_HOLD")
PHASE2_EVENTS = ("WINNER", "FINALIST", "NOT_SELECTED")
INVITE_EVENTS = ("FINAL_INVITE",)  # manual: "here is your submission link"
SUBMIT_EVENTS = ("SUBMISSION_RECEIVED",)  # sent straight away when a team submits (Final round setting)
UPDATE_EVENTS = ("UPDATE_INVITE",)  # manual: "review and update your idea" (Idea updates)
UPDATED_EVENTS = ("UPDATE_RECEIVED",)  # sent straight away when a team saves changes to their idea (Idea updates setting)
ALL_EVENTS = PHASE1_EVENTS + INVITE_EVENTS + UPDATE_EVENTS + UPDATED_EVENTS + SUBMIT_EVENTS + PHASE2_EVENTS
LINK_EVENTS = ("SHORTLISTED", "FINAL_INVITE", "UPDATE_INVITE", "SUBMISSION_RECEIVED")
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

Great news: your idea **"{{title}}"** ({{project_id}}) has been shortlisted for the final round of the {{hackathon_name}}.

{{feedback}}## Final round

{{final_round_guide}}

Submit your final artifacts (source code, presentation and demo video) here. No login is needed:
**{{submission_link}}**
*(This link is personal to your team. It becomes active when the panel opens final submissions.)*
{{deadline_line}}
Good luck. We look forward to seeing what you build!

{{from_name}}""",
    },
    "FINAL_INVITE": {
        "subject": "Your final submission link: \"{{title}}\" · {{hackathon_name}}",
        "body": """Hi {{first_name}},

The final round of the {{hackathon_name}} is open for **"{{title}}"** ({{project_id}}).

| What | Format |
|---|---|
| Source code | zip or tar |
| Presentation | PPT, DOC, MD, HTML or PDF |
| Demo video | MP4, max 100 MB |

Upload them here. No login is needed:
**{{submission_link}}**
{{deadline_line}}
{{final_round_guide}}

> Keep this link private: anyone with it can upload on behalf of your team.

{{from_name}}""",
    },
    "UPDATE_INVITE": {
        "subject": "Please review the details of \"{{title}}\" · {{hackathon_name}}",
        "body": """Hi {{first_name}},

You can now review the details you submitted for **"{{title}}"** ({{project_id}}) and correct anything that has changed.

You can update:
{{update_fields}}

Open your idea here. No login is needed:
**{{submission_link}}**
{{update_deadline_line}}
> Keep this link private: anyone with it can change your idea's details.

{{from_name}}""",
    },
    "SUBMISSION_RECEIVED": {
        "subject": "Received: your final submission for \"{{title}}\" · {{hackathon_name}}",
        "body": """Hi {{first_name}},

Thank you! We have received the final submission for **"{{title}}"** ({{project_id}}).

{{submission_summary}}

{{after_submit_note}}

If you did not submit this, contact the organisers straight away.

{{from_name}}""",
    },
    "UPDATE_RECEIVED": {
        "subject": "Saved: changes to \"{{title}}\" · {{hackathon_name}}",
        "body": """Hi {{first_name}},

We have saved the changes to the details of **"{{title}}"** ({{project_id}}).

{{update_summary}}

You can make further changes using the same link until updates close.

If you did not make these changes, contact the organisers straight away.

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

Congratulations! The panel has selected **"{{title}}"** ({{project_id}}) as a winner of the {{hackathon_name}}.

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
# Email basics: always available, written for the submitter.
EMAIL_PLACEHOLDERS: list[tuple[str, str]] = [
    ("first_name", "Submitter's first name (\"there\" when unknown)"), ("name", "Submitter's full name"),
    ("title", "Idea title"), ("project_id", "Project ID"), ("decision", "The decision for this email, e.g. Shortlisted"),
    ("feedback", "\"Panel feedback: <reason>\" when including reasons is on, otherwise empty"),
    ("reason", "Decision reason when including reasons is on, otherwise empty"), ("team", "Team name"),
    ("hackathon_name", "Hackathon name"), ("deadline_line", "\"Deadline: …\" line, or empty"),
    ("final_deadline", "Final submission deadline"), ("app_url", "Portal link"), ("from_name", "From name"),
    ("submission_link", "Final-round submission link (Shortlisted and Submission link emails)"),
    ("final_round_guide", "Final-round guide text (Shortlisted and Submission link emails)"),
    ("submission_summary", "Table of the files and links the team submitted, with the time (Submission received email)"),
    ("after_submit_note", "\"Your entry is now locked…\" or \"You can still replace files…\" (Submission received email)"),
    ("update_fields", "List of the details teams can update (Idea update link email)"),
    ("update_deadline", "Deadline for idea updates"),
    ("update_deadline_line", "\"Please update by …\" line, or empty (Idea update link email)"),
    ("update_summary", "The details the team changed, with the new values and the time (Update received email)"),
]
PLACEHOLDERS = [k for k, _ in EMAIL_PLACEHOLDERS]
# Every other idea field, by group. `internal` groups hold panel data: check before sending to submitters.
IDEA_GROUPS: list[tuple[str, bool, list[tuple[str, str]]]] = [
    ("Submission", False, [
        ("employee_name", "Employee name"), ("employee_id", "Employee ID"), ("submitter_email", "Submitter email"),
        ("group", "Group"), ("team_name", "Team name (2nd column)"), ("team_members", "Team members"),
        ("problem_statement", "Problem statement"), ("business_process", "Business processes & users"),
        ("why_now", "Why critical now"), ("impact", "Impact"), ("have_vs_build", "Already have vs will build"),
        ("attachments_raw", "Attachments (as submitted)"), ("submitted_decision", "Approve/Reject (as submitted)"),
        ("submitted_reason", "Reason (as submitted)"), ("entry_status", "Entry status"), ("category", "Category"),
        ("category_reasoning", "Category reasoning"), ("keywords", "Extracted keywords")]),
    ("Decision", True, [
        ("status", "Current status"), ("final_decision", "Shortlist decision"),
        ("decision_reason", "Shortlist decision reason (always filled)"), ("final_verdict", "Final verdict"),
        ("verdict_reason", "Final verdict reason (always filled)"), ("tags", "Tags")]),
    ("AI review", True, [
        ("ai_title", "AI title"), ("ai_summary", "AI summary"), ("ai_category", "AI category"),
        ("ai_keywords", "AI keywords"), ("ai_score", "AI score (0-100)"), ("ai_confidence", "AI confidence"),
        ("ai_recommendation", "AI recommendation"), ("ai_strengths", "Strengths (list)"),
        ("ai_weaknesses", "Weaknesses (list)"), ("red_flags", "Red flags (list)"),
        ("questions", "Open questions (list)"), ("claims_unsupported", "Unsupported claims (list)"),
        ("rank_overall", "Rank"), ("rank_in_cluster", "Rank in cluster"), ("percentile", "Percentile"),
        ("tier", "Tier"), ("cluster_label", "Cluster / theme"), ("theme_secondary", "Secondary theme")]),
    ("Panel review", True, [
        ("panel_avg", "Panel average"), ("panel_stdev", "Panel std dev"), ("reviews_count", "Number of reviews"),
        ("accept", "Accept votes"), ("reject", "Reject votes"), ("hold", "Hold votes"),
        ("p2_panel_avg", "Final-round panel average"), ("p2_reviews_count", "Final-round reviews")]),
    ("Final round", True, [
        ("repo_url", "Repository link"), ("video_url", "Demo video link"),
        ("final_submitted_at", "Final submission time"), ("p2_ai_score", "Final AI score"),
        ("p2_rank", "Final rank"), ("p2_summary", "Final AI summary"), ("p2_strengths", "Final strengths (list)"),
        ("p2_weaknesses", "Final weaknesses (list)"), ("p2_risks", "Final risks (list)")]),
]
_PANEL_KEYS = {"panel_avg", "panel_stdev", "reviews_count", "accept", "reject", "hold"}
_TOKEN = re.compile(r"\{\{\s*(\w+)\s*\}\}")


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


CUSTOM_PREFIX = "CUSTOM_"  # custom templates: CUSTOM_<n>, also the Notification.event of what they queue
CUSTOM_STARTER = {
    "subject": "{{hackathon_name}}: an update for \"{{title}}\"",
    "body": "Hi {{first_name}},\n\nWrite your message here.\n\n{{from_name}}",
    "cc": "",
}


def is_custom(key: str) -> bool:
    return key.startswith(CUSTOM_PREFIX)


def get_templates(db: Session) -> dict[str, dict]:
    """Built-in templates (one per decision) followed by the custom ones, in the order they were created."""
    stored = _get(db, "email_templates", {}) or {}
    out: dict[str, dict] = {e: {"cc": "", **DEFAULT_TEMPLATES[e], **stored.get(e, {}), "custom": False}
                            for e in ALL_EVENTS}
    customs = sorted((k for k in stored if is_custom(k)), key=lambda k: int(k[len(CUSTOM_PREFIX):] or 0))
    for k in customs:
        out[k] = {**CUSTOM_STARTER, **stored[k], "custom": True}
    return out


def template_label(db: Session, event: str) -> str:
    t = get_templates(db).get(event)
    if is_custom(event):
        return f"Custom: {t['name']}" if t else "Custom email (template deleted)"
    return event.replace("_", " ").title()


def save_templates(db: Session, data: dict, actor: str) -> dict:
    stored = _get(db, "email_templates", {}) or {}
    for e, t in data.items():
        if not isinstance(t, dict) or not (e in ALL_EVENTS or (is_custom(e) and e in stored)):
            continue
        stored[e] = {"subject": str(t.get("subject", "")), "body": str(t.get("body", "")),
                     "cc": str(t.get("cc", "") or "").strip()}
        if is_custom(e):
            stored[e]["name"] = str(t.get("name") or "").strip()[:120] or "Custom email"
    _put(db, "email_templates", stored)
    db.add(AuditEvent(actor_name=actor, action="email.templates", details={"events": list(data)}))
    db.commit()
    return get_templates(db)


def create_custom_template(db: Session, name: str, actor: str, copy_of: str | None = None) -> str:
    stored = _get(db, "email_templates", {}) or {}
    seq = int(_get(db, "email_custom_seq", 0) or 0) + 1  # never reused, so old outbox entries keep their meaning
    key = f"{CUSTOM_PREFIX}{seq}"
    src = get_templates(db).get(copy_of or "") or CUSTOM_STARTER
    stored[key] = {"name": name.strip()[:120] or f"Custom email {seq}", "subject": src["subject"],
                   "body": src["body"], "cc": src.get("cc", "")}
    _put(db, "email_custom_seq", seq)
    _put(db, "email_templates", stored)
    db.add(AuditEvent(actor_name=actor, action="email.template_create", target=stored[key]["name"], details={"key": key}))
    db.commit()
    return key


def delete_custom_template(db: Session, key: str, actor: str) -> bool:
    stored = _get(db, "email_templates", {}) or {}
    if not is_custom(key) or key not in stored:
        return False
    t = stored.pop(key)
    _put(db, "email_templates", stored)
    db.add(AuditEvent(actor_name=actor, action="email.template_delete", target=t.get("name", key),
                      details={"key": key, "subject": t.get("subject", "")}))
    db.commit()
    return True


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


def entry_address(entry: str, cfg: dict) -> str:
    """An address for one list entry: "a@b.c", "Name <a@b.c>", "Name (E123)", "E123" or "Name"
    (the last three through the address pattern). Empty when none can be found."""
    m = entry.strip().strip("-*• ").strip()
    if EMAIL_RE.match(m):
        return m
    hit = re.match(r"(.+?)\s*[(<](.+?)[)>]$", m)  # "Name (E123)" or "Name <a@b.c>"
    name, ident = (hit.group(1), hit.group(2).strip()) if hit else (m, "")
    if EMAIL_RE.match(ident):
        return ident
    if not hit and re.fullmatch(r"[\w.-]*\d[\w.-]*", m):  # a bare ID such as E123
        name, ident = "", m
    return _from_pattern(cfg.get("address_pattern", ""), name, ident)


def addresses(text: str, cfg: dict) -> tuple[list[str], list[str]]:
    """(addresses, entries that are not addresses) for comma/semicolon/line separated text."""
    found, skipped = [], []
    for part in re.split(r"[,;\n]+", text or ""):
        if not part.strip():
            continue
        if addr := entry_address(part, cfg):
            found.append(addr)
        else:
            skipped.append(part.strip()[:80])
    return found, skipped


def team_member_emails(idea: Idea, cfg: dict) -> list[str]:
    return addresses(idea.team_members or "", cfg)[0]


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


def context(idea: Idea, event: str, reason: str, cfg: dict, db: Session | None = None,
            preview: bool = False) -> dict[str, str]:
    first, _ = _split_name(idea.employee_name)
    include = cfg.get("include_reason") and reason.strip()
    return {
        "first_name": first or "there", "name": idea.employee_name or "", "title": idea.title,
        "project_id": idea.project_id,
        "decision": (idea.final_verdict or idea.final_decision or idea.status or "").replace("_", " ").title()
        if is_custom(event) else event.replace("_", " ").title(),
        "reason": reason if cfg.get("include_reason") else "",
        "feedback": f"**Panel feedback:** {reason.strip()}\n\n" if include else "",
        "team": idea.team_name or idea.team, "hackathon_name": cfg.get("hackathon_name") or "AI Hackathon",
        "final_deadline": cfg.get("final_deadline") or "",
        "deadline_line": f"Please submit by {cfg['final_deadline']}.\n" if cfg.get("final_deadline") else "",
        "app_url": cfg.get("app_url") or "", "from_name": cfg.get("from_name") or "The review panel",
        "submission_link": "", "final_round_guide": "", "submission_summary": "", "after_submit_note": "",
        "update_fields": "", "update_deadline": "", "update_deadline_line": "", "update_summary": "",
    } | (_final_round_ctx(db, idea, event, cfg, preview) if db is not None and event in LINK_EVENTS else {}) \
      | (_submitted_ctx(db, idea) if db is not None and event in SUBMIT_EVENTS else {}) \
      | (_update_ctx(db) if db is not None and event in UPDATE_EVENTS else {}) \
      | (_updated_ctx(db, idea) if db is not None and event in UPDATED_EVENTS else {})


_SUBMIT_KEYS = {"submission_summary", "after_submit_note"}


def _submitted_ctx(db: Session, idea: Idea) -> dict[str, str]:
    from . import final_round as fr
    from ..models import SubmissionLink
    fcfg = fr.get_config(db)
    link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == idea.id))
    return {"submission_summary": fr.submission_summary(db, idea, fcfg), "after_submit_note": fr.after_submit_note(fcfg, link)}


_UPDATE_KEYS = {"update_fields", "update_deadline", "update_deadline_line"}


def _update_ctx(db: Session) -> dict[str, str]:
    from . import idea_updates
    ucfg = idea_updates.get_config(db)
    deadline = _fmt_deadline(ucfg.get("deadline", ""))
    return {"update_fields": "\n".join(f"- {f.label}" for f in idea_updates.editable(db, ucfg)),
            "update_deadline": deadline, "update_deadline_line": f"Please make your changes by {deadline}.\n" if deadline else ""}


_UPDATED_KEYS = {"update_summary"}


def _updated_ctx(db: Session, idea: Idea) -> dict[str, str]:
    """What the team changed since the last "Update received" email that went out."""
    from . import idea_updates
    last = db.scalar(select(Notification.created_at).where(
        Notification.idea_id == idea.id, Notification.event.in_(UPDATED_EVENTS), Notification.status == "sent")
        .order_by(Notification.created_at.desc()).limit(1))
    return {"update_summary": idea_updates.changes_summary(db, idea, since=last)}


_LINK_KEYS = {"submission_link", "final_round_guide"}  # only these need (and create) a submission link


def _final_round_ctx(db: Session, idea: Idea, event: str, cfg: dict, preview: bool = False) -> dict[str, str]:
    from . import final_round as fr
    from ..models import SubmissionLink
    fcfg = fr.get_config(db)
    if preview:  # never create a link just to show a preview
        link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == idea.id))
        token = decrypt(link.token_enc) if link else "<link-created-when-the-email-is-queued>"
    else:
        _, token = fr.ensure_link(db, idea)
    deadline = _fmt_deadline(fcfg.get("deadline", "")) or cfg.get("final_deadline") or ""
    return {"submission_link": fr.url_for(fcfg, token, cfg), "final_round_guide": fr.guide_text(fcfg),
            "final_deadline": deadline, "deadline_line": f"Deadline: {deadline}\n" if deadline else ""}


# ---------------- all idea fields as placeholders ----------------
def _col_key(header: str) -> str:
    return "col_" + (re.sub(r"[^a-z0-9]+", "_", str(header).lower()).strip("_")[:60] or "column")


def _imported_columns(db: Session) -> dict[str, str]:
    """col_<slug> -> header, for extra imported columns that are not reference fields."""
    from . import reference
    fields = reference.all_fields(db)
    out: dict[str, str] = {}
    for raw in db.scalars(select(Idea.raw_json)):
        for h in ((raw or {}).get("extra_columns") or {}):
            k = _col_key(h)
            if k not in out and not reference.match_field(fields, h):
                out[k] = h
            if len(out) >= 300:
                return out
    return out


def placeholder_catalog(db: Session) -> list[dict]:
    """Every placeholder a template can use, grouped. internal=True: panel data, not meant for submitters."""
    from . import prompts as P
    from . import reference
    groups = [{"group": "Email", "internal": False,
               "items": [{"key": k, "label": d} for k, d in EMAIL_PLACEHOLDERS]}]
    seen = set(PLACEHOLDERS)
    for name, internal, items in IDEA_GROUPS:
        groups.append({"group": name, "internal": internal, "items": [{"key": k, "label": d} for k, d in items]})
        seen |= {k for k, _ in items}
    from . import fields
    added = [{"key": f.data_key, "label": f.label} for f in fields.all_defs(db) if not f.builtin]
    if added:
        groups.append({"group": "Entry form (added questions)", "internal": False, "items": added})
        seen |= {a["key"] for a in added}
    scores = []
    for phase, prefix, tag in ((1, "score_", "Shortlist"), (2, "p2_", "Final")):
        for c in P.criteria(db, phase):
            if f"{prefix}{c.key}" not in seen:
                seen.add(f"{prefix}{c.key}")
                scores.append({"key": f"{prefix}{c.key}", "label": f"{tag} AI score: {c.name}"})
    if scores:
        groups.append({"group": "Criterion scores", "internal": True, "items": scores})
    refs = [{"key": f"ref_{f.key}", "label": f.label + (" (admin only)" if f.admin_only else "")}
            for f in reference.all_fields(db)]
    if refs:
        groups.append({"group": "Reference data (imported)", "internal": True, "items": refs})
    cols = [{"key": k, "label": h} for k, h in _imported_columns(db).items() if k not in seen]
    if cols:
        groups.append({"group": "Other imported columns", "internal": False, "items": cols})
    return groups


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else f"{v:.1f}"
    if isinstance(v, datetime):
        return v.strftime("%d %b %Y, %H:%M")
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_fmt(x)}" for k, x in v.items() if x not in (None, "", []))
    if isinstance(v, (list, tuple)):
        items = [_fmt(x) for x in v if x not in (None, "")]
        return "\n".join(f"- {x}" for x in items if x)
    return str(v)


def idea_values(db: Session, idea: Idea, keys: set[str]) -> dict[str, str]:
    """Values for the requested non-email placeholders (only what the template uses is computed)."""
    out: dict[str, str] = {}
    simple = {k for _, _, items in IDEA_GROUPS for k, _ in items} - _PANEL_KEYS - {"p2_panel_avg", "p2_reviews_count"}
    for k in keys & simple:
        out[k] = _fmt(getattr(idea, k, None))
    if keys & _PANEL_KEYS:
        from .panel import panel_stats
        st = panel_stats(db, 1).get(idea.id, {})
        out |= {k: _fmt(st.get(k) if st.get(k) is not None else (0 if k in ("reviews_count", "accept", "reject", "hold")
                                                                 else None)) for k in keys & _PANEL_KEYS}
    if keys & {"p2_panel_avg", "p2_reviews_count"}:
        from .panel import panel_stats
        st = panel_stats(db, 2).get(idea.id, {})
        out |= {"p2_panel_avg": _fmt(st.get("panel_avg")), "p2_reviews_count": _fmt(st.get("reviews_count") or 0)}
    for k in keys:
        if k in out:
            continue
        if k.startswith("score_"):
            v = (idea.ai_scores or {}).get(k[6:])
            out[k] = _fmt(v.get("score") if isinstance(v, dict) else v)
        elif k.startswith("p2_") and k[3:] in (idea.p2_scores or {}):
            v = idea.p2_scores[k[3:]]
            out[k] = _fmt(v.get("score") if isinstance(v, dict) else v)
        elif k.startswith("ref_"):
            out[k] = str((idea.ref_data or {}).get(k[4:]) or "")
        elif k.startswith("f_"):
            out[k] = str((idea.answers or {}).get(k[2:]) or "")
        elif k.startswith("col_"):
            extra = (idea.raw_json or {}).get("extra_columns") or {}
            out[k] = next((str(v).strip() for h, v in extra.items() if _col_key(h) == k), "")
    return out


def used_keys(*texts: str) -> set[str]:
    return {m.group(1) for t in texts for m in _TOKEN.finditer(t or "")}


def build(db: Session, idea: Idea, event: str, reason: str, tpl: dict | None = None) -> dict:
    return _build(db, idea, event, reason, tpl)[0]


def _build(db: Session, idea: Idea, event: str, reason: str, tpl: dict | None = None,
           preview: bool = False) -> tuple[dict, dict]:
    cfg = get_config(db)
    tpl = tpl or get_templates(db)[event]
    ctx = context(idea, event, reason, cfg, db, preview)
    used = used_keys(tpl["subject"], tpl["body"], tpl.get("cc", ""))
    if is_custom(event) and used & _LINK_KEYS:  # a custom email to a finalist may carry their submission link
        ctx |= _final_round_ctx(db, idea, event, cfg, preview)
    if is_custom(event) and used & _SUBMIT_KEYS:
        ctx |= _submitted_ctx(db, idea)
    if is_custom(event) and used & _UPDATE_KEYS:
        ctx |= _update_ctx(db)
    if is_custom(event) and used & _UPDATED_KEYS:
        ctx |= _updated_ctx(db, idea)
    extra = used - set(ctx)
    if extra:
        ctx |= idea_values(db, idea, extra)
    cc = [c.strip() for c in (cfg.get("cc") or "").split(",") if c.strip()]
    # this template's CC: typed addresses and {{fields}} (an email, or names/IDs through the address pattern)
    tpl_cc, skipped = addresses(render(tpl.get("cc", ""), **ctx), cfg)
    cc += tpl_cc
    if cfg.get("cc_team_members"):
        cc += team_member_emails(idea, cfg)
    to = resolve_recipient(idea, cfg)
    seen, out_cc = {to.lower()}, []
    for c in cc:
        if c.lower() not in seen:
            seen.add(c.lower())
            out_cc.append(c)
    out = {"to_email": to, "cc": ", ".join(out_cc), "subject": render(tpl["subject"], **ctx).strip(),
           "body": render(tpl["body"], **ctx).strip() + "\n"}
    return out, ctx | {"_cc_skipped": skipped}


def preview(db: Session, idea: Idea, event: str, reason: str, tpl: dict | None = None) -> dict:
    """Render a template (saved or unsaved) for one idea, without creating links or queueing anything."""
    tpl = tpl or get_templates(db)[event]
    out, ctx = _build(db, idea, event, reason, tpl, preview=True)
    used = used_keys(tpl["subject"], tpl["body"], tpl.get("cc", ""))
    catalog = placeholder_catalog(db)
    known = {i["key"] for g in catalog for i in g["items"]}
    internal = {i["key"] for g in catalog if g["internal"] for i in g["items"]}
    cfg = get_config(db)
    sender = formataddr((cfg.get("from_name") or "", cfg["from_email"])) if cfg.get("from_email") else ""
    return out | {"html": html_body(out["body"], db), "text": email_md.to_text(out["body"]), "from": sender,
                  "idea": {"id": idea.id, "project_id": idea.project_id, "title": idea.title},
                  "unknown": sorted(used - known), "empty": sorted(k for k in used & known if not str(ctx.get(k, "")).strip()),
                  "internal": sorted(used & internal), "cc_skipped": ctx.get("_cc_skipped", [])}


def sample_idea(db: Session, event: str) -> Idea | None:
    """An idea that fits the event, for previews."""
    if is_custom(event):  # custom emails go to final-round participants
        from ..state import PHASE2_STATES
        return db.scalar(select(Idea).where(Idea.status.in_(PHASE2_STATES)).order_by(Idea.project_id).limit(1)) \
            or db.scalar(select(Idea).order_by(Idea.id).limit(1))
    if event in SUBMIT_EVENTS:
        return db.scalar(select(Idea).where(Idea.final_submitted_at.is_not(None)).order_by(Idea.id).limit(1)) \
            or db.scalar(select(Idea).where(Idea.final_decision == "SHORTLISTED").order_by(Idea.id).limit(1)) \
            or db.scalar(select(Idea).order_by(Idea.id).limit(1))
    if event in UPDATED_EVENTS:
        target = db.scalar(select(AuditEvent.target).where(AuditEvent.action == "idea_updates.change")
                           .order_by(AuditEvent.id.desc()).limit(1))
        found = db.scalar(select(Idea).where(Idea.project_id == target)) if target else None
        if found:
            return found
    col = Idea.final_verdict if event in PHASE2_EVENTS else Idea.final_decision
    want = "SHORTLISTED" if event in INVITE_EVENTS + UPDATE_EVENTS + UPDATED_EVENTS else event
    return db.scalar(select(Idea).where(col == want).order_by(Idea.id).limit(1)) \
        or db.scalar(select(Idea).order_by(Idea.id).limit(1))


# ---------------- outbox ----------------
def _group(event: str) -> tuple[str, ...]:
    if event in INVITE_EVENTS:
        return INVITE_EVENTS
    if event in SUBMIT_EVENTS:
        return SUBMIT_EVENTS
    if event in UPDATE_EVENTS:
        return UPDATE_EVENTS
    if event in UPDATED_EVENTS:
        return UPDATED_EVENTS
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


def latest_reason(idea: Idea) -> str:
    return (idea.verdict_reason if idea.final_verdict else idea.decision_reason) or ""


def queue_custom(db: Session, idea: Idea, key: str, actor: str) -> Notification:
    """Queue a custom email for one idea. Unlike decision emails it never cancels other unsent emails."""
    msg = build(db, idea, key, latest_reason(idea))
    note = Notification(idea_id=idea.id, event=key, created_by=actor,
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


def _message(cfg: dict, to: str, cc: str, subject: str, body: str, db: Session | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((cfg.get("from_name") or "", cfg["from_email"]))
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if cfg.get("reply_to"):
        msg["Reply-To"] = cfg["reply_to"]
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=cfg["from_email"].split("@")[-1])
    msg.set_content(email_md.to_text(body))
    from . import theme
    html, related = theme.render(db, body, hackathon_name=cfg.get("hackathon_name") or "") if db is not None \
        else (email_md.to_html(body), [])
    msg.add_alternative(html, subtype="html")
    if related:  # theme images travel inside the message (multipart/related), so they show without downloading
        part = msg.get_payload()[1]
        for cid, data, mime in related:
            maintype, subtype = mime.split("/", 1)
            part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>", disposition="inline",
                             filename=f"{cid.split('-')[0]}.{'png' if subtype == 'png' else 'jpg'}")
    return msg


def html_body(body: str, db: Session | None = None) -> str:
    """Email bodies are Markdown (see email_md): this is the HTML part, in the event theme when it is on.
    For showing in the browser: theme images are inlined as data: URLs."""
    if db is None:
        return email_md.to_html(body)
    from . import theme
    return theme.render(db, body, inline_images=False, hackathon_name=get_config(db).get("hackathon_name") or "")[0]


def send_test(db: Session, to: str) -> None:
    cfg = get_config(db)
    if not EMAIL_RE.match(to or ""):
        raise SMTPConfigError("Enter a valid test address")
    with _connect(cfg) as server:
        server.send_message(_message(cfg, to, "", f"Test email from {cfg.get('hackathon_name')} review system",
                                     "This is a test message. SMTP settings are working.", db))


def email_ready(db: Session) -> bool:
    cfg = get_config(db)
    return bool(cfg.get("host") and cfg.get("from_email"))


def send_direct(db: Session, to: str, subject: str, body: str) -> None:
    """Send one message now, outside the Outbox (for one-time codes, which must not be stored).
    Raises SMTPConfigError, smtplib.SMTPException or OSError."""
    cfg = get_config(db)
    if not EMAIL_RE.match(to or ""):
        raise SMTPConfigError("No valid recipient address")
    with _connect(cfg) as server:
        server.send_message(_message(cfg, to, "", subject, body, db))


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
                    server.send_message(_message(cfg, n.to_email, n.cc, n.subject, n.body, db))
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
