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
from ..models import Job, JobLog, now

log = logging.getLogger(__name__)
_registry: dict[str, Callable[["JobContext"], dict | None]] = {}
_executor: ThreadPoolExecutor | None = None
_lock = threading.Lock()
MAX_LOG_LINES = 5000  # per job; beyond this only warnings and errors are kept

# The job a thread is working for, so code deep in the pipeline can write to that job's log.
_tls = threading.local()


def current() -> "JobContext | None":
    return getattr(_tls, "ctx", None)


def carry(fn: Callable) -> Callable:
    """Wrap fn so it logs to the calling thread's job when run on another thread (thread pools)."""
    ctx = current()
    if ctx is None:
        return fn

    def wrapped(*a, **k):
        prev = current()
        _tls.ctx = ctx
        try:
            return fn(*a, **k)
        finally:
            _tls.ctx = prev
    return wrapped


def job_log(message: str, level: str = "info") -> None:
    """Append to the current job's log (no-op outside a job)."""
    ctx = current()
    if ctx is not None:
        ctx.log(message, level)


class _JobLogHandler(logging.Handler):
    """Route warnings and errors from app code running inside a job into that job's log."""

    def emit(self, record: logging.LogRecord) -> None:
        ctx = current()
        if ctx is None or getattr(_tls, "in_log", False) or record.levelno < logging.WARNING:
            return
        try:
            msg = record.getMessage()
            if record.exc_info and record.exc_info[1] is not None:
                msg += f" ({type(record.exc_info[1]).__name__}: {record.exc_info[1]})"
            ctx.log(msg, "error" if record.levelno >= logging.ERROR else "warning")
        except Exception:  # noqa: BLE001 — logging must never break a job
            pass


logging.getLogger("app").addHandler(_JobLogHandler())


class Cancelled(Exception):
    """Raised by a job function when a cancel request was honoured. `result` records partial progress."""

    def __init__(self, result: dict | None = None):
        super().__init__("cancelled")
        self.result = result or {}


class JobContext:
    def __init__(self, job_id: int, params: dict, actor: str):
        self.job_id, self.params, self.actor = job_id, params, actor
        self._lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._log_lines = 0
        self._cancel = threading.Event()

    def log(self, message: str, level: str = "info") -> None:
        """Append one line to this job's log (thread-safe)."""
        level = level if level in ("info", "warning", "error") else "info"
        with self._log_lock:
            if self._log_lines >= MAX_LOG_LINES and level == "info":
                return
            self._log_lines += 1
            _tls.in_log = True
            try:
                with SessionLocal() as db:
                    db.add(JobLog(job_id=self.job_id, level=level, message=str(message)[:4000]))
                    if self._log_lines == MAX_LOG_LINES:
                        db.add(JobLog(job_id=self.job_id, level="warning",
                                      message=f"Log limit of {MAX_LOG_LINES} lines reached; only warnings and errors from now on"))
                    db.commit()
            except Exception:  # noqa: BLE001 — logging must never break a job
                pass
            finally:
                _tls.in_log = False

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
                     noun: str = "item", labels: dict[int, str] | None = None, log_success: bool = True) -> dict:
        """Run fn(id) for each id in parallel, honouring cancel requests within ~1s.

        `workers` may be a callable: it is re-read every second, so an admin can raise or lower
        parallelism while the job runs. Items are handed out one at a time; on cancel, nothing new
        starts and items already running finish (results stay consistent).
        Returns {"done": n, "failed": {id: err}}; raises Cancelled with partial counts.
        """
        want = workers if callable(workers) else (lambda: workers)
        name = (lambda i: (labels or {}).get(i) or f"{noun} #{i}")
        timed = carry(lambda i: (time.monotonic(), fn(i)))  # worker threads log to this job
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
                        running[pool.submit(timed, i)] = (i, time.monotonic())
                if not running:
                    break
                finished, _ = wait(set(running), timeout=1.0, return_when=FIRST_COMPLETED)
                for f in finished:
                    i, t0 = running.pop(f)
                    done += 1
                    exc = f.exception()
                    err = exc or f.result()[1]
                    secs = time.monotonic() - t0
                    if err:
                        failed[i] = str(err)
                        self.log(f"✗ {name(i)} failed after {secs:.1f}s: {err}", "error")
                    elif log_success:
                        self.log(f"✓ {name(i)} ({secs:.1f}s)")
                if finished and not cancelled:
                    self.advance(self._eta(done, len(ids), len(running), len(failed), started, noun), n=len(finished))
                if not cancelled and self.is_cancelled():
                    cancelled = True
                    queue_left = list(queue)
                    queue.clear()
                    self.message(f"Cancelling: finishing {len(running)} {noun}(s) already in progress" if running
                                 else "Cancelling")
                    self.log(f"Cancel requested: {len(queue_left)} {noun}(s) skipped, waiting for {len(running)} in progress",
                             "warning")
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        if cancelled:
            raise Cancelled({"done": done, "skipped": len(ids) - done, "failed": failed})
        self.message(f"{done} {noun}{'' if done == 1 else 's'} finished" + (f", {len(failed)} failed" if failed else ""))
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
    shown = {k: v for k, v in params.items() if v not in (None, [], "", False)}
    if isinstance(shown.get("idea_ids"), list) and len(shown["idea_ids"]) > 10:
        shown["idea_ids"] = f"{len(shown['idea_ids'])} ideas"
    if isinstance(shown.get("ids"), list) and len(shown["ids"]) > 10:
        shown["ids"] = f"{len(shown['ids'])} items"
    started = time.monotonic()
    _tls.ctx = ctx
    ctx.log(f"Started {kind.replace('_', ' ')} by {actor}" + (f" · {shown}" if shown else ""))
    try:
        result = _registry[kind](ctx) or {}
        ctx.log(f"Finished in {_dur(time.monotonic() - started)}" + (f" · {_summary(result)}" if result else ""))
        ctx._update(status="done", result=result, finished_at=now())
    except Cancelled as c:
        r = c.result
        msg = f"Cancelled after {r['done']} of {r['done'] + r['skipped']}" if "done" in r and "skipped" in r else "Cancelled"
        ctx.log(f"{msg} ({_dur(time.monotonic() - started)})", "warning")
        ctx._update(status="cancelled", finished_at=now(), message=msg, result=r)
    except Exception as e:  # noqa: BLE001 — record any failure on the job
        _tls.ctx = None  # the traceback goes to the server log; the job log gets one readable line
        log.exception("job %s failed", job_id)
        ctx.log(f"Failed after {_dur(time.monotonic() - started)}: {type(e).__name__}: {e}", "error")
        ctx._update(status="failed", error=f"{e}\n{traceback.format_exc()[-2000:]}", finished_at=now())
    finally:
        _tls.ctx = None


def _dur(secs: float) -> str:
    return f"{secs:.1f}s" if secs < 90 else f"{int(secs // 60)}m {int(secs % 60)}s"


def _summary(result: dict) -> str:
    parts = []
    for k, v in result.items():
        if isinstance(v, dict):
            v = len(v) if k == "failed" else None
        if isinstance(v, list):
            v = ", ".join(map(str, v)) if len(v) <= 8 else f"{len(v)} items"
        if v is not None:
            parts.append(f"{k.replace('_', ' ')}: {v}")
    return "; ".join(parts)[:500]


def recover_on_startup() -> None:
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.status.in_(["running", "queued", "cancelling"]))
                   .values(status="failed", error="Server restarted while job was running", finished_at=now()))
        db.commit()
