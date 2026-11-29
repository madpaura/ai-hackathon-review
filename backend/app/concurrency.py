"""Live-adjustable parallelism (Admin > AI models > Parallel processing).

Each limit is a runtime setting re-read every few seconds, so raising or lowering it
takes effect immediately, including for a job that is already running.

- parallel_ideas / parallel_eval: how many ideas a pipeline / evaluator job works on at once
- parallel_docs: attachments of one idea handled at the same time
- llm_max_concurrent / vision_max_concurrent: simultaneous model calls across the whole server
  (separate so image descriptions never starve scoring, and vice versa)
- extract_max_concurrent: heavy document conversions at once (CPU / RAM bound)
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from contextlib import contextmanager

log = logging.getLogger(__name__)

# key -> (label, min, max)
LIMITS: dict[str, tuple[str, int, int]] = {
    "parallel_ideas": ("Ideas processed at once (shortlisting)", 1, 32),
    "parallel_docs": ("Documents per idea at once", 1, 16),
    "llm_max_concurrent": ("Simultaneous text-model calls", 1, 64),
    "vision_max_concurrent": ("Simultaneous vision-model calls", 1, 64),
    "extract_max_concurrent": ("Document conversions at once", 1, 16),
    "parallel_eval": ("Final submissions evaluated at once", 1, 16),
}
_TTL = 3.0
_cache: dict[str, tuple[float, int]] = {}
_cache_lock = threading.Lock()


def value(key: str) -> int:
    """Current limit, clamped to its bounds; cached for a few seconds."""
    from . import settings_store
    from .config import get_settings
    t = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and t - hit[0] < _TTL:
            return hit[1]
    _, lo, hi = LIMITS[key]
    try:
        v = int(settings_store.get(key) or 0)
    except (TypeError, ValueError):
        v = 0
    if not v:
        v = get_settings().llm_concurrency if key == "parallel_ideas" else lo
    v = max(lo, min(hi, v))
    with _cache_lock:
        _cache[key] = (t, v)
    return v


def invalidate() -> None:
    with _cache_lock:
        _cache.clear()


def values() -> dict[str, int]:
    return {k: value(k) for k in LIMITS}


class Limiter:
    """Counting semaphore whose size follows a runtime setting."""

    def __init__(self, key: str):
        self.key = key
        self._cv = threading.Condition()
        self.active = 0
        self.waiting = 0

    @contextmanager
    def slot(self):
        with self._cv:
            self.waiting += 1
            try:
                while self.active >= value(self.key):
                    self._cv.wait(timeout=1.0)  # wake periodically to pick up a raised limit
            finally:
                self.waiting -= 1
            self.active += 1
        try:
            yield
        finally:
            with self._cv:
                self.active -= 1
                self._cv.notify_all()


TEXT = Limiter("llm_max_concurrent")
VISION = Limiter("vision_max_concurrent")
EXTRACT = Limiter("extract_max_concurrent")
_BY_ROLE = {"text": TEXT, "vision": VISION}


def for_role(role: str) -> Limiter:
    return _BY_ROLE.get(role, TEXT)


# ---------------- provider throttling ----------------
_TRANSIENT_RE = re.compile(r"\b(429|529|503|rate.?limit|overloaded|too many requests)\b", re.I)
_throttles: deque[tuple[float, str]] = deque(maxlen=500)


def is_throttle(err: Exception) -> bool:
    return bool(_TRANSIENT_RE.search(str(err)))


def note_throttle(role: str) -> None:
    _throttles.append((time.time(), role))


def throttles_recent(seconds: int = 900) -> dict[str, int]:
    cut = time.time() - seconds
    out = {"text": 0, "vision": 0}
    for t, r in list(_throttles):
        if t >= cut:
            out[r] = out.get(r, 0) + 1
    return out


def status() -> dict:
    return {
        "values": values(),
        "limits": {k: {"label": lab, "min": lo, "max": hi} for k, (lab, lo, hi) in LIMITS.items()},
        "in_use": {name: {"active": lim.active, "waiting": lim.waiting, "limit": value(lim.key)}
                   for name, lim in (("text", TEXT), ("vision", VISION), ("extract", EXTRACT))},
        "throttled_15min": throttles_recent(),
    }
