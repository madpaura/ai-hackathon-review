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


class OpenAIProvider(LLMProvider):
    name = "openai"
    default_model = "gpt-4.1"

    def __init__(self, model="", fast_model="", effort="medium", *, client=None,
                 strict_schema: bool = True, embedding_model: str = ""):
        super().__init__(model or self.default_model, fast_model, effort)
        self.client = client or openai.OpenAI(base_url=os.getenv("HRS_OPENAI_BASE_URL") or None, max_retries=4)
        self.strict_schema = strict_schema
        self.embedding_model = embedding_model or "text-embedding-3-small"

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

    def complete_json(self, system, user, schema, *, task, fast=False, max_tokens=16000, ctx=None):
        if self.strict_schema:
            rf = {"type": "json_schema", "json_schema": {"name": task, "schema": _strictify(schema), "strict": True}}
        else:
            rf = {"type": "json_object"}
            user = f"{user}\n\nRespond with a single JSON object matching this JSON schema:\n{schema}"
        res = self._chat(system, user, self.pick(fast), max_tokens, rf)
        res.data = parse_json_loose(res.text)
        return res

    def complete_vision_json(self, system, user, images, schema, *, task, max_tokens=8000, ctx=None):
        import base64
        parts: list = [{"type": "text", "text": user}]
        parts += [{"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}}
                  for data, mime in images]
        if self.strict_schema:
            rf = {"type": "json_schema", "json_schema": {"name": task, "schema": _strictify(schema), "strict": True}}
        else:
            rf = {"type": "json_object"}
            parts[0]["text"] += f"\n\nRespond with a single JSON object matching this JSON schema:\n{schema}"
        res = self._chat(system, parts, self.model, max_tokens, rf)
        res.data = parse_json_loose(res.text)
        return res

    def embed(self, texts):
        try:
            r = self.client.embeddings.create(model=self.embedding_model, input=[t[:30000] for t in texts])
        except openai.APIError as e:
            raise LLMError(f"{self.name} embeddings error: {e}") from e
        return [d.embedding for d in r.data]


class AzureOpenAIProvider(OpenAIProvider):
    name = "azure"

    def __init__(self, model="", fast_model="", effort="medium", *, endpoint="", api_version="", embedding_model=""):
        client = openai.AzureOpenAI(
            azure_endpoint=endpoint or os.getenv("AZURE_OPENAI_ENDPOINT", ""),
            api_version=api_version or os.getenv("OPENAI_API_VERSION", "2024-10-21"),
            max_retries=4,
        )
        # For Azure, `model` is the deployment name.
        super().__init__(model, fast_model, effort, client=client, embedding_model=embedding_model)


class OllamaProvider(OpenAIProvider):
    name = "ollama"
    default_model = "llama3.1"

    def __init__(self, model="", fast_model="", effort="medium", *, base_url="", embedding_model=""):
        client = openai.OpenAI(base_url=base_url or "http://localhost:11434/v1",
                               api_key=os.getenv("OLLAMA_API_KEY", "ollama"), max_retries=2)
        super().__init__(model, fast_model, effort, client=client, strict_schema=False,
                         embedding_model=embedding_model or "nomic-embed-text")
