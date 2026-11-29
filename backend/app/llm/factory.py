"""Builds the configured provider and records token usage per call."""
from __future__ import annotations

import logging
import threading

from .. import settings_store
from ..config import get_settings
from ..db import SessionLocal
from ..models import LLMUsage
from .base import LLMError, LLMProvider, LLMResult

log = logging.getLogger(__name__)
PROVIDERS = ("anthropic", "openai", "azure", "ollama", "mock")
_sem: threading.BoundedSemaphore | None = None


def _semaphore() -> threading.BoundedSemaphore:
    global _sem
    if _sem is None:
        _sem = threading.BoundedSemaphore(max(1, get_settings().llm_concurrency))
    return _sem


def build_provider(name: str | None = None, model: str | None = None, fast_model: str | None = None) -> LLMProvider:
    s = get_settings()
    name = (name or settings_store.get("llm_provider") or "mock").lower()
    model = model if model is not None else (settings_store.get("llm_model") or "")
    fast_model = fast_model if fast_model is not None else (settings_store.get("llm_model_fast") or "")
    effort = settings_store.get("llm_effort") or "medium"
    emb_model = settings_store.get("embedding_model") or ""
    if name == "anthropic":
        from .anthropic_provider import AnthropicProvider
        return AnthropicProvider(model, fast_model, effort)
    if name == "openai":
        from .openai_provider import OpenAIProvider
        return OpenAIProvider(model, fast_model, effort, embedding_model=emb_model)
    if name == "azure":
        from .openai_provider import AzureOpenAIProvider
        return AzureOpenAIProvider(model, fast_model, effort, endpoint=s.azure_endpoint,
                                   api_version=s.azure_api_version, embedding_model=emb_model)
    if name == "ollama":
        from .openai_provider import OllamaProvider
        return OllamaProvider(model, fast_model, effort, base_url=s.ollama_base_url, embedding_model=emb_model)
    if name == "mock":
        from .mock_provider import MockProvider
        return MockProvider(model, fast_model, effort)
    raise LLMError(f"Unknown LLM provider '{name}'. Choose one of {PROVIDERS}")


class LLM:
    """Thin facade: concurrency limit, one JSON retry, usage accounting."""

    def __init__(self, provider: LLMProvider | None = None):
        self.p = provider or build_provider()

    @property
    def label(self) -> str:
        return f"{self.p.name}:{self.p.model}"

    def _record(self, task: str, res: LLMResult | None, ok: bool) -> None:
        try:
            with SessionLocal() as db:
                db.add(LLMUsage(task=task, provider=self.p.name, model=(res.model if res else self.p.model),
                                input_tokens=res.input_tokens if res else 0,
                                output_tokens=res.output_tokens if res else 0, ok=ok))
                db.commit()
        except Exception:  # usage logging must never break the pipeline
            log.exception("failed to record LLM usage")

    def text(self, system: str, user: str, *, task: str, fast: bool = False,
             max_tokens: int = 8000, ctx: dict | None = None) -> str:
        with _semaphore():
            try:
                res = self.p.complete_text(system, user, task=task, fast=fast, max_tokens=max_tokens, ctx=ctx)
            except Exception:
                self._record(task, None, False)
                raise
        self._record(task, res, True)
        return res.text

    def json(self, system: str, user: str, schema: dict, *, task: str, fast: bool = False,
             max_tokens: int = 16000, ctx: dict | None = None) -> dict:
        last: Exception | None = None
        for attempt in range(2):
            with _semaphore():
                try:
                    res = self.p.complete_json(system, user, schema, task=task, fast=fast,
                                               max_tokens=max_tokens, ctx=ctx)
                    self._record(task, res, True)
                    return res.data or {}
                except LLMError as e:
                    self._record(task, None, False)
                    last = e
                    if "invalid JSON" not in str(e) and "no JSON" not in str(e):
                        raise
        raise last  # type: ignore[misc]


    def vision_json(self, system: str, user: str, images: list[tuple[bytes, str]], schema: dict, *, task: str,
                    max_tokens: int = 8000, ctx: dict | None = None) -> dict:
        with _semaphore():
            try:
                res = self.p.complete_vision_json(system, user, images, schema, task=task, max_tokens=max_tokens, ctx=ctx)
            except Exception:
                self._record(task, None, False)
                raise
        self._record(task, res, True)
        return res.data or {}


def get_llm() -> LLM:
    return LLM()


def get_vision_llm() -> LLM:
    """Vision may use a different provider/model than text (e.g. text on Ollama, images on Claude)."""
    vp = (settings_store.get("vision_provider") or "").strip()
    vm = (settings_store.get("vision_model") or "").strip()
    if not vp:
        return LLM(build_provider(None, vm or None, vm or None))
    return LLM(build_provider(vp, vm, vm))
