"""Idea updates: teams of selected ideas correct chosen fields of their original submission.

They use their final-round link (same page, same email code and rate limits). An admin picks which fields can
be changed, opens or closes the window (optionally with a deadline) and enables it per idea. Every change is
kept in the audit log with the value before and after, so the original submission is never lost.
"""
from __future__ import annotations

import re
from datetime import date

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models import AppSetting, AuditEvent, Idea, SubmissionLink, now
from . import fields
from .final_round import parse_deadline

DEFAULT_CONFIG: dict = {
    "open": False,       # global switch: teams can change fields only while this is on
    "deadline": "",      # ISO 8601; after it, changes are refused
    "fields": ["team_name", "team_members"],  # keys teams may change
    "confirm_email": True,  # email the team what they changed, straight away
    "hidden_fields": [],    # keys left out of "As you submitted it" (fields teams can't change that they don't see)
    "note_md": "Please check the details of your idea below and correct anything that is out of date, "
               "for example who is on your team.",
}
# Not questions on the entry form, but part of the submission teams often need to correct
TEAM_FIELDS = [
    fields.FieldDef(key="team_name", label="Team name", kind="text", idea_column="team_name"),
    fields.FieldDef(key="team_members", label="Team members", kind="longtext", idea_column="team_members",
                    help="One per line, with each member's email address or employee ID.", max_len=3000),
]
CLOSED_STATES = ("WITHDRAWN", "REJECTED", "NOT_SELECTED", "WINNER", "FINALIST")
AUDIT_MAX = 4000  # characters of each old/new value kept in the audit log
SUMMARY_MAX = 600  # characters of each new value shown in that email


def get_config(db: Session) -> dict:
    row = db.get(AppSetting, "idea_updates")
    stored = (row.value if row and isinstance(row.value, dict) else {}) or {}
    return {**DEFAULT_CONFIG, **stored}


def candidates(db: Session) -> list[fields.FieldDef]:
    """Fields that can be offered for updating: team name and members, then the active entry-form questions."""
    return TEAM_FIELDS + fields.entry(db)


def questions(db: Session) -> list[fields.FieldDef]:
    """The organisers' questions (Admin > Final round > Idea updates): asked of every team that may update."""
    return fields.update_questions(db)


def save_config(db: Session, data: dict, actor: str) -> dict:
    cfg = get_config(db)
    for k in DEFAULT_CONFIG:
        if k in data:
            cfg[k] = data[k]
    cfg["open"] = bool(cfg["open"])
    cfg["confirm_email"] = bool(cfg["confirm_email"])
    if cfg["deadline"]:
        try:
            parse_deadline(cfg["deadline"])
        except ValueError as e:
            raise HTTPException(400, f"Deadline must be an ISO date-time, e.g. 2026-12-15T18:00:00+05:30 ({e})") from e
    known = {f.key for f in candidates(db)}
    unknown = [k for k in [*(cfg["fields"] or []), *(cfg["hidden_fields"] or [])] if k not in known]
    if unknown:
        raise HTTPException(400, f"Unknown field(s): {', '.join(unknown)}")
    cfg["fields"] = list(dict.fromkeys(cfg["fields"] or []))
    cfg["hidden_fields"] = list(dict.fromkeys(cfg["hidden_fields"] or []))
    cfg["note_md"] = str(cfg.get("note_md") or "")[:5000]
    row = db.get(AppSetting, "idea_updates")
    if row:
        row.value = cfg
    else:
        db.add(AppSetting(key="idea_updates", value=cfg))
    db.add(AuditEvent(actor_name=actor, action="idea_updates.config",
                      details={k: cfg[k] for k in ("open", "deadline", "fields", "hidden_fields", "confirm_email")}))
    db.commit()
    return cfg


def deadline_passed(cfg: dict) -> bool:
    from datetime import datetime, timezone
    d = parse_deadline(cfg.get("deadline", ""))
    return bool(d and datetime.now(timezone.utc) > d)


def editable(db: Session, cfg: dict) -> list[fields.FieldDef]:
    """The chosen fields, then every active organisers' question."""
    allowed = set(cfg.get("fields") or [])
    return [f for f in candidates(db) if f.key in allowed] + questions(db)


def access_state(db: Session, cfg: dict, link: SubmissionLink | None, idea: Idea) -> tuple[bool, str]:
    """(can_edit, reason)."""
    if idea.status in CLOSED_STATES:
        return False, "closed_decided"
    if not link or not link.edit_enabled:
        return False, "not_enabled"
    if not cfg.get("open"):
        return False, "closed"
    if deadline_passed(cfg):
        return False, "deadline_passed"
    if not editable(db, cfg):
        return False, "no_fields"
    return True, "open"


def view(db: Session, cfg: dict, link: SubmissionLink | None, idea: Idea, show_values: bool = True) -> dict:
    """What the team sees: their submission, with the fields they may change marked editable.
    Without show_values (email code required but not entered yet) only the questions are listed."""
    can, reason = access_state(db, cfg, link, idea)
    allowed = {f.key for f in editable(db, cfg)}
    hidden = set(cfg.get("hidden_fields") or [])
    shown = [f for f in candidates(db) if f.key in allowed or (f.key not in hidden and fields.value(idea, f).strip())]
    shown += questions(db)
    return {
        "enabled": bool(link and link.edit_enabled), "can_edit": can, "reason": reason,
        "deadline": cfg.get("deadline") or "", "deadline_passed": deadline_passed(cfg), "values_hidden": not show_values,
        "note_md": cfg.get("note_md") or "", "edited_at": _iso(link.edited_at) if link else None,
        "fields": [{"key": f.key, "label": f.label, "help": f.help, "kind": f.kind, "options": list(f.options),
                    "required": f.required, "limit": f.limit, "value": fields.value(idea, f) if show_values else "",
                    "editable": f.key in allowed, "question": f.scope == "update"} for f in shown],
    }


