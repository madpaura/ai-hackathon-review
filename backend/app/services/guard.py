"""Abuse protection for the public submission portal and sign-in: client address, rate limits,
temporary blocks and upload slots.

Counters live in memory (one server process), so they reset when the server restarts. That is enough
to stop a script hammering a link; the activity log in the database keeps the history.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager

from fastapi import HTTPException, Request

from ..config import get_settings

# (limit, window seconds). "ip" keys are per client address, "link" keys per submission link.
LIMITS: dict[str, tuple[int, int]] = {
    "view:ip": (120, 60),
    "write:ip": (60, 60), "write:link": (30, 60),          # save details, remove a file
    "upload:ip": (30, 60), "upload:ip:hour": (200, 3600),
    "upload:link": (10, 60), "upload:link:hour": (60, 3600),
    "submit:link": (5, 3600),
    "code_send:link": (1, 60), "code_send:link:hour": (5, 3600), "code_send:ip:hour": (20, 3600),
    "code_check:ip": (30, 900),
    "bad_token:ip": (20, 900),                               # then the address is blocked for BLOCK_SECONDS
    "login_fail:user_ip": (5, 900), "login_fail:ip": (20, 900),
}
BLOCK_SECONDS = 900
UPLOADS_PER_LINK = 3  # at the same time: one per artifact type


class Limiter:
    """Sliding-window counters plus temporary blocks, keyed by any string."""

    def __init__(self) -> None:
        self._hits: dict[str, deque] = defaultdict(deque)
        self._blocks: dict[str, float] = {}
        self._lock = threading.Lock()
        self._calls = 0

    def _prune(self, q: deque, now: float, window: float) -> None:
        while q and q[0][0] <= now - window:
            q.popleft()

    def hit(self, key: str, limit: int, window: float, cost: int = 1) -> float:
        """Record a hit. Returns 0 if allowed, else seconds until it would be (the hit is not recorded)."""
        now = time.monotonic()
        with self._lock:
            self._calls += 1
            if self._calls % 5000 == 0:
                self._sweep(now)
            q = self._hits[key]
            self._prune(q, now, window)
            used = sum(c for _, c in q)
            if used + cost > limit:
                wait = window
                for t, c in q:  # oldest first: when enough has expired to fit this one
                    used -= c
                    if used + cost <= limit:
                        wait = t + window - now
                        break
                return max(1.0, wait)
            q.append((now, cost))
            return 0.0

    def count(self, key: str, window: float) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if not q:
                return 0
            self._prune(q, now, window)
            return sum(c for _, c in q)

    def clear(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)
            self._blocks.pop(key, None)

    def block(self, key: str, seconds: float) -> None:
        with self._lock:
            self._blocks[key] = time.monotonic() + seconds

    def blocked(self, key: str) -> float:
        """Seconds left on a block, 0 if none."""
        with self._lock:
            until = self._blocks.get(key)
            if until is None:
                return 0.0
            left = until - time.monotonic()
            if left <= 0:
                self._blocks.pop(key, None)
                return 0.0
            return left

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
            self._blocks.clear()

    def _sweep(self, now: float) -> None:
        for k in [k for k, q in self._hits.items() if not q or q[-1][0] < now - 86400]:
            del self._hits[k]
        for k in [k for k, t in self._blocks.items() if t < now]:
            del self._blocks[k]


limiter = Limiter()


def client_ip(request: Request) -> str:
    """The caller's address. With HRS_PROXY_HOPS=n, the n-th address from the right of X-Forwarded-For
    (each trusted proxy appends the address it saw); otherwise the socket peer."""
    hops = get_settings().proxy_hops
    if hops > 0:
        chain = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(chain) >= hops:
            return chain[-hops][:64]
    return (request.client.host if request.client else "unknown")[:64]


def user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "")[:300]


def too_many(wait: float, what: str = "Too many requests") -> HTTPException:
    mins = int(wait // 60)
    when = f"{mins} minute{'s' if mins != 1 else ''}" if mins else f"{int(wait) or 1} seconds"
    return HTTPException(429, f"{what}. Please wait {when} and try again.", headers={"Retry-After": str(int(wait) or 1)})


def check(rule: str, key: str, cost: int = 1, what: str = "Too many requests") -> None:
    """Count one use of `rule` for `key`; raise 429 when over the limit."""
    limit, window = LIMITS[rule]
    if wait := limiter.hit(f"{rule}|{key}", limit, window, cost):
        raise too_many(wait, what)


def check_blocked(ip: str) -> None:
    if wait := limiter.blocked(f"ip|{ip}"):
        raise too_many(wait, "Too many invalid links from your network")


def bad_token(ip: str) -> None:
    """An unknown link was tried: after too many, block the address for a while."""
    limit, window = LIMITS["bad_token:ip"]
    key = f"bad_token:ip|{ip}"
    limiter.hit(key, 1_000_000, window)
    if limiter.count(key, window) >= limit:
        limiter.block(f"ip|{ip}", BLOCK_SECONDS)
        limiter.clear(key)


# ---------------- upload slots ----------------
_slots_lock = threading.Lock()
_active: dict[int, int] = defaultdict(int)
_total = 0


@contextmanager
def upload_slot(link_id: int):
    """At most UPLOADS_PER_LINK uploads per link and HRS_PUBLIC_UPLOAD_SLOTS overall at the same time."""
    global _total
    with _slots_lock:
        if _active[link_id] >= UPLOADS_PER_LINK:
            raise HTTPException(429, "Another upload for your team is still running. Wait for it to finish.",
                                headers={"Retry-After": "30"})
        if _total >= max(1, get_settings().public_upload_slots):
            raise HTTPException(429, "The server is busy with other uploads. Please try again in a minute.",
                                headers={"Retry-After": "60"})
        _active[link_id] += 1
        _total += 1
    try:
        yield
    finally:
        with _slots_lock:
            _active[link_id] -= 1
            if _active[link_id] <= 0:
                _active.pop(link_id, None)
            _total -= 1


# ---------------- sign-in ----------------
def login_check(request: Request, username: str) -> tuple[str, str]:
    ip = client_ip(request)
    keys = (f"login|{username.lower()}|{ip}", f"login-ip|{ip}")
    for k in keys:
        if wait := limiter.blocked("blk|" + k):
            raise too_many(wait, "Too many failed sign-in attempts")
    return keys


def login_failed(keys: tuple[str, str]) -> bool:
    """Record a failed sign-in. True when this failure started a lockout (per user+address, or per address)."""
    locked = False
    for k, rule in zip(keys, ("login_fail:user_ip", "login_fail:ip")):
        limit, window = LIMITS[rule]
        limiter.hit(k, 1_000_000, window)
        if limiter.count(k, window) >= limit:
            limiter.block("blk|" + k, BLOCK_SECONDS)
            limiter.clear(k)
            locked = True
    return locked


def login_ok(keys: tuple[str, str]) -> None:
    limiter.clear(keys[0])
