"""Named LLM connections (provider kind + full base URL + key) and live model discovery.

Roles (text scoring, fast wiki model, vision, embeddings) point at a connection id
plus a model chosen from the list the endpoint itself reports.
"""
from __future__ import annotations

import os
import re
import threading
import time
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import LLMConnection
from .base import LLMError, LLMProvider

KINDS: dict[str, dict] = {
    "anthropic": {"label": "Anthropic (Claude)", "url_required": False, "default_url": "https://api.anthropic.com",
                  "url_hint": "Leave blank for api.anthropic.com, or a gateway URL that speaks the Anthropic API",
                  "key_env": "ANTHROPIC_API_KEY", "default_model": "claude-opus-5-5"},
    "openai": {"label": "OpenAI", "url_required": False, "default_url": "https://api.openai.com/v1",
               "url_hint": "Leave blank for api.openai.com", "key_env": "OPENAI_API_KEY", "default_model": "gpt-4.1"},
    "openai_compatible": {"label": "OpenAI-compatible (LiteLLM, vLLM, LM Studio, OpenRouter…)", "url_required": True,
                          "default_url": "", "key_env": "",
                          "url_hint": "LiteLLM: http://litellm:4000 · vLLM: http://host:8000/v1 · LM Studio: http://localhost:1234/v1 · OpenRouter: https://openrouter.ai/api/v1",
                          "default_model": ""},
    "azure": {"label": "Azure OpenAI", "url_required": True, "default_url": "",
              "url_hint": "https://<resource>.openai.azure.com · model = deployment name",
              "key_env": "AZURE_OPENAI_API_KEY", "default_model": ""},
    "ollama": {"label": "Ollama", "url_required": True, "default_url": "http://localhost:11434",
               "url_hint": "http://localhost:11434 or http://<gpu-host>:11434", "key_env": "", "default_model": ""},
    "mock": {"label": "Mock (offline heuristics, demo only)", "url_required": False, "default_url": "",
             "url_hint": "", "key_env": "", "default_model": "mock-heuristic-1"},
}
EMBEDDING_CAPABLE = {"openai", "openai_compatible", "azure", "ollama"}


def get_key(conn: LLMConnection) -> str:
    from ..services.notify import decrypt
    return decrypt(conn.api_key_enc) if conn.api_key_enc else ""


def set_key(conn: LLMConnection, key: str) -> None:
    from ..services.notify import encrypt
    conn.api_key_enc = encrypt(key) if key else ""


