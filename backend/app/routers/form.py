"""Entry-form fields: the questions the competition asks (admin-defined)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_admin
from ..db import get_db
from ..models import AuditEvent, FormField, Idea, User
from ..services import fields

router = APIRouter(prefix="/api/form", tags=["form"])


def _filled(db: Session) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in fields.all_defs(db):
        if f.builtin:
            col = getattr(Idea, f.idea_column)
            out[f.key] = db.scalar(select(func.count(Idea.id)).where(col.is_not(None), func.trim(col) != "")) or 0
    for answers in db.scalars(select(Idea.answers)):
        for k, v in (answers or {}).items():
            if str(v or "").strip():
                out[k] = out.get(k, 0) + 1
    return out


@router.get("/fields")
def list_fields(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    filled = _filled(db)
    return {"fields": [fields.out(f, filled.get(f.key, 0)) for f in fields.all_defs(db)],
            "kinds": list(fields.KINDS), "kind_limits": fields.KIND_LIMIT,
            "roles": [{"key": r, "label": fields.ROLE_LABELS[r]} for r in fields.ROLES]}


class FieldIn(BaseModel):
    label: str = Field(min_length=1, max_length=200)
    key: str = ""
    help: str = Field("", max_length=2000)
    kind: str = "longtext"
    options: list[str] = []
    required: bool = False
    max_len: int = Field(0, ge=0, le=50000)
    role: str = ""
    show_ai: bool = True
    hide_blind: bool = False
    show_in_list: bool = False
    aliases: list[str] = []
    scope: str = "entry"  # entry | update (asked only on the teams' idea-update page)


class FieldPatch(BaseModel):
    label: str | None = Field(None, min_length=1, max_length=200)
    help: str | None = Field(None, max_length=2000)
    kind: str | None = None
    options: list[str] | None = None
    required: bool | None = None
    max_len: int | None = Field(None, ge=0, le=50000)
    role: str | None = None
    show_ai: bool | None = None
    hide_blind: bool | None = None
    show_in_list: bool | None = None
    aliases: list[str] | None = None
    active: bool | None = None


def _clean_options(kind: str, options: list[str] | None) -> list[str]:
    opts = list(dict.fromkeys(o.strip()[:200] for o in options or [] if o.strip()))[:100]
    if kind not in fields.OPTION_KINDS:
        return []
    if not opts:
        raise HTTPException(400, "A choice question needs at least one option")
    if kind == "multichoice" and any(";" in o for o in opts):
        raise HTTPException(400, "Options of a multiple-choice question can't contain ';'")
    return opts


def _update_only(f: FormField) -> None:
    """Questions for the idea-update page are never read by the AI, imported or given a role."""
    if f.scope == "update":
        f.show_ai, f.role, f.aliases = False, "", []


def _check_role(db: Session, role: str, keep: FormField | None) -> None:
    """A role belongs to one field: giving it to this field takes it from any other."""
    if role and role not in fields.ROLES:
        raise HTTPException(400, f"Unknown role '{role}'")
    if role:
        for other in db.scalars(select(FormField).where(FormField.role == role)):
            if other is not keep:
                other.role = ""


def _audit(db: Session, user: User, action: str, f: FormField, details: dict | None = None) -> None:
    db.add(AuditEvent(actor_name=user.username, action=action, target=f.label, details={"key": f.key, **(details or {})}))


def _ensure_seeded(db: Session) -> None:
    fields.seed(db)
    fields.invalidate(db)


@router.post("/fields")
def create_field(body: FieldIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    _ensure_seeded(db)
    if body.kind not in fields.KINDS:
        raise HTTPException(400, f"Kind must be one of {', '.join(fields.KINDS)}")
    if body.scope not in fields.SCOPES:
        raise HTTPException(400, f"Scope must be one of {', '.join(fields.SCOPES)}")
    try:
        key = fields.check_key(db, body.key) if body.key.strip() else fields.slug(body.label, db)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    _check_role(db, "" if body.scope == "update" else body.role, None)
    order = (db.scalar(select(func.max(FormField.order))) or 0) + 1
    f = FormField(key=key, label=body.label.strip(), help=body.help.strip(), kind=body.kind,
                  options=_clean_options(body.kind, body.options), required=body.required, max_len=body.max_len,
                  role=body.role, show_ai=body.show_ai, hide_blind=body.hide_blind, show_in_list=body.show_in_list,
                  aliases=[fields.norm(a) for a in body.aliases if fields.norm(a)], order=order, scope=body.scope)
    _update_only(f)
    db.add(f)
    db.flush()
    _audit(db, user, "form.field_create", f, {"kind": f.kind, "scope": f.scope})
    db.commit()
    fields.invalidate(db)
    return fields.out(fields._from_row(f), 0)


@router.patch("/fields/{field_id}")
def update_field(field_id: int, body: FieldPatch, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    f = db.get(FormField, field_id)
    if not f:
        raise HTTPException(404, "Field not found")
    changes = body.model_dump(exclude_unset=True)
    if "kind" in changes:
        if changes["kind"] not in fields.KINDS:
            raise HTTPException(400, f"Kind must be one of {', '.join(fields.KINDS)}")
        if f.idea_column and changes["kind"] not in ("text", "longtext"):
            raise HTTPException(400, "A built-in field can only be short or long text")
    kind = changes.get("kind", f.kind)
    if "options" in changes or "kind" in changes:
        changes["options"] = _clean_options(kind, changes.get("options", f.options))
    if "role" in changes and f.scope != "update":
        _check_role(db, changes["role"] or "", f)
    if "aliases" in changes:
        changes["aliases"] = [fields.norm(a) for a in changes["aliases"] or [] if fields.norm(a)]
    if "label" in changes:
        changes["label"] = changes["label"].strip()
    before = {k: getattr(f, k) for k in changes}
    for k, v in changes.items():
        setattr(f, k, v if v is not None else getattr(f, k))
    _update_only(f)
    _audit(db, user, "form.field_update", f, {"changes": {k: [before[k], getattr(f, k)] for k in changes
                                                          if before[k] != getattr(f, k)}})
    db.commit()
    fields.invalidate(db)
    return fields.out(fields._from_row(f))


class OrderIn(BaseModel):
    ids: list[int]


@router.put("/fields/order")
def reorder(body: OrderIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Reorder some fields (e.g. the entry form, or the update questions) among the places they already hold."""
    rows = {f.id: f for f in db.scalars(select(FormField))}
    if not body.ids or len(set(body.ids)) != len(body.ids) or any(i not in rows for i in body.ids):
        raise HTTPException(400, "Send each field id once")
    slots = sorted(rows[i].order or 0 for i in body.ids)
    if len(set(slots)) != len(slots):  # older data with equal orders: renumber everything first
        for n, f in enumerate(sorted(rows.values(), key=lambda f: (f.order or 0, f.id)), 1):
            f.order = n
        slots = sorted(rows[i].order for i in body.ids)
    for slot, fid in zip(slots, body.ids):
        rows[fid].order = slot
    db.add(AuditEvent(actor_name=user.username, action="form.field_order", target="entry form",
                      details={"keys": [rows[i].key for i in body.ids]}))
    db.commit()
    fields.invalidate(db)
    return {"ok": True}


@router.delete("/fields/{field_id}")
def delete_field(field_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    f = db.get(FormField, field_id)
    if not f:
        raise HTTPException(404, "Field not found")
    if f.idea_column:
        raise HTTPException(409, "Built-in fields can't be deleted. Switch them off instead.")
    if _filled(db).get(f.key):
        raise HTTPException(409, "Some ideas have answers for this field. Switch it off instead; the answers are kept.")
    _audit(db, user, "form.field_delete", f)
    db.delete(f)
    db.commit()
    fields.invalidate(db)
    return {"ok": True}
