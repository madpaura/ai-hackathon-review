"""Minimal DB-backed background job runner (thread pool).

Jobs survive as records (progress, result, error). On restart, jobs that were
running are marked failed so the UI never shows phantom progress.
"""
from __future__ import annotations

import logging
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from sqlalchemy import update

from ..config import get_settings
from ..db import SessionLocal
from ..models import Job, now

log = logging.getLogger(__name__)
_registry: dict[str, Callable[["JobContext"], dict | None]] = {}
_executor: ThreadPoolExecutor | None = None
_lock = threading.Lock()


class Cancelled(Exception):
    pass


class JobContext:
    def __init__(self, job_id: int, params: dict, actor: str):
        self.job_id, self.params, self.actor = job_id, params, actor
        self._lock = threading.Lock()

    def _update(self, **fields) -> None:
        with SessionLocal() as db:
            db.execute(update(Job).where(Job.id == self.job_id).values(**fields))
            db.commit()

    def set_total(self, n: int, message: str = "") -> None:
        self._update(total=n, progress=0, message=message)

    def advance(self, message: str = "", n: int = 1) -> None:
        with self._lock, SessionLocal() as db:
            job = db.get(Job, self.job_id)
            job.progress = (job.progress or 0) + n
            if message:
                job.message = message
            db.commit()

    def message(self, message: str) -> None:
        self._update(message=message)

    def check_cancelled(self) -> None:
        with SessionLocal() as db:
            if db.get(Job, self.job_id).status == "cancelling":
                raise Cancelled()


def register(kind: str):
    def deco(fn):
        _registry[kind] = fn
        return fn
    return deco


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=get_settings().worker_threads, thread_name_prefix="job")
        return _executor


def submit(kind: str, params: dict | None = None, actor: str = "system") -> Job:
    if kind not in _registry:
        raise ValueError(f"Unknown job kind {kind}")
    with SessionLocal() as db:
        job = Job(kind=kind, params=params or {}, created_by=actor)
        db.add(job)
        db.commit()
        db.refresh(job)
    _pool().submit(_run, job.id)
    return job


def run_inline(kind: str, params: dict | None = None, actor: str = "system") -> Job:
    """Run synchronously (tests, CLI)."""
    with SessionLocal() as db:
        job = Job(kind=kind, params=params or {}, created_by=actor)
        db.add(job)
        db.commit()
        jid = job.id
    _run(jid)
    with SessionLocal() as db:
        return db.get(Job, jid)


def _run(job_id: int) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job.status == "cancelling":
            job.status, job.finished_at = "cancelled", now()
            db.commit()
            return
        job.status = "running"
        db.commit()
        kind, params, actor = job.kind, dict(job.params or {}), job.created_by
    ctx = JobContext(job_id, params, actor)
    try:
        result = _registry[kind](ctx) or {}
        ctx._update(status="done", result=result, finished_at=now())
    except Cancelled:
        ctx._update(status="cancelled", finished_at=now(), message="Cancelled")
    except Exception as e:  # noqa: BLE001 — record any failure on the job
        log.exception("job %s failed", job_id)
        ctx._update(status="failed", error=f"{e}\n{traceback.format_exc()[-2000:]}", finished_at=now())


def recover_on_startup() -> None:
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.status.in_(["running", "queued", "cancelling"]))
                   .values(status="failed", error="Server restarted while job was running", finished_at=now()))
        db.commit()