def normalize_url(kind: str, url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if not re.match(r"^https?://", url):
        raise ValueError("Base URL must start with http:// or https://")
    if kind == "openai_compatible" and urlparse(url).path in ("", "/"):
        url += "/v1"  # LiteLLM, vLLM, LM Studio all serve the OpenAI API under /v1
    return url


# ---------------- provider construction ----------------
def make_provider(conn: LLMConnection, model: str = "", fast_model: str = "", effort: str = "medium", *,
                  api_key: str | None = None, embedding_model: str = "") -> LLMProvider:
    key = get_key(conn) if api_key is None else api_key
    k = conn.kind
    if k == "anthropic":
        from .anthropic_provider import AnthropicProvider
        return AnthropicProvider(model, fast_model, effort, base_url=conn.base_url, api_key=key)
    if k in ("openai", "openai_compatible"):
        from .openai_provider import OpenAIProvider
        if k == "openai_compatible" and not conn.base_url:
            raise LLMError(f"Connection '{conn.name}' needs a base URL")
        p = OpenAIProvider(model, fast_model, effort, base_url=conn.base_url, api_key=key,
                           json_mode=conn.json_mode, embedding_model=embedding_model)
        p.name = k
        if k == "openai_compatible" and not model:
            raise LLMError(f"Pick a model for connection '{conn.name}' (Admin > AI models)")
        return p
    if k == "azure":
        from .openai_provider import AzureOpenAIProvider
        return AzureOpenAIProvider(model, fast_model, effort, endpoint=conn.base_url, api_version=conn.api_version,
                                   api_key=key, json_mode=conn.json_mode, embedding_model=embedding_model)
    if k == "ollama":
        from .openai_provider import OllamaProvider
        if not model and not embedding_model:
            raise LLMError(f"Pick a model for connection '{conn.name}' (Admin > AI models)")
        return OllamaProvider(model, fast_model, effort, base_url=conn.base_url, api_key=key,
                              json_mode=conn.json_mode, embedding_model=embedding_model)
    if k == "mock":
        from .mock_provider import MockProvider
        return MockProvider(model, fast_model, effort)
    raise LLMError(f"Unknown connection kind '{k}'")


# ---------------- model discovery ----------------
_cache: dict[tuple, tuple[float, list[dict]]] = {}
_cache_lock = threading.Lock()
CACHE_SECONDS = 300


def _guess(mid: str) -> dict:
    m = mid.lower()
    embedding = any(t in m for t in ("embed", "bge-", "e5-", "gte-", "minilm"))
    non_chat = any(t in m for t in ("whisper", "tts", "dall-e", "moderation", "rerank", "audio", "realtime", "transcribe"))
    vision = None
    if any(t in m for t in ("vision", "-vl", "vl-", "llava", "gpt-4o", "gpt-4.1", "gpt-5", "claude", "gemini", "pixtral",
                            "ocr", "qwen2.5-vl", "qwen3-vl", "minicpm-v", "llama3.2-vision", "gemma3")):
        vision = True
    return {"embedding": embedding, "chat": not embedding and not non_chat, "vision": vision}


def _models_openai_like(base_url: str, key: str) -> list[dict]:
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    with httpx.Client(timeout=15, headers=headers) as c:
        r = c.get(base_url.rstrip("/") + "/models")
        if r.status_code in (401, 403):
            raise LLMError(f"Authentication failed (HTTP {r.status_code}) — check the API key")
        r.raise_for_status()
        out = [{"id": m["id"], "label": m["id"], "owned_by": m.get("owned_by", ""), **_guess(m["id"])}
               for m in r.json().get("data", []) if m.get("id")]
        # LiteLLM exposes capabilities at /model/info (outside /v1)
        root = base_url[:-3] if base_url.rstrip("/").endswith("/v1") else base_url
        try:
            info = c.get(root.rstrip("/") + "/model/info")
            if info.status_code == 200:
                caps = {}
                for d in info.json().get("data", []):
                    mi = d.get("model_info") or {}
                    caps[d.get("model_name")] = {
                        "vision": mi.get("supports_vision"),
                        "embedding": mi.get("mode") == "embedding",
                        "context": mi.get("max_input_tokens"),
                    }
                for m in out:
                    if m["id"] in caps:
                        cp = caps[m["id"]]
                        if cp["vision"] is not None:
                            m["vision"] = bool(cp["vision"])
                        if cp["embedding"]:
                            m["embedding"], m["chat"] = True, False
                        m["context"] = cp["context"]
                        m["source"] = "litellm"
        except (httpx.HTTPError, ValueError):
            pass
    return out


def _models_ollama(base_url: str, key: str) -> list[dict]:
    from .openai_provider import ollama_root
    root = ollama_root(base_url)
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    with httpx.Client(timeout=15, headers=headers) as c:
        r = c.get(root + "/api/tags")
        r.raise_for_status()
        out = []
        for m in r.json().get("models", [])[:60]:
            name = m.get("name") or m.get("model")
            caps: list = []
            try:
                caps = c.post(root + "/api/show", json={"model": name}).json().get("capabilities") or []
            except (httpx.HTTPError, ValueError):
                pass
            d = m.get("details") or {}
            remote = bool(m.get("remote_host"))
            out.append({
                "id": name, "label": name, "vision": "vision" in caps if caps else _guess(name)["vision"],
                "embedding": "embedding" in caps if caps else _guess(name)["embedding"],
                "chat": ("completion" in caps) if caps else not _guess(name)["embedding"],
                "params": d.get("parameter_size", ""), "remote": remote,
                "note": f"runs on {m.get('remote_host')}: data leaves this network" if remote else "local",
            })
    return out


def _models_anthropic(conn: LLMConnection, key: str) -> list[dict]:
    import anthropic
    kw: dict = {"max_retries": 1, "timeout": 20}
    if conn.base_url:
        kw["base_url"] = conn.base_url
    if key:
        kw["api_key"] = key
    try:
        client = anthropic.Anthropic(**kw)
        out = []
        for m in client.models.list():
            caps = getattr(m, "capabilities", None) or {}
            vision = None
            try:
                vision = bool(caps["image_input"]["supported"])
            except (KeyError, TypeError):
                vision = True
            out.append({"id": m.id, "label": f"{m.display_name} ({m.id})", "vision": vision, "embedding": False,
                        "chat": True, "context": getattr(m, "max_input_tokens", None)})
        return out
    except anthropic.AuthenticationError as e:
        raise LLMError("Anthropic authentication failed — set an API key on this connection or ANTHROPIC_API_KEY") from e
    except anthropic.APIConnectionError as e:
        raise LLMError(f"Cannot reach {conn.base_url or 'api.anthropic.com'}: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"Anthropic API error {e.status_code}: {e.message}") from e


def _models_azure(conn: LLMConnection, key: str) -> list[dict]:
    """Azure lists base models, not your deployments; useful as hints only."""
    ver = conn.api_version or "2024-10-21"
    try:
        with httpx.Client(timeout=15, headers={"api-key": key or os.getenv("AZURE_OPENAI_API_KEY", "")}) as c:
            r = c.get(f"{conn.base_url.rstrip('/')}/openai/deployments?api-version=2022-12-01")
            if r.status_code == 200 and r.json().get("data"):
                return [{"id": d["id"], "label": f"{d['id']} ({d.get('model', '')})", **_guess(d.get("model", d["id"]))}
                        for d in r.json()["data"]]
            r = c.get(f"{conn.base_url.rstrip('/')}/openai/models?api-version={ver}")
            r.raise_for_status()
            return [{"id": m["id"], "label": f"{m['id']} (base model: use your deployment name)", **_guess(m["id"])}
                    for m in r.json().get("data", [])]
    except httpx.HTTPError as e:
        raise LLMError(f"Azure model listing failed: {e}") from e


def list_models(conn: LLMConnection, refresh: bool = False, api_key: str | None = None) -> list[dict]:
    key = get_key(conn) if api_key is None else api_key
    ck = (conn.kind, conn.base_url, key[-6:] if key else "")
    with _cache_lock:
        hit = _cache.get(ck)
        if hit and not refresh and time.time() - hit[0] < CACHE_SECONDS:
            return hit[1]
    try:
        if conn.kind == "mock":
            models = [{"id": "mock-heuristic-1", "label": "mock-heuristic-1", "vision": True, "embedding": False, "chat": True}]
        elif conn.kind == "anthropic":
            models = _models_anthropic(conn, key)
        elif conn.kind == "ollama":
            models = _models_ollama(conn.base_url, key)
        elif conn.kind == "azure":
            models = _models_azure(conn, key)
        else:
            base = conn.base_url or "https://api.openai.com/v1"
            models = _models_openai_like(base, key or (os.getenv("OPENAI_API_KEY", "") if conn.kind == "openai" else ""))
    except httpx.ConnectError as e:
        raise LLMError(f"Cannot connect to {conn.base_url or conn.kind}: {e}") from e
    except httpx.HTTPStatusError as e:
        raise LLMError(f"Model listing failed: HTTP {e.response.status_code} from {e.request.url}") from e
    except httpx.HTTPError as e:
        raise LLMError(f"Model listing failed: {e}") from e
    models.sort(key=lambda m: (m.get("remote", False), not m.get("chat", True), m["id"]))
    with _cache_lock:
        _cache[ck] = (time.time(), models)
    return models


def probe(conn: LLMConnection, api_key: str | None = None) -> dict:
    t = time.time()
    try:
        models = list_models(conn, refresh=True, api_key=api_key)
    except LLMError as e:
        return {"ok": False, "error": str(e), "latency_ms": int((time.time() - t) * 1000)}
    return {"ok": True, "models": len(models), "latency_ms": int((time.time() - t) * 1000),
            "vision_models": sum(1 for m in models if m.get("vision")),
            "embedding_models": sum(1 for m in models if m.get("embedding"))}


# ---------------- seeding / migration from env settings ----------------
def seed(db: Session) -> None:
    """First start: create connections from environment config, and map legacy provider settings to them."""
    from .. import settings_store
    from ..models import AppSetting
    s = get_settings()
    existing = list(db.scalars(select(LLMConnection)))
    if not existing:
        add = [LLMConnection(name="Mock (offline demo)", kind="mock")]
        if os.getenv("ANTHROPIC_API_KEY") or s.llm_provider == "anthropic":
            add.append(LLMConnection(name="Anthropic", kind="anthropic"))
        if os.getenv("OPENAI_API_KEY") or s.llm_provider == "openai":
            add.append(LLMConnection(name="OpenAI", kind="openai", base_url=s.openai_base_url or ""))
        if s.azure_endpoint or s.llm_provider == "azure":
            add.append(LLMConnection(name="Azure OpenAI", kind="azure", base_url=s.azure_endpoint,
                                     api_version=s.azure_api_version))
        add.append(LLMConnection(name="Ollama (local)", kind="ollama", base_url=normalize_url("ollama", s.ollama_base_url)
                                 .removesuffix("/v1") or "http://localhost:11434"))
        db.add_all(add)
        db.flush()
        existing = add
    by_kind = {}
    for c in existing:
        by_kind.setdefault(c.kind, c)

    def setdefault(key: str, value) -> None:
        row = db.get(AppSetting, key)
        if row is None or row.value in (None, ""):
            if row:
                row.value = value
            else:
                db.add(AppSetting(key=key, value=value))

    legacy = (settings_store.get("llm_provider", db) or "mock").lower()
    text_conn = by_kind.get(legacy) or by_kind.get("mock")
    if text_conn:
        setdefault("llm_connection_id", text_conn.id)
    vp = (settings_store.get("vision_provider", db) or "").lower()
    if vp and vp in by_kind:
        setdefault("vision_connection_id", by_kind[vp].id)
    ep = (settings_store.get("embedding_provider", db) or "local").lower()
    if ep != "local" and ep in by_kind:
        setdefault("embedding_connection_id", by_kind[ep].id)
    db.commit()


def get_connection(db: Session, conn_id) -> LLMConnection | None:
    try:
        return db.get(LLMConnection, int(conn_id)) if conn_id not in (None, "") else None
    except (TypeError, ValueError):
        return None
