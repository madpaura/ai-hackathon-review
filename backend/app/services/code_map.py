"""Deeper static reading of a submitted repository (never executed): symbol outline, AI usage, dependencies,
git history, mock/stub signals, chunking for citations and fingerprints for cross-team similarity."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

from .code_analysis import LANG, _iter_files

MAX_FILE = 400_000
SYMBOL_RE = {
    "py": re.compile(r"^(\s*)(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)", re.M),
    "js": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(function|class)\s+([A-Za-z_$][\w$]*)"
                     r"|^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?\(?[^=]*=>", re.M),
    "java": re.compile(r"^\s*(?:public|private|protected)?\s*(?:static\s+)?(?:final\s+)?(class|interface|enum|"
                       r"[\w<>\[\]]+)\s+([A-Za-z_]\w*)\s*(?:\(|\{|extends|implements)", re.M),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)|^type\s+([A-Za-z_]\w*)\s+struct", re.M),
}
EXT_KIND = {".py": "py", ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js", ".vue": "js", ".svelte": "js",
            ".java": "java", ".kt": "java", ".cs": "java", ".scala": "java", ".go": "go"}
# library -> what it means; matched against imports / requires / dependency names
AI_LIBS = {
    "openai": "OpenAI API", "anthropic": "Anthropic API", "langchain": "LangChain", "llama_index": "LlamaIndex",
    "llamaindex": "LlamaIndex", "transformers": "Hugging Face Transformers", "sentence_transformers": "Sentence embeddings",
    "torch": "PyTorch", "tensorflow": "TensorFlow", "keras": "Keras", "sklearn": "scikit-learn",
    "scikit-learn": "scikit-learn", "xgboost": "XGBoost", "lightgbm": "LightGBM", "ollama": "Ollama",
    "vllm": "vLLM", "chromadb": "Chroma vector DB", "faiss": "FAISS", "pinecone": "Pinecone", "qdrant_client": "Qdrant",
    "weaviate": "Weaviate", "google.generativeai": "Gemini API", "google-genai": "Gemini API", "boto3": "AWS SDK (Bedrock?)",
    "azure.ai": "Azure AI", "@azure/openai": "Azure OpenAI", "spacy": "spaCy", "nltk": "NLTK", "cv2": "OpenCV",
    "opencv-python": "OpenCV", "ultralytics": "YOLO", "whisper": "Whisper", "crewai": "CrewAI", "autogen": "AutoGen",
    "@langchain": "LangChain", "ai": "Vercel AI SDK", "@anthropic-ai/sdk": "Anthropic API", "dspy": "DSPy",
}
MOCK_HINTS = re.compile(r"(?i)\b(mock|dummy|fake|stub|hard[- ]?coded|placeholder|lorem ipsum|todo:? implement|"
                        r"not implemented|return\s+\[\]\s*#|sleep\(\d+\)\s*#?\s*simulat\w*|simulat\w+)\b")
IMPORT_RE = re.compile(r"^\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+))|require\(['\"]([^'\"]+)['\"]\)|"
                       r"^\s*import\s+(?:[^'\"]+\s+from\s+)?['\"]([^'\"]+)['\"]", re.M)


def _read(p: Path) -> str:
    try:
        if p.stat().st_size > MAX_FILE:
            return ""
        return p.read_text(errors="replace")
    except OSError:
        return ""


def symbols(text: str, ext: str) -> list[dict]:
    kind = EXT_KIND.get(ext)
    if not kind:
        return []
    out = []
    rx = SYMBOL_RE[kind]
    for m in rx.finditer(text):
        line = text.count("\n", 0, m.start()) + 1
        if kind == "py":
            if len(m.group(1)) > 4:  # nested deeper than one level: skip
                continue
            out.append({"name": m.group(3), "kind": m.group(2), "line": line})
        elif kind == "js":
            name = m.group(2) or m.group(3)
            if name:
                out.append({"name": name, "kind": m.group(1) or "function", "line": line})
        elif kind == "go":
            out.append({"name": m.group(1) or m.group(2), "kind": "func" if m.group(1) else "struct", "line": line})
        else:
            if m.group(2) not in ("if", "for", "while", "switch", "return", "new", "catch"):
                out.append({"name": m.group(2), "kind": m.group(1) if m.group(1) in ("class", "interface", "enum")
                            else "method", "line": line})
    return out[:60]


def imports(text: str) -> list[str]:
    out = []
    for m in IMPORT_RE.finditer(text):
        name = next((g for g in m.groups() if g), "")
        if name and not name.startswith("."):
            out.append(name)
    return out


def _ai_label(name: str) -> str | None:
    n = name.lower()
    for lib, label in AI_LIBS.items():
        if n == lib or n.startswith(lib + ".") or n.startswith(lib + "/") or (lib.startswith("@") and n.startswith(lib)):
            return label
    return None


def dependencies(root: Path) -> dict[str, list[str]]:
    deps: dict[str, list[str]] = {}
    for p in _iter_files(root):
        rel = p.relative_to(root).as_posix()
        if p.name == "requirements.txt":
            deps[rel] = [re.split(r"[<>=!~\[; ]", line.strip())[0] for line in _read(p).splitlines()
                         if line.strip() and not line.strip().startswith(("#", "-"))][:100]
        elif p.name == "package.json":
            try:
                j = json.loads(_read(p) or "{}")
                deps[rel] = sorted({*j.get("dependencies", {}), *j.get("devDependencies", {})})[:100]
            except (json.JSONDecodeError, AttributeError):
                pass
        elif p.name == "pyproject.toml":
            deps[rel] = re.findall(r'^\s*"([A-Za-z0-9_.\-]+)', _read(p), re.M)[:100]
        elif p.name == "go.mod":
            deps[rel] = re.findall(r"^\s*([\w.\-/]+)\s+v[\d.]+", _read(p), re.M)[:100]
        elif p.name == "pom.xml":
            deps[rel] = re.findall(r"<artifactId>([^<]+)</artifactId>", _read(p))[:100]
    return deps


def outline(root: Path) -> dict:
    """Per source file: lines, symbols, imports; plus AI usage and mock/stub signals across the repo."""
    files = []
    ai_use: dict[str, set[str]] = {}
    mock_hits: list[dict] = []
    for p in _iter_files(root):
        ext = p.suffix.lower()
        if ext not in LANG or ext in (".html", ".css", ".scss"):
            continue
        text = _read(p)
        if not text:
            continue
        rel = p.relative_to(root).as_posix()
        imps = imports(text)
        for name in imps:
            label = _ai_label(name)
            if label:
                ai_use.setdefault(label, set()).add(rel)
        hits = [(text.count("\n", 0, m.start()) + 1, m.group(0)) for m in MOCK_HINTS.finditer(text)]
        is_test = bool(re.search(r"(^|/)(tests?|__tests__|spec)(/|$)|(_test|\.test|\.spec|^test_)", rel))
        if hits and not is_test:
            mock_hits.append({"file": rel, "count": len(hits), "lines": [h[0] for h in hits[:5]],
                              "words": sorted({h[1].lower() for h in hits})[:5]})
        files.append({"path": rel, "lines": text.count("\n") + 1, "symbols": symbols(text, ext),
                      "imports": sorted(set(imps))[:30], "test": is_test})
    for rel, names in dependencies(root).items():
        for n in names:
            label = _ai_label(n)
            if label:
                ai_use.setdefault(label, set()).add(rel)
    files.sort(key=lambda f: f["path"])
    return {"files": files[:2000], "ai_usage": {k: sorted(v)[:20] for k, v in sorted(ai_use.items())},
            "dependencies": dependencies(root), "mock_signals": sorted(mock_hits, key=lambda m: -m["count"])[:30]}


def outline_text(ol: dict, max_chars: int = 40_000) -> str:
    """Compact tree with symbols, for the model to choose what to read."""
    lines = []
    for f in ol["files"]:
        syms = ", ".join(s["name"] for s in f["symbols"][:12])
        lines.append(f"{f['path']} ({f['lines']} lines){' [test]' if f['test'] else ''}{': ' + syms if syms else ''}")
    out = "\n".join(lines)
    return out[:max_chars] + ("\n…" if len(out) > max_chars else "")


# ---------------- git ----------------
def git_history(root: Path) -> dict:
    """Commit count, authors, first/last dates. Safe options: no hooks, no fsmonitor, no pager, read-only."""
    found = [d.parent for d in [root / ".git", *root.glob("*/.git"), *root.glob("*/*/.git")] if d.is_dir()]
    if not found:
        return {"available": False, "reason": "no .git folder in the submission"}
    root = found[0]
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "HOME": str(root)}
    cmd = ["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null", "-c", f"safe.directory={root}",
           "--no-pager", "-C", str(root), "log", "--no-color", "--format=%H|%aI|%an", "-n", "5000"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=60, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"available": False, "reason": f"git failed: {e}"}
    if r.returncode != 0:
        return {"available": False, "reason": r.stderr.decode(errors="replace")[-200:]}
    rows = [line.split("|", 2) for line in r.stdout.decode(errors="replace").splitlines() if line.count("|") >= 2]
    if not rows:
        return {"available": False, "reason": "no commits"}
    dates = sorted(datetime.fromisoformat(d) for _, d, _ in rows)
    shallow = (root / ".git" / "shallow").exists()
    authors = Counter(a for _, _, a in rows)
    return {"available": True, "commits": len(rows), "shallow": shallow, "authors": len(authors),
            "top_authors": [{"name": a, "commits": n} for a, n in authors.most_common(5)],
            "first": dates[0].isoformat(), "last": dates[-1].isoformat(),
            "active_days": len({d.date() for d in dates})}


# ---------------- chunking for citations ----------------
def chunk_file(rel: str, text: str, syms: list[dict], max_lines: int = 80) -> list[dict]:
    """Split at top-level symbols where possible, else every max_lines. [{path, start, end, text}]"""
    lines = text.split("\n")
    n = len(lines)
    cuts = sorted({1, *[s["line"] for s in syms if s["kind"] in ("class", "def", "function", "func", "struct", "method")]})
    bounds: list[tuple[int, int]] = []
    for k, start in enumerate(cuts):
        end = (cuts[k + 1] - 1) if k + 1 < len(cuts) else n
        while end - start + 1 > max_lines:
            bounds.append((start, start + max_lines - 1))
            start += max_lines
        if end >= start:
            bounds.append((start, end))
    merged: list[list[int]] = []
    for a, b in bounds:  # glue tiny pieces together
        if merged and (b - merged[-1][0] + 1) <= max_lines and (merged[-1][1] - merged[-1][0]) < 15:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [{"path": rel, "start": a, "end": b, "text": "\n".join(lines[a - 1:b])} for a, b in merged
            if "\n".join(lines[a - 1:b]).strip()]


# ---------------- fingerprints (cross-team similarity) ----------------
def _norm_line(line: str) -> str:
    line = re.sub(r"(#|//).*$", "", line)
    return re.sub(r"\s+", "", line)


def fingerprints(root: Path, k: int = 6, max_prints: int = 20_000) -> dict:
    """Hashes of normalised k-line windows of source files (comments/whitespace ignored), plus whole-file hashes."""
    prints: set[str] = set()
    files: dict[str, str] = {}
    for p in _iter_files(root):
        if p.suffix.lower() not in LANG or p.suffix.lower() in (".html", ".css", ".scss"):
            continue
        lines = [x for x in (_norm_line(line) for line in _read(p).splitlines()) if len(x) > 3]
        if len(lines) < k:
            continue
        files[p.relative_to(root).as_posix()] = hashlib.sha1("\n".join(lines).encode()).hexdigest()[:16]
        for i in range(0, len(lines) - k + 1):
            prints.add(hashlib.sha1("\n".join(lines[i:i + k]).encode()).hexdigest()[:12])
            if len(prints) >= max_prints:
                break
    return {"shingles": sorted(prints), "files": files}