def _iso(d):
    from .final_round import iso
    return iso(d)


# ---------------- applying a team's changes ----------------
def _clean(f: fields.FieldDef, raw) -> str:
    v = "" if raw is None else str(raw)
    v = v.replace("\r\n", "\n").strip()
    if f.kind != "longtext":
        v = " ".join(v.split())
    if len(v) > f.limit:
        raise HTTPException(400, f"{f.label}: at most {f.limit} characters")
    if not v:
        if f.required:
            raise HTTPException(400, f"{f.label} can't be empty")
        return v
    if f.kind == "number" and not re.fullmatch(r"-?\d+(\.\d+)?", v.replace(",", "")):
        raise HTTPException(400, f"{f.label} must be a number")
    if f.kind == "choice" and v not in f.options:
        raise HTTPException(400, f"{f.label} must be one of: {', '.join(f.options)}")
    if f.kind == "yesno":
        v = next((o for o in fields.YES_NO if o.lower() == v.lower()), "")
        if not v:
            raise HTTPException(400, f"{f.label} must be Yes or No")
    if f.kind == "multichoice":
        picked = {p.strip() for p in v.split(";") if p.strip()}
        bad = picked - set(f.options)
        if bad:
            raise HTTPException(400, f"{f.label}: not an option: {', '.join(sorted(bad))}")
        v = fields.MULTI_SEP.join(o for o in f.options if o in picked)
        if not v and f.required:
            raise HTTPException(400, f"{f.label} can't be empty")
    if f.kind == "link" and not re.match(r"^https?://\S+$", v):
        raise HTTPException(400, f"{f.label} must be a link starting with https:// or http://")
    if f.kind == "date":
        try:
            date.fromisoformat(v)
        except ValueError as e:
            raise HTTPException(400, f"{f.label} must be a date (YYYY-MM-DD)") from e
    return v


def apply(db: Session, cfg: dict, link: SubmissionLink, idea: Idea, values: dict) -> list[str]:
    """Save the team's changes to allowed fields. Returns the labels of the fields that changed."""
    allowed = {f.key: f for f in editable(db, cfg)}
    refused = [k for k in values if k not in allowed]
    if refused:
        raise HTTPException(400, "These details can't be changed: " + ", ".join(refused))
    changes: dict[str, list[str]] = {}
    new = {k: _clean(allowed[k], v) for k, v in values.items()}  # check everything before changing anything
    missing = [q.label for q in questions(db) if q.required and not new.get(q.key, fields.value(idea, q)).strip()]
    if missing:
        raise HTTPException(400, "Please answer: " + ", ".join(missing))
    for k, v in new.items():
        f = allowed[k]
        old = fields.value(idea, f)
        if old.strip() != v:
            fields.set_value(idea, f, v)
            changes[k] = [old[:AUDIT_MAX], v[:AUDIT_MAX]]
    if changes:
        link.edited_at = now()
        db.add(AuditEvent(actor_name=f"submitter:{idea.project_id}", action="idea_updates.change",
                          target=idea.project_id,
                          details={"changes": changes, "labels": {k: allowed[k].label for k in changes}}))
    return [allowed[k].label for k in changes]


# ---------------- the "Update received" email ----------------
def changes_summary(db: Session, idea: Idea, since=None) -> str:
    """Markdown list of the fields the team changed (after `since`), each with its latest value and the time."""
    from sqlalchemy import select
    from .final_round import _aware, _md_cell
    q = select(AuditEvent).where(AuditEvent.action == "idea_updates.change", AuditEvent.target == idea.project_id)
    if since is not None:
        q = q.where(AuditEvent.created_at > since)
    latest: dict[str, tuple[str, str]] = {}  # key -> (label, new value), in the order first changed
    when = None
    for ev in db.scalars(q.order_by(AuditEvent.id)):
        d = ev.details or {}
        for k, (_, new) in (d.get("changes") or {}).items():
            latest[k] = ((d.get("labels") or {}).get(k, k), new)
        when = ev.created_at
    if not latest:
        return "No changes have been recorded yet."
    lines = []
    for label, new in latest.values():
        v = (new or "").strip()
        v = v if len(v) <= SUMMARY_MAX else v[:SUMMARY_MAX].rstrip() + "…"
        lines.append(f"| {_md_cell(label)} | {_md_cell(v.replace(chr(10), '; ')) if v else '*(cleared)*'} |")
    when = _aware(when)
    cfg_deadline = parse_deadline(get_config(db).get("deadline", ""))
    if cfg_deadline:
        when = when.astimezone(cfg_deadline.tzinfo)
    off = when.strftime("%z")
    stamp = when.strftime("%d %b %Y, %H:%M") + (f" (UTC{off[:3]}:{off[3:]})" if off else " UTC")
    return "| Detail | New value |\n|---|---|\n" + "\n".join(lines) + f"\n\nSaved on {stamp}."

