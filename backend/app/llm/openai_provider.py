"""OpenAI, Azure OpenAI and any OpenAI-compatible endpoint (Ollama, vLLM, LM Studio)."""
from __future__ import annotations

import os

import openai

from .base import LLMError, LLMProvider, LLMResult, parse_json_loose


def _strictify(schema: dict) -> dict:
    """OpenAI strict mode needs additionalProperties=false and all keys required."""
    if isinstance(schema, dict):
        out = {k: _strictify(v) for k, v in schema.items()}
        if out.get("type") == "object" and "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out["properties"].keys())
        return out
    if isinstance(schema, list):
        return [_strictify(s) for s in schema]
    return schema


# Endpoints that rejected json_schema response_format (remembered per process) -> use json_object.
_NO_SCHEMA: set[tuple[str, str]] = set()


def _schema_unsupported(e: Exception) -> bool:
    msg = str(e).lower()
    return any(k in msg for k in ("response_format", "json_schema", "structured output", "not supported", "unsupported"))


class OpenAIProvider(LLMProvider):
    name = "openai"
    default_model = "gpt-4.1"

    def __init__(self, model="", fast_model="", effort="medium", *, client=None, base_url: str = "",
                 api_key: str = "", json_mode: str = "auto", embedding_model: str = "", strict_schema: bool | None = None):
        super().__init__(model or self.default_model, fast_model, effort)
        self.base_url = base_url
        self.client = client or openai.OpenAI(
            base_url=base_url or os.getenv("HRS_OPENAI_BASE_URL") or None,
            api_key=api_key or os.getenv("OPENAI_API_KEY") or "sk-no-key-required", max_retries=3)
        if strict_schema is False:
            json_mode = "json_object"
        self.json_mode = json_mode or "auto"
        self.embedding_model = embedding_model or "text-embedding-3-small"

    @property
    def strict_schema(self) -> bool:
        return self.json_mode != "json_object"

    def _use_schema(self, model: str) -> bool:
        return self.json_mode == "json_schema" or (self.json_mode == "auto" and (self.base_url, model) not in _NO_SCHEMA)

    def _chat(self, system, user, model, max_tokens, response_format=None) -> LLMResult:
        kwargs = dict(model=model, max_tokens=max_tokens,
                      messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        if response_format:
            kwargs["response_format"] = response_format
        try:
            r = self.client.chat.completions.create(**kwargs)
        except openai.AuthenticationError as e:
            raise LLMError(f"{self.name} authentication failed: check API key") from e
        except openai.NotFoundError as e:
            raise LLMError(f"{self.name}: unknown model/deployment '{model}'") from e
        except openai.BadRequestError as e:
            raise LLMError(f"{self.name} rejected the request: {e}") from e
        except openai.APIError as e:
            raise LLMError(f"{self.name} API error: {e}") from e
        choice = r.choices[0]
        if choice.finish_reason == "length":
            raise LLMError(f"Output truncated at max_tokens={max_tokens}")
        usage = r.usage
        return LLMResult(text=choice.message.content or "", provider=self.name, model=r.model or model,
                         input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                         output_tokens=getattr(usage, "completion_tokens", 0) or 0)

    def complete_text(self, system, user, *, task, fast=False, max_tokens=8000, ctx=None):
        return self._chat(system, user, self.pick(fast), max_tokens)

    def _json_call(self, system, content, schema, task, model, max_tokens) -> LLMResult:
        def as_object(c):
            hint = f"\n\nRespond with ONLY a single JSON object matching this JSON schema:\n{schema}"
            if isinstance(c, list):
                return [{**c[0], "text": c[0]["text"] + hint}, *c[1:]]
            return c + hint
        if self._use_schema(model):
            rf = {"type": "json_schema", "json_schema": {"name": task, "schema": _strictify(schema), "strict": True}}
            try:
                res = self._chat(system, content, model, max_tokens, rf)
                res.data = parse_json_loose(res.text)
                return res
            except LLMError as e:
                if self.json_mode == "json_schema" or not _schema_unsupported(e):
                    raise
                _NO_SCHEMA.add((self.base_url, model))  # gateway/model can't do strict schemas: fall back
        try:
            res = self._chat(system, as_object(content), model, max_tokens, {"type": "json_object"})
        except LLMError as e:
            if not _schema_unsupported(e):
                raise
            res = self._chat(system, as_object(content), model, max_tokens, None)  # plain prompt-only JSON
        res.data = parse_json_loose(res.text)
        return res

    def complete_json(self, system, user, schema, *, task, fast=False, max_tokens=16000, ctx=None):
        return self._json_call(system, user, schema, task, self.pick(fast), max_tokens)

    def complete_vision_json(self, system, user, images, schema, *, task, max_tokens=8000, ctx=None):
        import base64
        parts: list = [{"type": "text", "text": user}]
        parts += [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                  for data, mime in images]
        return self._json_call(system, parts, schema, task, self.model, max_tokens)

    def embed(self, texts):
        try:
            r = self.client.embeddings.create(model=self.embedding_model, input=[t[:8000] for t in texts])
        except openai.APIError as e:
            raise LLMError(f"{self.name} embeddings error: {e}") from e
        return [d.embedding for d in r.data]


class AzureOpenAIProvider(OpenAIProvider):
    name = "azure"

    def __init__(self, model="", fast_model="", effort="medium", *, endpoint="", api_version="", api_key="",
                 json_mode="auto", embedding_model=""):
        client = openai.AzureOpenAI(
            azure_endpoint=endpoint or os.getenv("AZURE_OPENAI_ENDPOINT", ""),
            api_version=api_version or os.getenv("OPENAI_API_VERSION", "2024-10-21"),
            api_key=api_key or os.getenv("AZURE_OPENAI_API_KEY") or None,
            max_retries=4,
        )
        # For Azure, `model` is the deployment name.
        super().__init__(model, fast_model, effort, client=client, base_url=endpoint, json_mode=json_mode,
                         embedding_model=embedding_model)


def ollama_root(url: str) -> str:
    url = (url or "http://localhost:11434").rstrip("/")
    return url[:-3] if url.endswith("/v1") else url


class OllamaProvider(OpenAIProvider):
    name = "ollama"
    default_model = "llama3.1"

    def __init__(self, model="", fast_model="", effort="medium", *, base_url="", api_key="", json_mode="auto",
                 embedding_model=""):
        root = ollama_root(base_url)
        client = openai.OpenAI(base_url=root + "/v1", api_key=api_key or os.getenv("OLLAMA_API_KEY", "ollama"),
                               max_retries=2, timeout=600)
        super().__init__(model, fast_model, effort, client=client, base_url=root, json_mode=json_mode,
                         embedding_model=embedding_model or "nomic-embed-text")
