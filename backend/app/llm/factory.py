"""Builds the configured provider and records token usage per call."""
from __future__ import annotations

import logging
import random
import time
from typing import Callable, TypeVar

from .. import concurrency, settings_store
from ..config import get_settings
from ..db import SessionLocal
from ..models import LLMUsage
from .base import LLMError, LLMProvider, LLMResult

T = TypeVar("T")

log = logging.getLogger(__name__)
PROVIDERS = ("anthropic", "openai", "openai_compatible", "azure", "ollama", "mock")
THROTTLE_RETRIES = 4  # extra attempts after a provider says "slow down" (on top of the SDK's own retries)


def _legacy_provider(name: str, model: str = "", fast_model: str = "") -> LLMProvider:
    """Kind-only construction from environment settings (used when no connection is configured)."""
    from ..models import LLMConnection
    from .connections import make_provider
    s = get_settings()
    url = {"openai": s.openai_base_url, "azure": s.azure_endpoint, "ollama": s.ollama_base_url}.get(name, "")
    conn = LLMConnection(name=name, kind=name, base_url=url or "", api_version=s.azure_api_version, json_mode="auto")
    return make_provider(conn, model, fast_model, settings_store.get("llm_effort") or "medium", api_key="")


def _resolve(role: str) -> LLMProvider:
    from .connections import KINDS, get_connection, make_provider
    effort = settings_store.get("llm_effort") or "medium"
    with SessionLocal() as db:
        text_conn = get_connection(db, settings_store.get("llm_connection_id", db))
        text_model = settings_store.get("llm_model", db) or ""
        if role == "text":
            conn, model, fast = text_conn, text_model, settings_store.get("llm_model_fast", db) or ""
        elif role == "vision":
            vconn = get_connection(db, settings_store.get("vision_connection_id", db))
            vmodel = settings_store.get("vision_model", db) or ""
            conn = vconn or text_conn
            model = vmodel or (text_model if conn is text_conn else "")
            fast = model
        else:
            raise LLMError(f"unknown role {role}")
        if conn is None:  # nothing configured yet: fall back to env-based kind
            return _legacy_provider((settings_store.get("llm_provider", db) or "mock").lower(), model, fast)
        if not conn.enabled:
            raise LLMError(f"Connection '{conn.name}' is disabled")
        model = model or KINDS.get(conn.kind, {}).get("default_model", "")
        p = make_provider(conn, model, fast, effort)
        p.conn_name = conn.name
        return p


def build_provider(name: str | None = None, model: str | None = None, fast_model: str | None = None) -> LLMProvider:
    """Text-role provider from the configured connection; `name` forces a provider kind (legacy/tests)."""
    if name:
        if name not in PROVIDERS:
            raise LLMError(f"Unknown LLM provider '{name}'. Choose one of {PROVIDERS}")
        return _legacy_provider(name, model or "", fast_model or "")
    return _resolve("text")


def embedding_provider() -> tuple[LLMProvider | None, str]:
    """(provider, model) for embeddings, or (None, "local") for offline TF-IDF."""
    from .connections import EMBEDDING_CAPABLE, get_connection, make_provider
    with SessionLocal() as db:
        conn = get_connection(db, settings_store.get("embedding_connection_id", db))
        model = settings_store.get("embedding_model", db) or ""
        if conn is None:
            legacy = (settings_store.get("embedding_provider", db) or "local").lower()
            if legacy == "local":
                return None, "local"
            return _legacy_provider(legacy, "x", "x"), legacy
        if conn.kind not in EMBEDDING_CAPABLE:
            raise LLMError(f"Connection '{conn.name}' ({conn.kind}) has no embeddings API")
        return make_provider(conn, model or "x", "", api_key=None, embedding_model=model), f"{conn.name}:{model}"


class LLM:
    """Thin facade: per-role concurrency limit, back-off on rate limits, one JSON retry, usage accounting."""

    def __init__(self, provider: LLMProvider | None = None, role: str = "text"):
        self.p = provider or build_provider()
        self.role = role
        self.limiter = concurrency.for_role(role)

    @property
    def label(self) -> str:
        return f"{getattr(self.p, 'conn_name', self.p.name)}:{self.p.model}"

    def _record(self, task: str, res: LLMResult | None, ok: bool) -> None:
        try:
            with SessionLocal() as db:
                db.add(LLMUsage(task=task, provider=self.p.name, model=(res.model if res else self.p.model),
                                input_tokens=res.input_tokens if res else 0,
                                output_tokens=res.output_tokens if res else 0, ok=ok))
                db.commit()
        except Exception:  # usage logging must never break the pipeline
            log.exception("failed to record LLM usage")

    def _call(self, task: str, fn: Callable[[], T]) -> T:
        """Run one provider call inside a concurrency slot; on 429/overloaded wait (outside the slot) and retry."""
        for attempt in range(THROTTLE_RETRIES + 1):
            with self.limiter.slot():
                try:
                    return fn()
                except Exception as e:
                    self._record(task, None, False)
                    if attempt >= THROTTLE_RETRIES or not concurrency.is_throttle(e):
                        raise
                    concurrency.note_throttle(self.role)
            delay = min(60.0, 2.0 * 2 ** attempt) * random.uniform(0.75, 1.25)
            log.warning("%s rate-limited on %s; retrying in %.0fs (lower the parallel limit if this repeats)",
                        self.label, task, delay)
            time.sleep(delay)
        raise AssertionError("unreachable")

    def text(self, system: str, user: str, *, task: str, fast: bool = False,
             max_tokens: int = 8000, ctx: dict | None = None) -> str:
        res = self._call(task, lambda: self.p.complete_text(system, user, task=task, fast=fast,
                                                            max_tokens=max_tokens, ctx=ctx))
        self._record(task, res, True)
        return res.text

    def json(self, system: str, user: str, schema: dict, *, task: str, fast: bool = False,
             max_tokens: int = 16000, ctx: dict | None = None) -> dict:
        last: Exception | None = None
        for attempt in range(2):
            try:
                res = self._call(task, lambda: self.p.complete_json(system, user, schema, task=task, fast=fast,
                                                                    max_tokens=max_tokens, ctx=ctx))
                self._record(task, res, True)
                return res.data or {}
            except LLMError as e:
                last = e
                if "invalid JSON" not in str(e) and "no JSON" not in str(e):
                    raise
        raise last  # type: ignore[misc]

    def vision_json(self, system: str, user: str, images: list[tuple[bytes, str]], schema: dict, *, task: str,
                    max_tokens: int = 8000, ctx: dict | None = None) -> dict:
        res = self._call(task, lambda: self.p.complete_vision_json(system, user, images, schema, task=task,
                                                                   max_tokens=max_tokens, ctx=ctx))
        self._record(task, res, True)
        return res.data or {}


def get_llm() -> LLM:
    return LLM()


def get_vision_llm() -> LLM:
    """Vision may use a different connection/model than text (e.g. text on LiteLLM, images on local Ollama)."""
    return LLM(_resolve("vision"), role="vision")
