"""Permanent removal of imported ideas (development iterations). Guarded by HRS_ALLOW_IDEA_DELETE."""
from __future__ import annotations

import logging
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AuditEvent, Idea, ImportBatch, Job, User

log = logging.getLogger(__name__)


def allowed() -> bool:
    return bool(get_settings().allow_idea_delete)


def require_allowed() -> None:
    if not allowed():
        raise HTTPException(403, "Deleting ideas is disabled on this server. Set HRS_ALLOW_IDEA_DELETE=true in .env "
                                 "and restart (intended for development; keep it off where real submissions live).")


def require_no_running_jobs(db: Session) -> None:
    from .jobs import BUSY
    running = db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(BUSY)))
    if running:
        raise HTTPException(409, f"{running} background job(s) are running or paused. Let them finish, or cancel "
                                 "them (Jobs), and try again.")


def backup_database(label: str) -> str | None:
    """Consistent snapshot of a SQLite database before a destructive change. Returns the backup path."""
    s = get_settings()
    if not s.database_url.startswith("sqlite:///"):
        return None  # use your database's own backups for Postgres etc.
    src = Path(s.database_url.removeprefix("sqlite:///"))
    if not src.exists():
        return None
    out_dir = s.data_dir / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(out_dir).free < src.stat().st_size * 2 + 200_000_000:
        raise HTTPException(507, "Not enough free disk space to take a backup before deleting. Free some space first.")
    dest = out_dir / f"hackathon-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-before-{label}.db"
    with sqlite3.connect(src) as a, sqlite3.connect(dest) as b:
        a.backup(b)  # online backup API: safe while the app is running
    return str(dest)


def _remove_files(idea_ids: list[int]) -> None:
    s = get_settings()
    for base in (s.files_dir, s.data_dir / "repos"):
        root = base.resolve()
        for iid in idea_ids:
            d = (base / str(int(iid))).resolve()
            if root in d.parents and d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
    for iid in idea_ids:  # code fingerprints used for cross-team similarity
        (s.data_dir / "repos" / f"{int(iid)}.prints.json").unlink(missing_ok=True)


def delete_ideas(db: Session, idea_ids: list[int], actor: User, reason: str) -> dict:
    """Delete ideas and everything linked to them (DB cascades + files on disk)."""
    ideas = list(db.scalars(select(Idea).where(Idea.id.in_(idea_ids))))
    if not ideas:
        return {"deleted": 0, "backup": None}
    backup = backup_database(reason.split(":")[0])
    ids = [i.id for i in ideas]
    pids = [i.project_id for i in ideas]
    touched = {i.import_batch_id for i in ideas if i.import_batch_id}
    db.execute(delete(Idea).where(Idea.id.in_(ids)).execution_options(synchronize_session=False))
    # an import record this deletion emptied is removed too (older, superseded imports are left alone)
    for bid in touched:
        if not db.scalar(select(func.count()).select_from(Idea).where(Idea.import_batch_id == bid)):
            b = db.get(ImportBatch, bid)
            if b:
                db.delete(b)
    db.add(AuditEvent(actor_name=actor.username, action="ideas.delete", target=f"{len(ids)} ideas",
                      details={"reason": reason, "project_ids": pids[:500], "backup": backup}))
    db.commit()
    _remove_files(ids)
    log.warning("%s permanently deleted %d ideas (%s); backup=%s", actor.username, len(ids), reason, backup)
    return {"deleted": len(ids), "backup": backup}
