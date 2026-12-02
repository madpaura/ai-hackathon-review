"""Backup and restore (Admin > Backups).

A backup is one .tar.gz in <data_dir>/backups:

    manifest.json   what/when/who, row counts, data dir, secret-key fingerprint
    hackathon.db    consistent SQLite snapshot (online backup API; safe while the app runs)
    files/ repos/   attachments, images, final-round uploads, cloned repos (full backups only)

Restore takes a safety backup first, validates the archive (safe member paths, database integrity,
required tables), copies the database in with SQLite's backup API, swaps the file folders, rewrites
stored file paths if the data folder moved, then runs the normal schema upgrade.
Older single-file snapshots (<name>.db, taken automatically before deletions) are listed and restorable
too (database only).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import settings_store
from ..config import get_settings
from . import jobs

log = logging.getLogger(__name__)
FORMAT = 1
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.(tar\.gz|db)$")
FILE_DIRS = ("files", "repos")
REQUIRED_TABLES = {"ideas", "users", "attachments"}


class BackupError(Exception):
    pass


# ---------------- paths & helpers ----------------
def backup_dir() -> Path:
    d = get_settings().data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sqlite_path() -> Path:
    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        raise BackupError("Built-in backups support the SQLite database only; use your database server's backups.")
    return Path(url.removeprefix("sqlite:///"))


def key_fingerprint() -> str:
    return hashlib.sha256(("fp:" + get_settings().secret_key).encode()).hexdigest()[:12]


def resolve(name: str) -> Path:
    if not NAME_RE.match(name or "") or ".." in name:
        raise BackupError("Invalid backup name")
    p = backup_dir() / name
    if not p.is_file():
        raise BackupError(f"Backup '{name}' not found")
    return p


def _dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else 0


def _counts(db_file: Path) -> dict:
    out = {}
    with sqlite3.connect(f"file:{db_file}?mode=ro", uri=True) as c:
        tables = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
        for t in ("ideas", "reviews", "users", "attachments", "notifications", "scoring_runs"):
            if t in tables:
                out[t] = c.execute(f"select count(*) from {t}").fetchone()[0]  # noqa: S608 — fixed table names
    return out


def _snapshot_db(dest: Path) -> None:
    src = sqlite_path()
    with sqlite3.connect(src) as a, sqlite3.connect(dest) as b:
        a.backup(b)


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


# ---------------- create ----------------
def create(*, include_files: bool, kind: str = "manual", label: str = "", actor: str = "system", note: str = "") -> dict:
    """Write a backup archive. kind: manual | auto | before-restore | uploaded. Returns its listing entry."""
    s = get_settings()
    db_file = sqlite_path()
    out = backup_dir()
    need = db_file.stat().st_size * 2 + (sum(_dir_size(s.data_dir / d) for d in FILE_DIRS) if include_files else 0)
    free = shutil.disk_usage(out).free
    if free < need + 100_000_000:
        raise BackupError(f"Not enough free disk space for this backup: need about {need // 1_000_000 + 100} MB, "
                          f"{free // 1_000_000} MB free. Delete old backups or choose database only.")
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:40]
    name = f"hackathon-{_stamp()}-{kind}{'-' + slug if slug else ''}{'' if include_files else '-db'}.tar.gz"
    final = out / name
    part = out / (name + ".partial")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        snap = Path(tmp) / "hackathon.db"
        jobs.job_log("Copying the database (consistent snapshot)…")
        _snapshot_db(snap)
        counts = _counts(snap)
        manifest = {
            "format": FORMAT, "app": "hackathon-review", "created_at": datetime.now(timezone.utc).isoformat(),
            "created_by": actor, "kind": kind, "label": label, "note": note, "include_files": include_files,
            "counts": counts, "db_bytes": snap.stat().st_size, "data_dir": str(s.data_dir),
            "data_dir_abs": str(s.data_dir.resolve()), "key_fingerprint": key_fingerprint(),
        }
        mf = Path(tmp) / "manifest.json"
        mf.write_text(json.dumps(manifest, indent=2))
        with tarfile.open(part, "w:gz", compresslevel=6) as tar:
            tar.add(mf, arcname="manifest.json")
            tar.add(snap, arcname="hackathon.db")
            if include_files:
                for d in FILE_DIRS:
                    p = s.data_dir / d
                    if p.is_dir():
                        n = sum(1 for f in p.rglob("*") if f.is_file())
                        jobs.job_log(f"Adding {d}/ ({n} files, {_dir_size(p) // 1_000_000} MB)…")
                        tar.add(p, arcname=d, filter=_no_links)
    part.rename(final)
    jobs.job_log(f"Wrote {name} ({final.stat().st_size / 1_000_000:.1f} MB): {counts}")
    return describe(final)


def _no_links(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    return None if ti.issym() or ti.islnk() else ti


# ---------------- list / describe ----------------
def read_manifest(p: Path) -> dict:
    if p.name.endswith(".db"):
        m = re.search(r"(\d{8}-\d{6})-before-(.+)\.db$", p.name)
        created = (datetime.strptime(m.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).isoformat()
                   if m else datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat())
        try:
            counts = _counts(p)
        except sqlite3.Error:
            counts = {}
        return {"format": 0, "kind": f"before-{m.group(2)}" if m else "snapshot", "created_at": created,
                "include_files": False, "counts": counts, "created_by": "system", "label": ""}
    with tarfile.open(p, "r:gz") as tar:
        try:
            f = tar.extractfile("manifest.json")
        except KeyError as e:
            raise BackupError("Not a backup made by this app (no manifest.json)") from e
        return json.loads(f.read().decode())


def describe(p: Path) -> dict:
    try:
        m = read_manifest(p)
        ok, err = True, ""
    except (BackupError, tarfile.TarError, OSError, ValueError) as e:
        m, ok, err = {}, False, str(e)
    return {"name": p.name, "size": p.stat().st_size, "created_at": m.get("created_at") or
            datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(),
            "kind": m.get("kind", "unknown"), "label": m.get("label", ""), "note": m.get("note", ""),
            "created_by": m.get("created_by", ""),
            "include_files": bool(m.get("include_files")), "counts": m.get("counts", {}),
            "same_key": m.get("key_fingerprint") in (None, key_fingerprint()) if m else None,
            "valid": ok, "error": err}


def list_backups() -> list[dict]:
    items = [describe(p) for p in backup_dir().iterdir()
             if p.is_file() and NAME_RE.match(p.name) and not p.name.endswith(".partial")]
    return sorted(items, key=lambda x: x["created_at"], reverse=True)


def delete(name: str) -> None:
    resolve(name).unlink()


# ---------------- restore ----------------
def _safe_members(tar: tarfile.TarFile) -> list[tarfile.TarInfo]:
    out = []
    for m in tar.getmembers():
        parts = Path(m.name).parts
        if m.name.startswith(("/", "\\")) or ".." in parts or m.issym() or m.islnk() or m.isdev():
            raise BackupError(f"Unsafe entry in backup: {m.name}")
        top = parts[0] if parts else ""
        if top not in ("manifest.json", "hackathon.db", *FILE_DIRS):
            raise BackupError(f"Unexpected entry in backup: {m.name}")
        out.append(m)
    return out


def _check_db(path: Path) -> dict:
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as c:
            res = c.execute("pragma integrity_check").fetchone()[0]
            tables = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
    except sqlite3.Error as e:
        raise BackupError(f"The backup's database cannot be opened: {e}") from e
    if res != "ok":
        raise BackupError(f"The backup's database is damaged: {res}")
    if missing := REQUIRED_TABLES - tables:
        raise BackupError(f"Not a database of this app (missing tables: {', '.join(sorted(missing))})")
    return _counts(path)


def restore(name: str, actor: str) -> dict:
    """Replace the current data with a backup. Caller makes sure no jobs are running."""
    from sqlalchemy import update

    from ..db import SessionLocal, engine
    from ..models import AuditEvent, Job, now
    s = get_settings()
    src = resolve(name)
    manifest = read_manifest(src)
    with tempfile.TemporaryDirectory(dir=backup_dir()) as tmp:
        work = Path(tmp)
        if src.name.endswith(".db"):
            shutil.copy2(src, work / "hackathon.db")
        else:
            with tarfile.open(src, "r:gz") as tar:
                members = _safe_members(tar)
                if not any(m.name == "hackathon.db" for m in members):
                    raise BackupError("Backup has no database")
                tar.extractall(work, members=members, filter="data")
        counts = _check_db(work / "hackathon.db")
        has_files = any((work / d).is_dir() for d in FILE_DIRS)

        safety = create(include_files=has_files, kind="before-restore", actor=actor, note=f"Saved before restoring {name}")

        # 1) database: copy pages into the live file with SQLite's backup API, then drop pooled connections
        engine.dispose()
        with sqlite3.connect(work / "hackathon.db") as a, sqlite3.connect(sqlite_path(), timeout=30) as b:
            a.backup(b)
        engine.dispose()

        # 2) files: swap folders (the old ones are inside the safety backup)
        if has_files:
            for d in FILE_DIRS:
                live, new = s.data_dir / d, work / d
                old = s.data_dir / f".{d}.replaced-{_stamp()}"
                if live.exists():
                    live.rename(old)
                if new.is_dir():
                    shutil.move(str(new), str(live))
                else:
                    live.mkdir(parents=True, exist_ok=True)
                shutil.rmtree(old, ignore_errors=True)

    # 3) stored file paths point into the data folder the backup was made in
    moved = _rewrite_paths(manifest)

    # 4) schema upgrade + reseed defaults, mark jobs that were running at backup time as failed
    from ..main import init_db
    init_db()
    from .. import concurrency
    concurrency.invalidate()
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.status.in_(["running", "queued", "cancelling", "pausing", "paused"]))
                   .values(status="failed", error="Restored from a backup taken while this job was running",
                           finished_at=now()))
        db.add(AuditEvent(actor_name=actor, action="backup.restore", target=name,
                          details={"safety_backup": safety["name"], "counts": counts, "files": has_files,
                                   "paths_rewritten": moved}))
        db.commit()
    return {"restored": name, "counts": counts, "files": has_files, "safety_backup": safety["name"],
            "same_key": manifest.get("key_fingerprint") in (None, key_fingerprint()),
            "paths_rewritten": moved, "backup_created_at": manifest.get("created_at")}


def _rewrite_paths(manifest: dict) -> int:
    """If the backup came from a different data folder, point stored file paths at this one."""
    s = get_settings()
    pairs = []
    for old, new in ((manifest.get("data_dir"), str(s.data_dir)), (manifest.get("data_dir_abs"), str(s.data_dir.resolve()))):
        if old and old != new:
            pairs.append((old.rstrip("/") + "/", new.rstrip("/") + "/"))
    if not pairs:
        return 0
    n = 0
    with sqlite3.connect(sqlite_path(), timeout=30) as c:
        for table, col in (("attachments", "stored_path"), ("image_assets", "path")):
            for old, new in pairs:
                cur = c.execute(f"update {table} set {col} = ? || substr({col}, ?) where {col} like ? escape '\\'",  # noqa: S608
                                (new, len(old) + 1, old.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"))
                n += cur.rowcount
        c.commit()
    return n


def import_upload(tmp_path: Path, original_name: str) -> dict:
    """Validate an uploaded archive and add it to the backup list."""
    if original_name.endswith(".db"):
        _check_db(tmp_path)
    else:
        try:
            with tarfile.open(tmp_path, "r:gz") as tar:
                members = _safe_members(tar)
                if not any(m.name == "hackathon.db" for m in members):
                    raise BackupError("Backup has no database")
                if not any(m.name == "manifest.json" for m in members):
                    raise BackupError("Not a backup made by this app (no manifest.json)")
        except tarfile.TarError as e:
            raise BackupError(f"Not a valid .tar.gz backup: {e}") from e
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(original_name).name).strip("-.") or "backup.tar.gz"
    if not NAME_RE.match(base):
        base = f"uploaded-{_stamp()}.tar.gz"
    dest = backup_dir() / base
    if dest.exists():
        dest = backup_dir() / f"uploaded-{_stamp()}-{base}"
    shutil.move(str(tmp_path), dest)
    return describe(dest)


# ---------------- jobs & schedule ----------------
@jobs.register("backup")
def job_backup(ctx: jobs.JobContext) -> dict:
    ctx.set_total(1, "Creating backup")
    try:
        b = create(include_files=bool(ctx.params.get("include_files", True)), kind=ctx.params.get("kind", "manual"),
                   label=ctx.params.get("label", ""), actor=ctx.actor)
    except BackupError as e:
        raise RuntimeError(str(e)) from e
    pruned = prune() if b["kind"] == "auto" else []
    for p in pruned:
        ctx.log(f"Removed old automatic backup {p}")
    ctx.advance("Done")
    return {"backup": b["name"], "size_mb": round(b["size"] / 1_000_000, 1), "pruned": pruned}


def prune() -> list[str]:
    keep = max(1, int(settings_store.get("auto_backup_keep") or 7))
    autos = [b for b in list_backups() if b["kind"] == "auto"]
    gone = []
    for b in autos[keep:]:
        (backup_dir() / b["name"]).unlink(missing_ok=True)
        gone.append(b["name"])
    return gone


def _due() -> bool:
    hours = float(settings_store.get("auto_backup_hours") or 0)
    if hours <= 0:
        return False
    autos = [b for b in list_backups() if b["kind"] == "auto"]
    if not autos:
        return True
    last = datetime.fromisoformat(autos[0]["created_at"])
    return datetime.now(timezone.utc) - last >= timedelta(hours=hours)


_scheduler_started = False


def start_scheduler(first_delay: float = 600, every: float = 300) -> None:
    """Background thread: take an automatic backup when one is due (checked every few minutes)."""
    global _scheduler_started
    if _scheduler_started or not get_settings().backup_scheduler:
        return
    _scheduler_started = True

    def loop():
        time.sleep(first_delay)
        while True:
            try:
                from sqlalchemy import select

                from ..db import SessionLocal
                from ..models import Job
                with SessionLocal() as db:
                    busy = db.scalar(select(Job.id).where(Job.kind == "backup", Job.status.in_(["queued", "running"])))
                if not busy and _due():
                    jobs.submit("backup", {"kind": "auto", "include_files": bool(settings_store.get("auto_backup_files"))},
                                "scheduler")
            except Exception:  # noqa: BLE001 — never let the scheduler die
                log.exception("automatic backup check failed")
            time.sleep(every)
    threading.Thread(target=loop, name="backup-scheduler", daemon=True).start()
