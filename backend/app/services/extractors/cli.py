"""CLI extractors: MinerU and any custom command that writes markdown (+ images) to a folder.

Templates use {input} and {output_dir}; they are split with shlex and run WITHOUT a shell.
"""
from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import BackendUnavailable, ExtractError, ExtractResult, harvest_markdown_images

MINERU_SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg", ".docx", ".pptx", ".xlsx"}


def command_available(template: str) -> tuple[bool, str]:
    if not template.strip():
        return False, "command not configured"
    exe = shlex.split(template)[0]
    path = shutil.which(exe)
    return (True, path) if path else (False, f"'{exe}' not found on PATH")


def run_command(path: Path, template: str, name: str, timeout: int = 900) -> ExtractResult:
    ok, why = command_available(template)
    if not ok:
        raise BackendUnavailable(f"{name}: {why}")
    with tempfile.TemporaryDirectory(prefix=f"{name}-") as out:
        args = [a.replace("{input}", str(path)).replace("{output_dir}", out) for a in shlex.split(template)]
        try:
            proc = subprocess.run(args, capture_output=True, timeout=timeout, cwd=out)
        except subprocess.TimeoutExpired as e:
            raise ExtractError(f"{name} timed out after {timeout}s") from e
        if proc.returncode != 0:
            raise ExtractError(f"{name} exited {proc.returncode}: {proc.stderr.decode(errors='replace')[-500:]}")
        mds = sorted(Path(out).rglob("*.md"), key=lambda p: p.stat().st_size, reverse=True)
        res = ExtractResult(markdown="", extractor=name)
        if mds:
            md_path = mds[0]
            res.markdown = harvest_markdown_images(md_path.read_text(errors="replace"), res, base_dir=md_path.parent)
        else:
            stdout = proc.stdout.decode(errors="replace")
            if not stdout.strip():
                raise ExtractError(f"{name} produced no markdown file and no output")
            res.markdown = harvest_markdown_images(stdout, res, base_dir=Path(out))
        return res
