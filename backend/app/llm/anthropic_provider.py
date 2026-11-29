from __future__ import annotations

import json

import anthropic

from .base import LLMError, LLMProvider, LLMResult, parse_json_loose

# Models that accept output_config.effort (Haiku 4.5 / Sonnet 4.5 and older do not).
_NO_EFFORT_PREFIXES = ("claude-haiku-4", "claude-sonnet-4-5", "claude-3", "claude-opus-4-1", "claude-opus-4-0")
# Models with server-side refusal fallbacks ("default" routing).
_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str = "", fast_model: str = "", effort: str = "medium", *,
                 base_url: str = "", api_key: str = ""):
        super().__init__(model or "claude-opus-5-5", fast_model, effort)
        kw: dict = {"max_retries": 4, "timeout": 600}
        if base_url:
            kw["base_url"] = base_url  # e.g. a corporate gateway / LiteLLM's Anthropic-compatible route
        if api_key:
            kw["api_key"] = api_key    # otherwise the SDK resolves ANTHROPIC_API_KEY / `ant auth login`
        self.client = anthropic.Anthropic(**kw)
        self.base_url = base_url

    def _request(self, system: str, user: str | list, model: str, max_tokens: int,
                 schema: dict | None) -> LLMResult:
        output_config: dict = {}
        if self.effort and not model.startswith(_NO_EFFORT_PREFIXES):
            output_config["effort"] = self.effort
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        kwargs: dict = dict(model=model, max_tokens=max_tokens, system=system,
                            messages=[{"role": "user", "content": user}])
        if output_config:
            kwargs["output_config"] = output_config
        try:
            if model in _FALLBACK_MODELS:
                with self.client.beta.messages.stream(
                        betas=[_FALLBACK_BETA], fallbacks="default", **kwargs) as stream:
                    msg = stream.get_final_message()
            else:
                with self.client.messages.stream(**kwargs) as stream:
                    msg = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            raise LLMError("Anthropic authentication failed: set ANTHROPIC_API_KEY") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"Unknown Anthropic model '{model}'") from e
        except anthropic.BadRequestError as e:
            raise LLMError(f"Anthropic rejected the request: {e.message}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Anthropic rate limit hit after retries") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Anthropic API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"Cannot reach Anthropic API: {e}") from e

        if msg.stop_reason == "refusal":
            raise LLMError("Model declined to process this content (refusal)")
        if msg.stop_reason == "max_tokens":
            raise LLMError(f"Output truncated at max_tokens={max_tokens}")
        text = "".join(b.text for b in msg.content if b.type == "text")
        return LLMResult(text=text, provider=self.name, model=msg.model,
                         input_tokens=msg.usage.input_tokens or 0,
                         output_tokens=msg.usage.output_tokens or 0)

    def complete_text(self, system, user, *, task, fast=False, max_tokens=8000, ctx=None):
        return self._request(system, user, self.pick(fast), max_tokens, None)

    def complete_json(self, system, user, schema, *, task, fast=False, max_tokens=16000, ctx=None):
        res = self._request(system, user, self.pick(fast), max_tokens, schema)
        try:
            res.data = json.loads(res.text)
        except json.JSONDecodeError:
            res.data = parse_json_loose(res.text)
        return res

    def complete_vision_json(self, system, user, images, schema, *, task, max_tokens=8000, ctx=None):
        import base64
        content: list = [{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                       "data": base64.standard_b64encode(data).decode()}}
                         for data, mime in images]
        content.append({"type": "text", "text": user})
        res = self._request(system, content, self.model, max_tokens, schema)
        try:
            res.data = json.loads(res.text)
        except json.JSONDecodeError:
            res.data = parse_json_loose(res.text)
        return res
