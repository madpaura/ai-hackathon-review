"""Minimal DB-backed background job runner (thread pool).

Jobs survive as records (progress, result, error). On restart, jobs that were
running are marked failed so the UI never shows phantom progress.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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
    """Raised by a job function when a cancel request was honoured. `result` records partial progress."""

    def __init__(self, result: dict | None = None):
        super().__init__("cancelled")
        self.result = result or {}


class JobContext:
    def __init__(self, job_id: int, params: dict, actor: str):
        self.job_id, self.params, self.actor = job_id, params, actor
        self._lock = threading.Lock()
        self._cancel = threading.Event()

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

    def is_cancelled(self) -> bool:
        """True once an admin asked to cancel (sticky; cheap after the first positive)."""
        if self._cancel.is_set():
            return True
        with SessionLocal() as db:
            if db.get(Job, self.job_id).status == "cancelling":
                self._cancel.set()
        return self._cancel.is_set()

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise Cancelled()

    def run_parallel(self, fn: Callable[[int], str | None], ids: list[int], workers: int | Callable[[], int],
                     noun: str = "item") -> dict:
        """Run fn(id) for each id in parallel, honouring cancel requests within ~1s.

        `workers` may be a callable: it is re-read every second, so an admin can raise or lower
        parallelism while the job runs. Items are handed out one at a time; on cancel, nothing new
        starts and items already running finish (results stay consistent).
        Returns {"done": n, "failed": {id: err}}; raises Cancelled with partial counts.
        """
        want = workers if callable(workers) else (lambda: workers)
        failed: dict[int, str] = {}
        done = 0
        queue = list(ids)
        queue.reverse()  # pop() from the end keeps the original order
        cap = max(1, min(len(ids), 64))
        pool = ThreadPoolExecutor(max_workers=cap, thread_name_prefix=f"job{self.job_id}")
        running: dict = {}
        cancelled = False
        started = time.monotonic()
        try:
            while queue or running:
                if not cancelled:
                    limit = max(1, min(cap, int(want())))
                    while queue and len(running) < limit:
                        i = queue.pop()
                        running[pool.submit(fn, i)] = i
                if not running:
                    break
                finished, _ = wait(set(running), timeout=1.0, return_when=FIRST_COMPLETED)
                for f in finished:
                    i = running.pop(f)
                    done += 1
                    err = f.exception() or f.result()
                    if err:
                        failed[i] = str(err)
                if finished and not cancelled:
                    self.advance(self._eta(done, len(ids), len(running), len(failed), started, noun), n=len(finished))
                if not cancelled and self.is_cancelled():
                    cancelled = True
                    queue.clear()
                    self.message(f"Cancelling: finishing {len(running)} {noun}(s) already in progress" if running
                                 else "Cancelling")
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if cancelled:
            raise Cancelled({"done": done, "skipped": len(ids) - done, "failed": failed})
        return {"done": done, "failed": failed}

    @staticmethod
    def _eta(done: int, total: int, running: int, failed: int, started: float, noun: str) -> str:
        parts = [f"{running} {noun}s in parallel" if running != 1 else f"1 {noun} running"] if running else []
        left = total - done
        if done and left:
            secs = (time.monotonic() - started) / done * left
            parts.append(f"~{max(1, round(secs / 60))} min left" if secs >= 90 else f"~{max(5, round(secs / 5) * 5)} s left")
        if failed:
            parts.append(f"{failed} failed")
        return " · ".join(parts)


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
    except Cancelled as c:
        r = c.result
        msg = f"Cancelled after {r['done']} of {r['done'] + r['skipped']}" if "done" in r and "skipped" in r else "Cancelled"
        ctx._update(status="cancelled", finished_at=now(), message=msg, result=r)
    except Exception as e:  # noqa: BLE001 — record any failure on the job
        log.exception("job %s failed", job_id)
        ctx._update(status="failed", error=f"{e}\n{traceback.format_exc()[-2000:]}", finished_at=now())


def recover_on_startup() -> None:
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.status.in_(["running", "queued", "cancelling"]))
                   .values(status="failed", error="Server restarted while job was running", finished_at=now()))
        db.commit()
