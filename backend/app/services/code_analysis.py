"""Static source-code profiling. Submitted code is NEVER executed."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from ..config import get_settings

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "env", "__pycache__", "dist", "build", ".next", "target",
             ".idea", ".vscode", "vendor", ".mypy_cache", ".pytest_cache", "coverage", ".tox", "site-packages"}
LANG = {".py": "Python", ".ipynb": "Jupyter", ".js": "JavaScript", ".jsx": "JavaScript", ".ts": "TypeScript",
        ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".go": "Go", ".rs": "Rust", ".cs": "C#",
        ".cpp": "C++", ".cc": "C++", ".c": "C", ".h": "C/C++ header", ".rb": "Ruby", ".php": "PHP",
        ".scala": "Scala", ".swift": "Swift", ".sql": "SQL", ".sh": "Shell", ".r": "R", ".m": "MATLAB",
        ".html": "HTML", ".css": "CSS", ".scss": "CSS", ".vue": "Vue", ".svelte": "Svelte"}
MANIFESTS = {"requirements.txt", "pyproject.toml", "setup.py", "Pipfile", "package.json", "pom.xml",
             "build.gradle", "go.mod", "Cargo.toml", "Gemfile", "composer.json", "environment.yml"}
SECRET_PATTERNS = [
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("API key literal", re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]")),
    ("Anthropic/OpenAI key", re.compile(r"sk-(?:ant-)?[A-Za-z0-9_\-]{20,}")),
]
BRANCH_RE = re.compile(r"\b(if|elif|else if|for|while|case|catch|except|&&|\|\||\?)\b")
FUNC_RE = re.compile(r"^\s*(def |async def |function |public |private |protected |func |fn )|=>\s*\{", re.M)
ENTRY_NAMES = ("main.py", "app.py", "server.py", "manage.py", "index.ts", "index.js", "main.ts", "main.go",
               "App.tsx", "App.jsx", "Main.java", "program.cs", "cli.py", "__main__.py")


class RepoError(Exception):
    pass


def _dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())


def _safe_extract_zip(zpath: Path, dest: Path, cap: int) -> None:
    with zipfile.ZipFile(zpath) as z:
        total = sum(i.file_size for i in z.infolist())
        if total > cap:
            raise RepoError(f"Archive expands to {total // 1_000_000} MB, over the limit")
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            if dest.resolve() not in target.parents and target != dest.resolve():
                raise RepoError(f"Unsafe path in archive: {info.filename}")
        z.extractall(dest)


def _safe_extract_tar(tpath: Path, dest: Path, cap: int) -> None:
    with tarfile.open(tpath) as t:
        members = t.getmembers()
        if sum(m.size for m in members) > cap:
            raise RepoError("Archive too large")
        t.extractall(dest, filter="data")


def _git(args: list[str], source: str, extra: list[str], timeout: int, what: str) -> subprocess.CompletedProcess:
    """Run git on a repository URL, with the GitHub token (if any) passed as a header scoped to the GitHub host."""
    from . import github
    if not shutil.which("git"):
        raise RepoError("git is not installed on the server")
    source, auth_env = github.git_source_and_env(source)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", **auth_env}
    try:
        return subprocess.run(["git", *args, source, *extra], check=True, timeout=timeout, capture_output=True, env=env)
    except subprocess.CalledProcessError as e:
        err = e.stderr.decode(errors="replace").strip()[-400:]
        if github.is_github_url(source) and re.search(r"could not read Username|Authentication failed|not found|403|401", err, re.I):
            err += (" (Is the repository private? The saved GitHub token can't read it; check it in Admin > Settings > GitHub.)"
                    if auth_env else " (Is the repository private? Add a GitHub token in Admin > Settings > GitHub.)")
        raise RepoError(f"{what} failed: {err}") from e
    except subprocess.TimeoutExpired as e:
        raise RepoError(f"{what} timed out") from e


def check_repo(source: str) -> None:
    """Check a repository link can be read (no download): git ls-remote, with the GitHub token for GitHub links."""
    _git(["ls-remote", "--quiet"], source, ["HEAD"], 60, "Repository check")


def acquire(source: str, stored_path: str, dest: Path) -> Path:
    """Materialise source code into `dest`. source may be a git URL, archive or local dir under roots."""
    cap = get_settings().max_repo_mb * 1024 * 1024
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if stored_path and Path(stored_path).is_file():
        p = Path(stored_path)
        if zipfile.is_zipfile(p):
            _safe_extract_zip(p, dest, cap)
        elif tarfile.is_tarfile(p):
            _safe_extract_tar(p, dest, cap)
        else:
            raise RepoError(f"{p.name} is not a zip/tar archive")
        return dest
    if re.match(r"^(https?://|git@|ssh://)", source):
        _git(["clone", "--depth", "1", "--single-branch", "--no-tags"], source, [str(dest)], 300, "git clone")
        if _dir_size(dest) > cap:
            shutil.rmtree(dest, ignore_errors=True)
            raise RepoError("Repository exceeds size limit")
        return dest
    from .attachments import FetchError, resolve_local
    local = Path(source).expanduser()
    if local.is_dir():
        roots = get_settings().attachment_root_list
        rp = local.resolve()
        if not any(rp == r or r in rp.parents for r in roots):
            raise RepoError("Local source directory is outside allowed attachment roots")
        shutil.copytree(rp, dest, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*SKIP_DIRS))
        return dest
    try:
        f = resolve_local(source)
    except FetchError as e:
        raise RepoError(str(e)) from e
    return acquire(source, str(f), dest)


def _iter_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            p = Path(dirpath) / fn
            if not p.is_symlink():
                yield p


def profile(root: Path) -> dict:
    langs: Counter = Counter()
    files_by_lang: Counter = Counter()
    code_files: list[tuple[Path, int, int, int]] = []  # path, loc, branches, funcs
    tests, todos, total_loc = 0, 0, 0
    secrets: list[dict] = []
    manifests, ci, docker, license_file, readme = [], False, False, "", None
    modules: set[str] = set()
    imports: dict[str, int] = defaultdict(int)
    for p in _iter_files(root):
        rel = p.relative_to(root).as_posix()
        name = p.name
        if name in MANIFESTS:
            manifests.append(rel)
        if name.lower().startswith("readme") and (readme is None or rel.count("/") < readme.count("/")):
            readme = rel
        if name.lower().startswith(("license", "licence")):
            license_file = rel
        if name in ("Dockerfile", "docker-compose.yml", "compose.yaml"):
            docker = True
        if rel.startswith((".github/workflows", ".gitlab-ci", "azure-pipelines", "Jenkinsfile")):
            ci = True
        ext = p.suffix.lower()
        if ext not in LANG:
            continue
        try:
            if p.stat().st_size > 1_500_000:
                continue
            text = p.read_text(errors="replace")
        except OSError:
            continue
        loc = sum(1 for line in text.splitlines() if line.strip())
        total_loc += loc
        langs[LANG[ext]] += loc
        files_by_lang[LANG[ext]] += 1
        is_test = bool(re.search(r"(^|/)(tests?|__tests__|spec)(/|$)|(_test|\.test|\.spec|^test_)", rel))
        tests += is_test
        todos += len(re.findall(r"\b(TODO|FIXME|HACK)\b", text))
        code_files.append((p, loc, len(BRANCH_RE.findall(text)), len(FUNC_RE.findall(text))))
        modules.add(str(Path(rel).parent))
        for m in re.findall(r"^\s*(?:from\s+(\.\S*|\w+)|import\s+(\w+)|.*require\(['\"](\.[^'\"]+))", text, re.M)[:200]:
            target = next((x for x in m if x), "")
            imports["internal" if target.startswith(".") else "external"] += 1
        for label, rx in SECRET_PATTERNS:
            if rx.search(text):
                secrets.append({"file": rel, "type": label})
    biggest = sorted(code_files, key=lambda x: -x[1])[:8]
    hotspots = sorted(code_files, key=lambda x: -(x[2] / max(x[3], 1)))[:5]
    n_code = len(code_files)
    return {
        "files": n_code,
        "loc": total_loc,
        "languages": dict(langs.most_common()),
        "files_by_language": dict(files_by_lang),
        "module_count": len(modules),
        "test_files": tests,
        "test_ratio": round(tests / n_code, 2) if n_code else 0,
        "has_readme": bool(readme),
        "readme": readme or "",
        "manifests": manifests,
        "has_ci": ci,
        "has_docker": docker,
        "license": license_file,
        "todo_count": todos,
        "avg_file_loc": round(total_loc / n_code) if n_code else 0,
        "largest_files": [{"file": p.relative_to(root).as_posix(), "loc": loc} for p, loc, _, _ in biggest],
        "complexity_hotspots": [{"file": p.relative_to(root).as_posix(), "branches": b, "functions": f}
                                for p, _, b, f in hotspots],
        "imports": dict(imports),
        "secrets_found": secrets[:20],
    }


def sample_files(root: Path, prof: dict, budget_chars: int = 60_000) -> str:
    """Pick the most informative files for the LLM: README, entry points, largest modules, one test."""
    picks: list[str] = []
    if prof.get("readme"):
        picks.append(prof["readme"])
    for p in _iter_files(root):
        if p.name in ENTRY_NAMES:
            picks.append(p.relative_to(root).as_posix())
    picks += [f["file"] for f in prof.get("largest_files", [])[:4]]
    for p in _iter_files(root):
        rel = p.relative_to(root).as_posix()
        if p.suffix.lower() in LANG and re.search(r"(test|spec)", rel):
            picks.append(rel)
            break
    out, used = [], 0
    for rel in dict.fromkeys(picks):
        try:
            text = (root / rel).read_text(errors="replace")
        except OSError:
            continue
        per_file = min(12_000, budget_chars - used)
        if per_file <= 500:
            break
        snippet = text[:per_file]
        out.append(f"### {rel}\n```\n{snippet}\n```" + ("\n_(truncated)_" if len(text) > per_file else ""))
        used += len(snippet)
    return "\n\n".join(out) or "_No source files available._"


def tree(root: Path, max_lines: int = 120) -> str:
    lines = []
    for p in sorted(_iter_files(root)):
        lines.append(p.relative_to(root).as_posix())
        if len(lines) >= max_lines:
            lines.append("...")
            break
    return "\n".join(lines)
