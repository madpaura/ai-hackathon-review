from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    data: dict | None = None
    provider: str = ""
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    extra: dict = field(default_factory=dict)


def parse_json_loose(text: str) -> dict:
    """Parse JSON that may be wrapped in prose or ``` fences."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        try:
            return json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise LLMError(f"Model returned invalid JSON: {e}") from e
    raise LLMError("Model returned no JSON object")


class LLMProvider:
    """Interface every provider implements.

    `task` names the job (doc_wiki, score_phase1, ...) so the mock provider can
    respond sensibly and usage can be attributed.
    """
    name = "base"

    def __init__(self, model: str, fast_model: str = "", effort: str = "medium"):
        self.model = model
        self.fast_model = fast_model or model
        self.effort = effort

    def pick(self, fast: bool) -> str:
        return self.fast_model if fast else self.model

    def complete_text(self, system: str, user: str, *, task: str, fast: bool = False,
                      max_tokens: int = 8000, ctx: dict | None = None) -> LLMResult:
        raise NotImplementedError

    def complete_json(self, system: str, user: str, schema: dict, *, task: str,
                      fast: bool = False, max_tokens: int = 16000, ctx: dict | None = None) -> LLMResult:
        raise NotImplementedError

    def complete_vision_json(self, system: str, user: str, images: list[tuple[bytes, str]], schema: dict, *,
                             task: str, max_tokens: int = 8000, ctx: dict | None = None) -> LLMResult:
        raise NotImplementedError(f"{self.name} provider does not support images")

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError(f"{self.name} has no embeddings endpoint")
