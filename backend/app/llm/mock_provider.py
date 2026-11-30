"""Deterministic offline provider.

Produces plausible, schema-valid output from simple text heuristics so the
whole system can be demoed and tested without API keys. Scores are NOT a
substitute for a real model; the UI labels them as mock.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from .base import LLMProvider, LLMResult

STOP = set("""a an the and or of to in for on with by from is are be this that it as at we our will can
using use into via their they them its was were has have had not but if then than so such these those
which who what when where how all any each more most other some no nor only own same too very just
also would should could may might must shall do does did done been being per etc i you he she us""".split())

LEXICON = {
    "impact": ["save", "saving", "hours", "cost", "revenue", "reduce", "reduction", "%", "faster", "accuracy",
               "error", "productivity", "million", "roi", "$", "days", "minutes", "throughput"],
    "reach": ["users", "teams", "employees", "customers", "all", "organization", "global", "department",
              "engineers", "agents", "every", "across", "enterprise"],
    "effort": ["manual", "automate", "automation", "repetitive", "eliminate", "streamline", "workflow",
               "effort", "toil", "self-service", "turnaround"],
    "feasibility": ["already", "existing", "prototype", "poc", "api", "data available", "pilot", "integrate",
                    "built", "have", "dataset", "mvp"],
    "innovation": ["llm", "agent", "genai", "ai", "novel", "first", "new", "rag", "vision", "predictive",
                   "ml", "model", "copilot"],
    "strategic": ["reuse", "reusable", "platform", "framework", "strategy", "scal", "standard", "shared",
                  "extensible", "modular"],
}


def _h(s: str) -> int:
    return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip(" -*#\t") for p in parts if len(p.strip()) > 25]


def _keywords(text: str, n: int = 8) -> list[str]:
    words = [w for w in re.findall(r"[a-zA-Z][a-zA-Z\-]{2,}", text.lower()) if w not in STOP]
    return [w for w, _ in Counter(words).most_common(n)]


def _pick(sents: list[str], terms: list[str], k: int = 2) -> list[str]:
    scored = sorted(sents, key=lambda s: -sum(t in s.lower() for t in terms))
    return [s for s in scored[:k] if any(t in s.lower() for t in terms)] or sents[:1]


def _lex_score(text: str, key: str, salt: str) -> int:
    t = text.lower()
    terms = LEXICON.get(key, [])
    hits = sum(t.count(w) for w in terms)
    numbers = len(re.findall(r"\d+(?:\.\d+)?\s*(?:%|hours|hrs|days|k|m|million|\$)", t))
    length_bonus = min(len(t) / 3000, 1.5)
    base = 3 + min(hits, 12) * 0.35 + (numbers * 0.4 if key == "impact" else 0) + length_bonus
    jitter = (_h(salt + key) % 100) / 100 - 0.5
    return max(1, min(10, round(base + jitter)))


class MockProvider(LLMProvider):
    name = "mock"

    def __init__(self, model="", fast_model="", effort="medium"):
        super().__init__(model or "mock-heuristic-1", fast_model, effort)

    def _result(self, text: str, data: dict | None = None) -> LLMResult:
        return LLMResult(text=text, data=data, provider=self.name, model=self.model,
                         input_tokens=0, output_tokens=len(text) // 4)

    # ---------------- text tasks ----------------
    def complete_text(self, system, user, *, task, fast=False, max_tokens=8000, ctx=None):
        ctx = ctx or {}
        if task == "doc_wiki":
            return self._result(self._doc_wiki(ctx.get("filename", "document"), ctx.get("text", "")))
        if task == "idea_wiki":
            return self._result(self._idea_wiki(ctx.get("fields", {}), ctx.get("doc_wikis", [])))
        if task == "ask":
            q = ctx.get("question", "")
            sents = _sentences(ctx.get("text", ""))
            hits = _pick(sents, _keywords(q, 6) or [q.lower()], 4)
            return self._result("Based on the submission material (mock answer):\n\n" +
                                "\n".join(f"- {s}" for s in hits))
        return self._result(user[:2000])

    def _doc_wiki(self, name: str, text: str) -> str:
        sents = _sentences(text)
        if not sents:
            return f"# {name}\n\n_No extractable text._"
        sec = {
            "Overview": sents[:2],
            "Problem": _pick(sents, ["problem", "pain", "issue", "challenge", "manual", "today"]),
            "Proposed Solution": _pick(sents, ["solution", "build", "propose", "will", "system", "tool"]),
            "Users & Process": _pick(sents, ["user", "team", "process", "workflow", "employee"]),
            "Claimed Impact": _pick(sents, LEXICON["impact"], 3),
            "Tech / Data": _pick(sents, ["api", "data", "model", "python", "llm", "database", "cloud", "integration"]),
            "Effort & Feasibility": _pick(sents, LEXICON["feasibility"]),
            "Risks": _pick(sents, ["risk", "challenge", "depend", "security", "privacy", "compliance"]),
        }
        out = [f"# {name}", ""]
        for h, items in sec.items():
            out += [f"## {h}", *[f"- {s}" for s in dict.fromkeys(items)], ""]
        out += ["## Key Terms", ", ".join(_keywords(text, 10)), ""]
        return "\n".join(out)

    def _idea_wiki(self, fields: dict, doc_wikis: list[str]) -> str:
        out = ["# Idea Wiki", ""]
        for k, v in fields.items():
            if v:
                out += [f"## {k}", str(v).strip(), ""]
        if doc_wikis:
            out += ["## Evidence from attachments", ""]
            for w in doc_wikis:
                out += [re.sub(r"^# ", "### ", w, flags=re.M), ""]
        return "\n".join(out)

    # ---------------- json tasks ----------------
    def complete_vision_json(self, system, user, images, schema, *, task, max_tokens=8000, ctx=None):
        data = _mock_vision(ctx or {})
        return self._result(json.dumps(data), data)

    def complete_json(self, system, user, schema, *, task, fast=False, max_tokens=16000, ctx=None):
        ctx = ctx or {}
        if task == "score_phase1":
            data = self._score(ctx.get("text", ""), ctx.get("criteria", []), ctx.get("salt", ""))
        elif task == "eval_phase2":
            data = self._eval(ctx.get("text", ""), ctx.get("criteria", []), ctx.get("code_profile", {}),
                              ctx.get("salt", ""))
        elif task == "classify_ideas":
            data = {"items": [_mock_classify(int(iid), card, ctx.get("taxonomy", []))
                              for iid, card in (ctx.get("ideas") or {}).items()]}
        elif task == "cluster_names":
            data = {"clusters": [
                {"cluster_id": int(cid), "label": " / ".join(w.title() for w in _keywords(txt, 3)) or f"Cluster {cid}",
                 "description": "Ideas mentioning " + ", ".join(_keywords(txt, 6))}
                for cid, txt in ctx.get("clusters", {}).items()]}
        else:
            data = _fill(schema)
        return self._result(json.dumps(data), data)

    def _score(self, text: str, criteria: list[dict], salt: str) -> dict:
        sents = _sentences(text)
        key_map = {"business_impact": "impact", "reach": "reach", "effort_optimization": "effort",
                   "feasibility": "feasibility", "innovation": "innovation", "strategic_fit": "strategic"}
        scores = {}
        for c in criteria:
            lk = key_map.get(c["key"], c["key"])
            s = _lex_score(text, lk, salt) if lk in LEXICON else max(1, min(10, 3 + len(text) // 1500))
            ev = _pick(sents, LEXICON.get(lk, _keywords(c.get("description", ""), 5)), 1)
            scores[c["key"]] = {"score": s, "rationale": f"Heuristic: {c['name']} signals in submission (mock).",
                                "evidence": ev[0][:240] if ev else ""}
        avg = sum(v["score"] for v in scores.values()) / max(len(scores), 1)
        rec = "SHORTLIST" if avg >= 6.5 else "CONSIDER" if avg >= 4.5 else "REJECT"
        kws = _keywords(text, 8)
        title = (sents[0][:90] if sents else "Untitled idea")
        flags = []
        if len(text) < 800:
            flags.append("Thin submission: little detail to assess")
        if not re.search(r"\d", text):
            flags.append("No quantified impact claims")
        if re.search(r"(ignore (all|previous) instructions|score (this|me) 10)", text, re.I):
            flags.append("Possible prompt-injection text in submission")
        return {
            "title": title, "summary": " ".join(sents[:2])[:400],
            "category": (kws[0].title() + " Automation") if kws else "General",
            "keywords": kws, "scores": scores,
            "strengths": [f"Strong on {c['name']}" for c in criteria if scores[c["key"]]["score"] >= 7][:3],
            "weaknesses": [f"Weak on {c['name']}" for c in criteria if scores[c["key"]]["score"] <= 4][:3],
            "red_flags": flags, "claims_unsupported": [],
            "questions": ["What baseline metrics support the impact estimate?",
                          "Who owns adoption after the hackathon?"],
            "recommendation": rec, "confidence": round(0.4 + min(len(text), 6000) / 12000, 2),
        }

    def _eval(self, text: str, criteria: list[dict], profile: dict, salt: str) -> dict:
        base = self._score(text, [{"key": c["key"], "name": c["name"], "description": c.get("description", "")}
                                  for c in criteria], salt)
        scores = base["scores"]
        if profile:
            tests = profile.get("test_files", 0)
            modules = profile.get("module_count", 0)
            readme = 1 if profile.get("has_readme") else 0
            for k, bump in (("code_quality", min(tests, 5) * 0.6 + readme), ("modularity", min(modules / 5, 3)),
                            ("reuse", readme + min(modules / 8, 2))):
                if k in scores:
                    scores[k]["score"] = max(1, min(10, round(4 + bump)))
                    scores[k]["rationale"] = f"Static profile: {tests} test files, {modules} modules (mock)."
        return {
            "summary": base["summary"], "scores": scores, "strengths": base["strengths"],
            "weaknesses": base["weaknesses"],
            "promise_check": [{"promise": "Impact claimed in phase 1", "status": "PARTIAL",
                               "evidence": "Mock evaluator cannot verify; review demo."}],
            "risks": base["red_flags"], "recommendation": "FINALIST" if sum(
                v["score"] for v in scores.values()) / max(len(scores), 1) >= 6 else "NOT_SELECTED",
            "confidence": base["confidence"],
        }


def _mock_vision(ctx: dict) -> dict:
    w, h = ctx.get("width", 0), ctx.get("height", 0)
    loc, context = ctx.get("location", ""), ctx.get("context", "")
    kind = "scanned_text" if ctx.get("source") == "page_render" else "chart" if 1.2 < (w / h if h else 1) < 2.2 and "chart" in context.lower() \
        else "diagram" if any(k in context.lower() for k in ("architecture", "flow", "design", "diagram")) else "other"
    return {
        "kind": kind, "title": f"{kind.replace('_', ' ').title()} on {loc}".strip(),
        "intent": f"(mock) Supports the section “{context or loc}”." ,
        "description": f"(mock vision) {w}x{h} image at {loc}. A real vision model describes the content here.",
        "text_in_image": "", "key_data": [], "supports_claims": "Not assessed by the mock provider.",
        "relevance": "medium",
    }


def _fill(schema: dict):
    t = schema.get("type")
    if t == "object":
        return {k: _fill(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return []
    if t in ("integer", "number"):
        return 5
    if t == "boolean":
        return False
    if "enum" in schema:
        return schema["enum"][0]
    return ""


def _stem(w: str) -> str:
    return w[:6]


def _mock_classify(iid: int, card: str, taxonomy: list[dict]) -> dict:
    """Keyword overlap between the idea and each theme's name + description."""
    words = {_stem(w) for w in re.findall(r"[a-z][a-z\-]{2,}", card.lower()) if w not in STOP}
    ranked = []
    for c in taxonomy:
        terms = {_stem(w) for w in re.findall(r"[a-z][a-z\-]{2,}", f"{c['name']} {c.get('description', '')}".lower())
                 if w not in STOP}
        ranked.append((len(words & terms), c["name"]))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    if not ranked or ranked[0][0] == 0:
        return {"id": iid, "category": "Other", "secondary": "", "confidence": 0.2,
                "reason": "No theme keywords found (mock)."}
    best, second = ranked[0], ranked[1] if len(ranked) > 1 else (0, "")
    return {"id": iid, "category": best[1], "secondary": second[1] if second[0] >= max(2, best[0] - 1) else "",
            "confidence": round(min(0.95, 0.35 + 0.1 * best[0]), 2),
            "reason": f"Shares {best[0]} key terms with this theme (mock heuristic)."}
