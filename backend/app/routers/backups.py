"""Admin > Backups: create, list, download, upload, restore, delete; automatic backup schedule."""
from __future__ import annotations

import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import settings_store
from ..auth import require_admin
from ..config import get_settings
from ..db import get_db
from ..models import AuditEvent, User
from ..services import backup, cleanup, jobs

router = APIRouter(prefix="/api/backups", tags=["backups"])
MAX_UPLOAD_GB = 20


def _err(e: backup.BackupError, code: int = 400) -> HTTPException:
    return HTTPException(code, str(e))


def _schedule(db: Session) -> dict:
    return {"hours": float(settings_store.get("auto_backup_hours", db) or 0),
            "keep": int(settings_store.get("auto_backup_keep", db) or 7),
            "include_files": bool(settings_store.get("auto_backup_files", db))}


@router.get("")
def list_all(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    s = get_settings()
    try:
        backup.sqlite_path()
        supported, reason = True, ""
    except backup.BackupError as e:
        supported, reason = False, str(e)
    d = backup.backup_dir()
    return {"supported": supported, "reason": reason, "backups": backup.list_backups() if supported else [],
            "schedule": _schedule(db), "scheduler_enabled": s.backup_scheduler,
            "free_bytes": shutil.disk_usage(d).free, "folder": str(d.resolve()),
            "data_bytes": sum(f.stat().st_size for x in backup.FILE_DIRS if (s.data_dir / x).is_dir()
                              for f in (s.data_dir / x).rglob("*") if f.is_file())}


class CreateIn(BaseModel):
    include_files: bool = True
    label: str = Field(default="", max_length=60)


@router.post("")
def create(body: CreateIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        backup.sqlite_path()
    except backup.BackupError as e:
        raise _err(e) from e
    job = jobs.submit("backup", {"include_files": body.include_files, "label": body.label, "kind": "manual"},
                      admin.username)
    db.add(AuditEvent(actor_name=admin.username, action="backup.create",
                      details={"include_files": body.include_files, "label": body.label, "job": job.id}))
    db.commit()
    return {"job_id": job.id}


class ScheduleIn(BaseModel):
    hours: float = Field(ge=0, le=24 * 30)
    keep: int = Field(ge=1, le=365)
    include_files: bool = True


@router.put("/schedule")
def put_schedule(body: ScheduleIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    settings_store.set_many(db, {"auto_backup_hours": body.hours, "auto_backup_keep": body.keep,
                                 "auto_backup_files": body.include_files})
    db.add(AuditEvent(actor_name=admin.username, action="backup.schedule", details=body.model_dump()))
    db.commit()
    return _schedule(db)


_tickets: dict[str, tuple[str, float, str]] = {}
_tickets_lock = threading.Lock()


@router.post("/{name}/ticket")
def download_ticket(name: str, admin: User = Depends(require_admin)):
    """One-time link (valid 60 s) so the browser can stream a large backup straight to disk."""
    try:
        backup.resolve(name)
    except backup.BackupError as e:
        raise _err(e, 404) from e
    t = secrets.token_urlsafe(32)
    with _tickets_lock:
        now = time.time()
        for k in [k for k, v in _tickets.items() if v[1] < now]:
            _tickets.pop(k, None)
        _tickets[t] = (name, now + 60, admin.username)
    return {"url": f"/api/backups/fetch/{t}"}


@router.get("/fetch/{ticket}")
def fetch_with_ticket(ticket: str, db: Session = Depends(get_db)):
    with _tickets_lock:
        item = _tickets.pop(ticket, None)
    if not item or item[1] < time.time():
        raise HTTPException(404, "Download link expired; start the download again")
    name, _, who = item
    try:
        p = backup.resolve(name)
    except backup.BackupError as e:
        raise _err(e, 404) from e
    db.add(AuditEvent(actor_name=who, action="backup.download", target=name))
    db.commit()
    return FileResponse(p, filename=p.name, media_type="application/gzip" if name.endswith(".gz") else "application/octet-stream")


@router.get("/{name}/download")
def download(name: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        p = backup.resolve(name)
    except backup.BackupError as e:
        raise _err(e, 404) from e
    db.add(AuditEvent(actor_name=admin.username, action="backup.download", target=name))
    db.commit()
    return FileResponse(p, filename=p.name, media_type="application/gzip" if name.endswith(".gz") else "application/octet-stream")


@router.post("/upload")
async def upload(file: UploadFile = File(...), db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    name = Path(file.filename or "").name
    if not (name.endswith(".tar.gz") or name.endswith(".db")):
        raise HTTPException(400, "Upload a backup made by this app (.tar.gz, or a .db snapshot)")
    d = backup.backup_dir()
    cap = MAX_UPLOAD_GB * 1024 ** 3
    with tempfile.NamedTemporaryFile(dir=d, suffix=".upload", delete=False) as tmp:
        tmp_path = Path(tmp.name)
        total = 0
        try:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > cap:
                    raise HTTPException(413, f"Backup larger than {MAX_UPLOAD_GB} GB")
                if total % (256 * 1024 * 1024) < len(chunk) and shutil.disk_usage(d).free < 500_000_000:
                    raise HTTPException(507, "Disk almost full; upload stopped")
                tmp.write(chunk)
        except HTTPException:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        out = backup.import_upload(tmp_path, name)
    except backup.BackupError as e:
        tmp_path.unlink(missing_ok=True)
        raise _err(e) from e
    db.add(AuditEvent(actor_name=admin.username, action="backup.upload", target=out["name"],
                      details={"size": out["size"]}))
    db.commit()
    return out


class RestoreIn(BaseModel):
    confirm: str = ""


@router.post("/{name}/restore")
def restore(name: str, body: RestoreIn, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    if body.confirm != "RESTORE":
        raise HTTPException(400, "Type RESTORE to confirm")
    cleanup.require_no_running_jobs(db)
    db.close()  # release this request's connection before the database is replaced
    try:
        return backup.restore(name, admin.username)
    except backup.BackupError as e:
        raise _err(e) from e


@router.delete("/{name}")
def delete(name: str, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    try:
        backup.delete(name)
    except backup.BackupError as e:
        raise _err(e, 404) from e
    db.add(AuditEvent(actor_name=admin.username, action="backup.delete", target=name))
    db.commit()
    return {"ok": True}
