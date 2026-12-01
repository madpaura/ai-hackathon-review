"""Reference fields: imported columns kept exactly as imported (e.g. another system's scores and comments).

Values are write-once: a later import only fills fields that are still empty. An admin may choose to
replace values for one import; every replaced value is written to the audit log. Nothing in the review,
scoring or final-round steps writes to them.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AuditEvent, Idea, ImportBatch, ReferenceField, User

KINDS = ("text", "longtext", "number", "link", "date")
MASK = "•••"
_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?$|^\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}$")


def norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


def slug(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60] or "field"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    return key


def to_number(v) -> float | None:
    """The cell as a number when the whole cell is one: "85", "85%", "7,5", "1,250". Otherwise None."""
    s = str(v or "").strip().rstrip("%").strip()
    if re.fullmatch(r"-?\d+,\d{1,2}", s):
        s = s.replace(",", ".")
    s = s.replace(",", "")
    return float(s) if s and _NUM.fullmatch(s) else None


def guess_kind(values: list[str]) -> str:
    vals = [v.strip() for v in values if str(v).strip()]
    if not vals:
        return "text"
    if all(to_number(v) is not None for v in vals):
        return "number"
    if all(re.match(r"^https?://", v) for v in vals):
        return "link"
    if all(_DATE.match(v) for v in vals):
        return "date"
    return "longtext" if sum(len(v) for v in vals) / len(vals) > 80 else "text"


def all_fields(db: Session) -> list[ReferenceField]:
    return list(db.scalars(select(ReferenceField).order_by(ReferenceField.order, ReferenceField.id)))


def visible_fields(db: Session, user: User) -> list[ReferenceField]:
    return [f for f in all_fields(db) if not f.admin_only or user.role == "admin"]


def match_field(fields: list[ReferenceField], header: str) -> ReferenceField | None:
    n = norm(header)
    for f in fields:
        if norm(f.source_header) == n:
            return f
    for f in fields:
        if norm(f.label) == n or f.key.replace("_", "") == n:
            return f
    return None


def suggest(db: Session, headers: list[str], values: dict[str, list[str]]) -> list[dict]:
    """For each column not mapped to a portal field: keep it as a reference field (existing or new)?"""
    fields = all_fields(db)
    out = []
    for h in headers:
        vals = values.get(h, [])
        filled = [v for v in vals if str(v).strip()]
        f = match_field(fields, h)
        out.append({"header": h, "filled": len(filled), "sample": filled[:3],
                    "keep": bool(f) or bool(filled), "field_key": f.key if f else None,
                    "label": f.label if f else h.strip(), "kind": f.kind if f else guess_kind(filled),
                    "hide_blind": f.hide_blind if f else False, "admin_only": f.admin_only if f else False,
                    "show_ai": f.show_ai if f else False})
    return out


def ensure_fields(db: Session, cols: list[dict], actor: str) -> dict[str, ReferenceField]:
    """header -> field for the columns kept in an import; creates the new fields."""
    fields = all_fields(db)
    by_key = {f.key: f for f in fields}
    taken = set(by_key)
    order = max((f.order for f in fields), default=0)
    out: dict[str, ReferenceField] = {}
    for c in cols:
        if not c.get("keep"):
            continue
        h = c["header"]
        f = by_key.get(c.get("field_key") or "") or match_field(fields, h)
        if not f:
            kind = c.get("kind") if c.get("kind") in KINDS else "text"
            label = (c.get("label") or h).strip()[:200] or h
            order += 1
            f = ReferenceField(key=slug(label, taken), label=label, source_header=h, kind=kind,
                               hide_blind=bool(c.get("hide_blind")), admin_only=bool(c.get("admin_only")),
                               show_ai=bool(c.get("show_ai")), order=order, created_by=actor)
            db.add(f)
            db.flush()
            taken.add(f.key)
            fields.append(f)
            db.add(AuditEvent(actor_name=actor, action="reference.field_create", target=f.label,
                              details={"key": f.key, "source_header": h, "kind": f.kind}))
        out[h] = f
    return out


def new_stats() -> dict:
    return {"filled": 0, "unchanged": 0, "kept": 0, "replaced": 0, "conflicts": [], "changes": []}


def apply_row(idea: Idea, raw: dict, cols: dict[str, ReferenceField], batch: ImportBatch,
              replace: bool, stats: dict) -> None:
    """Write-once: fill empty fields; differing values are kept unless `replace` (logged by the caller)."""
    data, src = dict(idea.ref_data or {}), dict(idea.ref_src or {})
    at = datetime.now(timezone.utc).isoformat()
    for h, f in cols.items():
        v = str(raw.get(h, "") or "").strip()
        if not v:
            continue  # an empty cell never clears a kept value
        cur = str(data.get(f.key, "") or "")
        if cur == v:
            stats["unchanged"] += 1
            continue
        if cur and not replace:
            stats["kept"] += 1
            if len(stats["conflicts"]) < 100:
                stats["conflicts"].append({"project_id": idea.project_id, "field": f.label, "kept": cur[:200],
                                           "in_file": v[:200]})
            continue
        if cur:
            stats["replaced"] += 1
            stats["changes"].append({"project_id": idea.project_id, "field": f.key, "old": cur[:500], "new": v[:500]})
        else:
            stats["filled"] += 1
        data[f.key] = v
        src[f.key] = {"file": batch.filename, "batch": batch.id, "at": at, "by": batch.created_by}
    idea.ref_data, idea.ref_src = data, src


def log_replacements(db: Session, actor: str, filename: str, stats: dict) -> None:
    ch = stats.get("changes") or []
    for i in range(0, len(ch), 200):
        db.add(AuditEvent(actor_name=actor, action="reference.replace", target=filename,
                          details={"changes": ch[i:i + 200]}))


def value_for(f: ReferenceField, v):
    if v in (None, ""):
        return None
    if f.kind == "number":
        n = to_number(v)
        return n if n is not None else v
    return v


def row_values(idea: Idea, fields: list[ReferenceField], blind: bool) -> dict:
    data = idea.ref_data or {}
    return {f"ref_{f.key}": (MASK if blind and f.hide_blind and data.get(f.key) else value_for(f, data.get(f.key)))
            for f in fields}


def detail(idea: Idea, fields: list[ReferenceField], blind: bool) -> list[dict]:
    data, src = idea.ref_data or {}, idea.ref_src or {}
    out = []
    for f in fields:
        v = data.get(f.key)
        if v in (None, ""):
            continue
        hidden = blind and f.hide_blind
        out.append({"key": f.key, "label": f.label, "kind": f.kind, "value": MASK if hidden else v,
                    "hidden": hidden, "source": {} if hidden else src.get(f.key, {})})
    return out


def ai_text(db: Session, idea: Idea) -> str:
    """Reference values the admin chose to show the AI (none by default)."""
    data = idea.ref_data or {}
    lines = [f"- {f.label}: {data[f.key]}" for f in all_fields(db) if f.show_ai and str(data.get(f.key) or "").strip()]
    return "### Reference data (imported, from another evaluation)\n" + "\n".join(lines) if lines else ""


def field_out(f: ReferenceField, filled: int = 0) -> dict:
    return {"id": f.id, "key": f.key, "label": f.label, "source_header": f.source_header, "kind": f.kind,
            "hide_blind": f.hide_blind, "admin_only": f.admin_only, "show_ai": f.show_ai,
            "show_in_list": f.show_in_list, "order": f.order, "filled": filled,
            "created_by": f.created_by, "created_at": f.created_at.isoformat() if f.created_at else None}


def earlier_columns(db: Session) -> dict[str, int]:
    """Columns kept from earlier imports (before reference fields) that are not fields yet: header -> ideas."""
    fields = all_fields(db)
    counts: dict[str, int] = {}
    for raw in db.scalars(select(Idea.raw_json)):
        for h, v in ((raw or {}).get("extra_columns") or {}).items():
            if str(v or "").strip() and not match_field(fields, h):
                counts[h] = counts.get(h, 0) + 1
    return counts


def backfill(db: Session, f: ReferenceField, actor: str) -> int:
    """Fill a new field from the columns earlier imports kept with each idea (only where still empty)."""
    n = 0
    at = datetime.now(timezone.utc).isoformat()
    for idea in db.scalars(select(Idea)):
        extra = (idea.raw_json or {}).get("extra_columns") or {}
        v = next((str(val).strip() for h, val in extra.items() if norm(h) == norm(f.source_header)), "")
        if v and not str((idea.ref_data or {}).get(f.key) or "").strip():
            idea.ref_data = {**(idea.ref_data or {}), f.key: v}
            idea.ref_src = {**(idea.ref_src or {}), f.key: {"file": "earlier import", "batch": idea.import_batch_id,
                                                           "at": at, "by": actor}}
            n += 1
    return n
