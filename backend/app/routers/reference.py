"""Reference fields: definitions and settings. Values come only from imports and are never edited here."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_admin, require_reviewer
from ..db import get_db
from ..models import AuditEvent, Idea, ReferenceField, User
from ..services import reference

router = APIRouter(prefix="/api/reference-fields", tags=["reference"])


def _filled(db: Session) -> dict[str, int]:
    out: dict[str, int] = {}
    for data in db.scalars(select(Idea.ref_data)):
        for k, v in (data or {}).items():
            if str(v or "").strip():
                out[k] = out.get(k, 0) + 1
    return out


@router.get("")
def list_fields(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    filled = _filled(db)
    out = {"fields": [reference.field_out(f, filled.get(f.key, 0)) for f in reference.visible_fields(db, user)],
           "kinds": list(reference.KINDS)}
    if user.role in ("admin", "reviewer"):
        out["earlier_columns"] = [{"header": h, "ideas": n} for h, n in sorted(reference.earlier_columns(db).items())]
    return out


class FieldIn(BaseModel):
    source_header: str = Field(min_length=1, max_length=400)
    label: str = ""
    kind: str = "text"
    hide_blind: bool = False
    admin_only: bool = False
    show_ai: bool = False


@router.post("")
def create_from_earlier(body: FieldIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Keep a column from earlier imports as a reference field, filled from what those imports saved."""
    if reference.match_field(reference.all_fields(db), body.source_header):
        raise HTTPException(409, "That column is already a reference field")
    f = reference.ensure_fields(db, [{**body.model_dump(), "header": body.source_header, "keep": True}],
                                user.username)[body.source_header]
    n = reference.backfill(db, f, user.username)
    db.commit()
    return {**reference.field_out(f, n), "backfilled": n}


class FieldPatch(BaseModel):
    label: str | None = None
    kind: str | None = None
    hide_blind: bool | None = None
    admin_only: bool | None = None
    show_ai: bool | None = None
    show_in_list: bool | None = None
    order: int | None = None


@router.patch("/{fid}")
def update_field(fid: int, body: FieldPatch, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Change how a field is shown. The values themselves cannot be edited."""
    f = db.get(ReferenceField, fid)
    if not f or (f.admin_only and user.role != "admin"):
        raise HTTPException(404, "Field not found")
    ch = body.model_dump(exclude_none=True)
    if "kind" in ch and ch["kind"] not in reference.KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(reference.KINDS)}")
    if "admin_only" in ch and user.role != "admin":
        raise HTTPException(403, "Only admins can change who sees a field")
    if "label" in ch:
        ch["label"] = ch["label"].strip()[:200]
        if not ch["label"]:
            raise HTTPException(400, "Label cannot be empty")
    before = {k: getattr(f, k) for k in ch}
    for k, v in ch.items():
        setattr(f, k, v)
    db.add(AuditEvent(actor_name=user.username, action="reference.field_update", target=f.label,
                      details={"before": before, "after": ch}))
    db.commit()
    return reference.field_out(f, _filled(db).get(f.key, 0))


class DeleteIn(BaseModel):
    confirm: str


@router.post("/{fid}/delete")
def delete_field(fid: int, body: DeleteIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Remove a field and its values from every idea (the original rows stay in each idea's import record)."""
    f = db.get(ReferenceField, fid)
    if not f:
        raise HTTPException(404, "Field not found")
    if body.confirm != f"DELETE {f.label}":
        raise HTTPException(400, f"Type DELETE {f.label} to confirm")
    n = 0
    for idea in db.scalars(select(Idea)):
        if f.key in (idea.ref_data or {}) or f.key in (idea.ref_src or {}):
            idea.ref_data = {k: v for k, v in (idea.ref_data or {}).items() if k != f.key}
            idea.ref_src = {k: v for k, v in (idea.ref_src or {}).items() if k != f.key}
            n += 1
    db.add(AuditEvent(actor_name=user.username, action="reference.field_delete", target=f.label,
                      details={"key": f.key, "ideas": n}))
    db.delete(f)
    db.commit()
    return {"deleted": f.key, "ideas": n}
