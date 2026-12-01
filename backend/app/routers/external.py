"""External reviews: import another review system's scores for the same projects and compare them."""
from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import get_current_user, require_admin, require_reviewer
from ..config import get_settings
from ..db import get_db
from ..models import AuditEvent, ExternalScore, ExternalSource, Idea, ScoringRun, User
from ..services import external, runs
from ..services.ingest import read_table
from ..services.serialize import blind_for

router = APIRouter(prefix="/api/external", tags=["external"])
KINDS = ("ai", "human", "other")


def _dir() -> Path:
    d = get_settings().data_dir / "imports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(token: str) -> Path:
    if "/" in token or "\\" in token or ".." in token or not token.startswith("ext-"):
        raise HTTPException(400, "Bad token")
    p = _dir() / token
    if not p.exists():
        raise HTTPException(404, "Upload expired; choose the file again")
    return p


def _source(db: Session, sid: int) -> ExternalSource:
    s = db.get(ExternalSource, sid)
    if not s:
        raise HTTPException(404, "External source not found")
    return s


@router.get("")
def list_sources(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [external.source_out(db, s) for s in db.scalars(select(ExternalSource).order_by(ExternalSource.id.desc()))]


@router.post("/preview")
async def preview(file: UploadFile = File(...), db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".xlsx", ".xlsm", ".xls", ".csv", ".txt"):
        raise HTTPException(400, "Upload an .xlsx or .csv file")
    token = f"ext-{uuid.uuid4().hex}{suffix}"
    path = _dir() / token
    path.write_bytes(await file.read())
    try:
        df = read_table(path)
    except Exception as e:  # noqa: BLE001 — show parse errors in the UI
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read file: {e}") from e
    if df.empty:
        path.unlink(missing_ok=True)
        raise HTTPException(400, "The file has no data rows")
    headers = list(df.columns)
    prev_map, prev_opts, prev_name = external.previous_mapping(db, headers)
    mapping = external.suggest_mapping(db, headers)
    if prev_map:
        mapping = {f: (prev_map.get(f) if prev_map.get(f) in headers else None) for f in mapping}
    return {"token": token, "filename": file.filename, "rows": len(df), "headers": headers,
            "fields": external.fields(db), "mapping": mapping, "options": prev_opts or {},
            "reused_from": prev_name, "sample": df.head(5).to_dict(orient="records")}


class CheckIn(BaseModel):
    token: str
    mapping: dict[str, str | None]
    options: dict | None = None


@router.post("/check")
def check(body: CheckIn, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    try:
        return external.check(db, _path(body.token), body.mapping, body.options)
    except external.ExternalError as e:
        raise HTTPException(400, str(e)) from e


class CommitIn(CheckIn):
    name: str = Field(default="", max_length=120)
    kind: str = "ai"
    notes: str = Field(default="", max_length=4000)
    filename: str = ""


@router.post("/commit")
def commit(body: CommitIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    if body.kind not in KINDS:
        raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
    path = _path(body.token)
    try:
        src = external.commit(db, path, name=body.name, kind=body.kind, notes=body.notes,
                              filename=body.filename or body.token, mapping=body.mapping, options=body.options,
                              actor=user.username)
    except external.ExternalError as e:
        raise HTTPException(400, str(e)) from e
    out = external.source_out(db, src)
    db.add(AuditEvent(actor_name=user.username, action="external.import", target=src.name,
                      details={"source_id": src.id, "rows": out["rows"], "matched": out["matched"],
                               "file": src.filename}))
    db.commit()
    path.unlink(missing_ok=True)
    return out


@router.get("/{sid}")
def get_source(sid: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    s = _source(db, sid)
    blind = blind_for(user, db)
    rows = list(db.scalars(select(ExternalScore).where(ExternalScore.source_id == sid).order_by(ExternalScore.row_no)))
    ideas = {i.id: i for i in db.scalars(select(Idea).where(Idea.id.in_({r.idea_id for r in rows if r.idea_id})))}
    return {**external.source_out(db, s), "headers": s.headers,
            "rows_detail": [external.row_out(r, ideas.get(r.idea_id), blind) for r in rows]}


class PatchIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    kind: str | None = None


@router.patch("/{sid}")
def patch_source(sid: int, body: PatchIn, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    s = _source(db, sid)
    if body.name is not None and body.name.strip():
        s.name = body.name.strip()
    if body.notes is not None:
        s.notes = body.notes
    if body.kind is not None:
        if body.kind not in KINDS:
            raise HTTPException(400, "bad kind")
        s.kind = body.kind
    db.commit()
    return external.source_out(db, s)


class MatchIn(BaseModel):
    idea_id: int | None = None


@router.post("/{sid}/rows/{row_id}/match")
def set_match(sid: int, row_id: int, body: MatchIn, db: Session = Depends(get_db),
              user: User = Depends(require_reviewer)):
    r = db.get(ExternalScore, row_id)
    if not r or r.source_id != sid:
        raise HTTPException(404, "Row not found")
    if body.idea_id is not None and not db.get(Idea, body.idea_id):
        raise HTTPException(404, "Idea not found")
    before = r.idea_id
    r.idea_id, r.match_method = body.idea_id, ("manual" if body.idea_id else "")
    db.add(AuditEvent(actor_name=user.username, action="external.match", target=f"source {sid} row {r.row_no}",
                      details={"from": before, "to": body.idea_id}))
    db.commit()
    idea = db.get(Idea, r.idea_id) if r.idea_id else None
    return external.row_out(r, idea, blind_for(user, db))


@router.post("/{sid}/rematch")
def rematch(sid: int, db: Session = Depends(get_db), user: User = Depends(require_reviewer)):
    """Match unmatched rows again (e.g. after importing more ideas). Manual matches are kept."""
    _source(db, sid)
    m = external.Matcher(db)
    fixed = 0
    src = db.get(ExternalSource, sid)
    inv = {h: f for f, h in (src.mapping or {}).items() if h}
    for r in db.scalars(select(ExternalScore).where(ExternalScore.source_id == sid, ExternalScore.idea_id.is_(None))):
        row = {inv[h]: str(v).strip() for h, v in (r.raw or {}).items() if h in inv}
        iid, how = m.match(row)
        if iid:
            r.idea_id, r.match_method = iid, how
            fixed += 1
    db.commit()
    return {**external.source_out(db, src), "newly_matched": fixed}


@router.get("/{sid}/compare")
def compare(sid: int, against: int = 0, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """This source against live scores (0), a trial run (>0) or another source (<0)."""
    _source(db, sid)
    if against == -sid:
        raise HTTPException(400, "Pick something other than the source itself")
    if against > 0 and not db.get(ScoringRun, against):
        raise HTTPException(404, "Run not found")
    if against < 0:
        _source(db, -against)
    base = runs.compare(db, [against, -sid])
    extras = external.compare_extras(db, runs.run_scores(db, against), runs.run_scores(db, -sid))
    return {**base, **extras, "source_id": sid, "against": against}


@router.delete("/{sid}")
def delete_source(sid: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    s = _source(db, sid)
    name = s.name
    db.delete(s)
    db.add(AuditEvent(actor_name=admin.username, action="external.delete", target=name, details={"source_id": sid}))
    db.commit()
    return {"ok": True}
