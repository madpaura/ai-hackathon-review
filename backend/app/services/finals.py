"""Final round: curate each submission (code, deck, demo video) into a cited evaluation file, then score it.

Steps per finalist (each is skipped when its inputs did not change, unless forced):
  health   quick completeness checks (no models)
  code     unpack + static profile + outline, AI libraries, git history, fingerprints (no models)
  docs     extract deck/documents, describe slide images (vision), document wiki (fast model)
  video    probe, transcript (speech-to-text), key frames + descriptions (vision)
  curate   choose code to read, module summaries, code wiki, video timeline (text models)
  index    build the evidence index: code ranges, slides, video windows, frames, measured facts (no models)
  claims   list the team's claims and check each against the evidence (text model)
  score    score each rubric criterion with cited evidence, then the summary (text model)
  dossier  assemble the evaluation file reviewers read (no models)
After a batch: cross-team code similarity, then the AI ranking.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import statistics
import tarfile
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import concurrency, settings_store
from ..config import get_settings
from ..db import SessionLocal
from ..llm.factory import get_llm
from ..models import AIAssessment, Attachment, Claim, Evidence, ImageAsset, Idea, now
from ..state import system_advance
from . import attachments, code_analysis, code_map, fields, jobs, media, panel, prompts, vision
from .phase1 import doc_wiki, extract_attachment, fields_text, sha
from .retrieval import Index

log = logging.getLogger(__name__)

STEPS: dict[str, str] = {
    "health": "Check the submission is complete",
    "code": "Read the code: outline, AI libraries, git history",
    "docs": "Extract the deck and documents",
    "video": "Video: transcript and key frames",
    "curate": "Curate: pick code to read, summaries, video timeline",
    "index": "Build the evidence index",
    "claims": "List and verify the team's claims",
    "score": "Score each criterion with citations",
    "dossier": "Assemble the evaluation file",
}
MODEL_STEPS = {"docs": "fast text + vision", "video": "speech-to-text + vision", "curate": "text",
               "claims": "text", "score": "text"}
PRESETS = {
    "full": {"label": "Everything", "steps": list(STEPS)},
    "prepare": {"label": "Prepare materials only (code, deck, video)", "steps": ["health", "code", "docs", "video"]},
    "analyse": {"label": "Analyse prepared materials (curate → evaluation file)",
                "steps": ["curate", "index", "claims", "score", "dossier"]},
    "rescore": {"label": "Re-score only (after editing rubric or prompts)", "steps": ["score", "dossier"]},
}
FINAL_STATES = ["FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED"]
CLAIM_TO_PROMISE = {"demonstrated_and_implemented": "DELIVERED", "implemented_not_shown": "PARTIAL",
                    "shown_not_found": "PARTIAL", "claimed_only": "NOT_DELIVERED", "contradicted": "NOT_DELIVERED"}
EV_TEXT = 1400  # characters of one evidence item shown to a model
MIN_SHARED = 6  # shared 6-line windows (about 40+ identical lines) before code overlap is flagged


def normalize_steps(steps: list[str] | None) -> list[str]:
    if not steps:
        return list(STEPS)
    bad = [s for s in steps if s not in STEPS]
    if bad:
        raise ValueError(f"Unknown final-round steps: {', '.join(bad)}")
    return [s for s in STEPS if s in steps]


def _p2(idea: Idea, *kinds: str) -> list[Attachment]:
    return [a for a in idea.attachments if a.phase == 2 and (not kinds or a.kind in kinds)]


def _state(idea: Idea, step: str, h: str, status: str = "ok", error: str = "", **extra) -> None:
    st = dict(idea.p2_state or {})
    st[step] = {"hash": h, "status": status, "error": error[:500], "at": now().isoformat(), **extra}
    idea.p2_state = st


def _fresh(idea: Idea, step: str, h: str, force: bool) -> bool:
    s = (idea.p2_state or {}).get(step) or {}
    return not force and s.get("hash") == h and s.get("status") == "ok"


def _repo_dir(idea_id: int) -> Path:
    return get_settings().data_dir / "repos" / str(idea_id)


def _prints_path(idea_id: int) -> Path:
    return get_settings().data_dir / "repos" / f"{idea_id}.prints.json"


def _frames_dir(idea_id: int) -> Path:
    return get_settings().files_dir / str(idea_id) / "frames"


VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")


def _video_files(idea: Idea) -> list[Attachment]:
    """Uploaded videos, plus links that point straight at a video file (a YouTube page is not analysable)."""
    def is_page_link(a: Attachment) -> bool:
        url = a.source.lower()
        return ((a.meta or {}).get("artifact") == "video_link" or url.startswith(("http://", "https://"))) \
            and not url.split("?")[0].endswith(VIDEO_EXT)
    return [a for a in _p2(idea, "video") if not is_page_link(a)]


def _art_hash(atts: list[Attachment]) -> str:
    return sha(*[f"{a.kind}|{a.sha256 or a.source}|{a.size_bytes}" for a in atts])


# =====================================================================================
# step: health (cheap; also used by the public submission page)
# =====================================================================================
def check_file(kind: str, path: Path) -> list[dict]:
    """Quick checks of one uploaded artifact. [{level, artifact, message}]"""
    out: list[dict] = []

    def add(level: str, msg: str) -> None:
        out.append({"level": level, "artifact": kind, "message": msg})
    try:
        if kind == "code":
            names: list[str] = []
            if zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as z:
                    names = z.namelist()
            elif tarfile.is_tarfile(path):
                with tarfile.open(path) as t:
                    names = t.getnames()
            else:
                add("error", "The source archive cannot be opened (expected .zip or .tar.gz)")
                return out
            src = [n for n in names if Path(n).suffix.lower() in code_analysis.LANG
                   and not any(part in code_analysis.SKIP_DIRS for part in Path(n).parts)]
            if not src:
                add("error", "The source archive contains no source-code files")
            elif len(src) < 3:
                add("warning", f"Only {len(src)} source file(s) in the archive")
            if any(n.startswith(".git/") or "/.git/" in n for n in names):
                add("info", "Includes git history (.git): commit dates will be checked")
        elif kind == "video":
            if not media.available():
                add("info", "Video not checked: ffmpeg is not installed on the server")
                return out
            pr = media.probe(path)
            if not pr["has_video"]:
                add("error", "The file has no video stream")
            if pr["duration"] < 30:
                add("warning", f"The video is only {pr['duration']:.0f} seconds long")
            if not pr["has_audio"]:
                add("warning", "The video has no audio track: there is no narration to transcribe")
            else:
                lvl = media.audio_level(path)
                if lvl is not None and lvl < -55:
                    add("warning", f"The audio is almost silent (mean {lvl:.0f} dB)")
            if pr["height"] and pr["height"] < 480:
                add("warning", f"Low resolution ({pr['width']}x{pr['height']}): on-screen text may be unreadable")
        elif kind in ("ppt", "doc"):
            if path.stat().st_size < 2000:
                add("warning", "The document is very small; it may be empty")
            if path.suffix.lower() in (".pptx", ".docx") and not zipfile.is_zipfile(path):
                add("error", "The document cannot be opened (it may be password-protected or damaged)")
    except Exception as e:  # noqa: BLE001 — a check must never crash the pipeline
        add("error", f"Could not check the file: {type(e).__name__}: {e}")
    return out


def step_health(db: Session, idea: Idea, force: bool) -> None:
    atts = _p2(idea)
    h = sha("health2", _art_hash(atts), str([a.id for a in _video_files(idea)]), idea.video_url or "", idea.repo_url or "")
    if _fresh(idea, "health", h, force):
        return
    issues: list[dict] = []
    kinds = {a.kind for a in atts if a.kind != "video"} | ({"video"} if _video_files(idea) else set())
    atts = [a for a in atts if a.kind != "video" or a in _video_files(idea)]
    if "code" not in kinds and not idea.repo_url:
        issues.append({"level": "error", "artifact": "code", "message": "No source code submitted"})
    if not kinds & {"ppt", "doc"}:
        issues.append({"level": "warning", "artifact": "doc", "message": "No presentation or document submitted"})
    if "video" not in kinds:
        issues.append({"level": "warning" if idea.video_url else "error", "artifact": "video",
                       "message": "Only a video link was given: it cannot be analysed, the panel must watch it"
                       if idea.video_url else "No demo video submitted"})
    for a in atts:
        if not (a.kind == "code" and not a.stored_path):
            attachments.fetch(a)
    db.commit()  # never hold the write lock while ffprobe/ffmpeg run
    for a in atts:
        if a.kind == "code" and not a.stored_path:
            continue  # git URL: checked in the code step
        if a.fetch_status != "ok":
            issues.append({"level": "error", "artifact": a.kind, "message": f"{a.filename or a.source}: {a.fetch_error}"})
            continue
        issues += check_file(a.kind, Path(a.stored_path))
    idea.p2_health = issues
    _state(idea, "health", h)


# =====================================================================================
# step: code (static only)
# =====================================================================================
def step_code(db: Session, idea: Idea, force: bool) -> None:
    from .phase2 import analyse_code
    srcs = _p2(idea, "code")
    h = sha("code1", _art_hash(srcs), idea.repo_url or "")
    if _fresh(idea, "code", h, force) and _repo_dir(idea.id).exists():
        return
    for a in srcs:
        if a.stored_path or not a.source.startswith(("http://", "https://", "git@", "ssh://")) or \
                a.source.lower().endswith((".zip", ".tar.gz", ".tgz")):
            attachments.fetch(a)
    prof, _ = analyse_code(db, idea)
    root = _repo_dir(idea.id)
    if prof.get("error") or not root.exists():
        idea.p2_code = {"error": prof.get("error", "no code")}
        _state(idea, "code", h, "failed", prof.get("error", "no code"))
        return
    ol = code_map.outline(root)
    ol["files"] = [{**f, "symbols": f["symbols"][:20]} for f in ol["files"][:800]]
    git = code_map.git_history(root)
    _prints_path(idea.id).write_text(json.dumps(code_map.fingerprints(root)))
    keep = {k: v for k, v in (idea.p2_code or {}).items() if k in ("selected", "modules", "wiki", "curate_hash")}
    idea.p2_code = {**keep, "outline": ol, "git": git}
    _state(idea, "code", h)


# =====================================================================================
# step: docs
# =====================================================================================
def step_docs(db: Session, idea: Idea, force: bool) -> None:
    docs = _p2(idea, "ppt", "doc", "transcript")
    pv = prompts.active(db, "doc_wiki")
    h = sha("docs1", _art_hash(docs), pv.label)
    if _fresh(idea, "docs", h, force):
        return
    llm = get_llm()
    for a in docs:
        attachments.fetch(a)
        extract_attachment(db, a, force)
        db.commit()  # release the write lock before the model call
        if a.kind != "transcript":
            doc_wiki(db, a, llm, force)
        db.commit()
    failed = [a.filename for a in docs if a.extract_status == "failed"]
    _state(idea, "docs", h, "failed" if failed and len(failed) == len(docs) else "ok",
           f"Could not read: {', '.join(failed)}" if failed else "")


# =====================================================================================
# step: video
# =====================================================================================
def _uploaded_transcript(idea: Idea) -> list[dict]:
    for a in _p2(idea, "transcript"):
        text = a.extracted_md or (Path(a.stored_path).read_text(errors="replace") if a.stored_path and
                                  Path(a.stored_path).exists() else "")
        segs = media.parse_transcript(text)
        if segs:
            return segs
    return []


def step_video(db: Session, idea: Idea, force: bool) -> None:
    vids = sorted(_video_files(idea), key=lambda a: (bool(a.stored_path), a.id))
    cfg = (settings_store.get("stt_engine", db), settings_store.get("stt_model", db),
           settings_store.get("video_max_frames", db), settings_store.get("video_scene_threshold", db),
           prompts.active(db, "image_describe").label)
    h = sha("video1", _art_hash(vids + _p2(idea, "transcript")), json.dumps(cfg, default=str))
    if _fresh(idea, "video", h, force):
        return
    m = dict(idea.p2_media or {})
    if not vids:
        segs = _uploaded_transcript(idea)
        m["video"] = {"present": False, "segments": segs, "transcript_engine": "uploaded transcript" if segs else "",
                      "note": "No video file; " + ("the uploaded transcript is used" if segs else "nothing to analyse")}
        idea.p2_media = m
        _state(idea, "video", h)
        return
    a = vids[-1]
    attachments.fetch(a)
    db.commit()
    if a.fetch_status != "ok":
        m["video"] = {"present": True, "error": a.fetch_error}
        idea.p2_media = m
        _state(idea, "video", h, "failed", a.fetch_error)
        return
    path = Path(a.stored_path)
    work = _frames_dir(idea.id)
    work.mkdir(parents=True, exist_ok=True)
    info: dict = {"present": True, "attachment_id": a.id, "filename": a.filename}
    errors: list[str] = []
    try:
        info["probe"] = media.probe(path)
    except media.MediaError as e:
        info["error"] = str(e)
        m["video"] = info
        idea.p2_media = m
        _state(idea, "video", h, "failed", str(e))
        return
    duration = info["probe"]["duration"]
    # transcript: a team-supplied one wins (it is what they meant to say); else speech-to-text
    segs = _uploaded_transcript(idea)
    engine = "uploaded transcript" if segs else ""
    if not segs and info["probe"]["has_audio"]:
        try:
            jobs.job_log(f"{idea.project_id}: transcribing {media.fmt_t(duration)} of audio")
            segs, engine = media.transcribe(path, work)
        except Exception as e:  # noqa: BLE001 — record, keep going with frames
            engine = f"failed: {type(e).__name__}: {e}"
            errors.append(f"transcript {e}")
    info["segments"], info["transcript_engine"] = segs, engine
    # key frames -> image assets described by the vision model
    try:
        frames = media.keyframes(path, work, max_frames=int(settings_store.get("video_max_frames", db) or 30),
                                 threshold=float(settings_store.get("video_scene_threshold", db) or 0.3),
                                 duration=duration)
    except media.MediaError as e:
        frames, info["frames_error"] = [], str(e)
        errors.append(f"frames {e}")
    db.execute(delete(ImageAsset).where(ImageAsset.attachment_id == a.id))
    for k, f in enumerate(frames):
        near = " ".join(s["text"] for s in segs if s["start"] - 20 <= f["t"] <= s["end"] + 20)[:600]
        data = Path(f["path"]).read_bytes()
        db.add(ImageAsset(attachment_id=a.id, idea_id=idea.id, idx=k, sha256=hashlib.sha256(data).hexdigest(),
                          location=f"Video {media.fmt_t(f['t'])}", context=f"Demo video frame. Narration nearby: {near}",
                          source="video_frame", mime="image/jpeg", path=str(f["path"]), status="pending"))
    db.commit()
    vision.describe_pending(db, a, force=True)
    assets = list(db.scalars(select(ImageAsset).where(ImageAsset.attachment_id == a.id).order_by(ImageAsset.idx)))
    info["frames"] = [{"t": frames[x.idx]["t"] if x.idx < len(frames) else 0, "image_id": x.id, "status": x.status}
                      for x in assets]
    m["video"] = info
    idea.p2_media = m
    failed_frames = sum(x.status == "failed" for x in assets)
    if failed_frames:
        errors.append(f"{failed_frames} frames could not be described")
    _state(idea, "video", h, "ok", "; ".join(errors))


# =====================================================================================
# step: curate
# =====================================================================================
def _claims_hint(idea: Idea) -> str:
    rows = list(idea_claims_text(idea))
    return "\n".join(f"- {r}" for r in rows[:25]) or fields_text(idea)[:4000]


def idea_claims_text(idea: Idea) -> list[str]:
    out = [fields.by_role(idea, "impact"), fields.by_role(idea, "plan"), idea.ai_summary]
    for a in _p2(idea, "ppt", "doc"):
        out += [line.strip("-* ") for line in (a.wiki_md or "").splitlines()
                if line.strip().startswith(("-", "*")) and len(line) > 20][:15]
    return [x for x in out if x]


def _module_of(path: str) -> str:
    parts = path.split("/")
    return "/".join(parts[:2]) if len(parts) > 2 else (parts[0] if len(parts) > 1 else "(root)")


def _read_selection(root: Path, ol: dict, chosen: list[dict], budget: int) -> list[dict]:
    """Chosen files first, then entry points, AI-usage files, largest files, one test, until the budget is used."""
    by_path = {f["path"]: f for f in ol.get("files", [])}
    order: list[tuple[str, str]] = [(c["path"], c.get("reason", "")) for c in chosen if c.get("path") in by_path]
    order += [(f["path"], "entry point") for f in ol["files"] if Path(f["path"]).name in code_analysis.ENTRY_NAMES]
    order += [(p, f"uses {label}") for label, files in (ol.get("ai_usage") or {}).items() for p in files if p in by_path]
    order += [(f["path"], "large module") for f in sorted(ol["files"], key=lambda f: -f["lines"]) if not f["test"]][:6]
    order += [(f["path"], "a test") for f in ol["files"] if f["test"]][:1]
    out, used, seen = [], 0, set()
    for path, why in order:
        if path in seen:
            continue
        seen.add(path)
        text = code_map._read(root / path)
        if not text.strip():
            continue
        if budget - used < 300:
            break
        take = text[: min(len(text), budget - used, 20_000)]
        out.append({"path": path, "reason": why, "chars": len(take), "truncated": len(take) < len(text)})
        used += len(take)
        if used >= budget:
            break
    return out


def step_curate(db: Session, idea: Idea, force: bool) -> None:
    pvs = [prompts.active(db, k).label for k in ("code_select", "code_module", "code_wiki", "video_timeline")]
    code_h = ((idea.p2_state or {}).get("code") or {}).get("hash", "")
    video_h = ((idea.p2_state or {}).get("video") or {}).get("hash", "")
    docs_h = ((idea.p2_state or {}).get("docs") or {}).get("hash", "")
    h = sha("curate1", *pvs, code_h, video_h, docs_h, str(settings_store.get("code_read_budget", db)),
            str(settings_store.get("code_max_modules", db)))
    if _fresh(idea, "curate", h, force):
        return
    llm = get_llm()
    code = dict(idea.p2_code or {})
    root = _repo_dir(idea.id)
    errors = []
    if code.get("outline") and root.exists():
        ol = code["outline"]
        readme = code_map._read(root / (idea.code_profile or {}).get("readme", "")) if (idea.code_profile or {}).get("readme") else ""
        pv = prompts.active(db, "code_select")
        try:
            sel = llm.json(pv.system, prompts.render(pv.template, claims=_claims_hint(idea), readme=readme[:6000],
                                                     outline=code_map.outline_text(ol), max_files=25),
                           prompts.SELECT_SCHEMA, task="code_select",
                           ctx={"files": [f["path"] for f in ol["files"]], "ai_usage": ol.get("ai_usage", {})})
            chosen = sel.get("files") or []
        except Exception as e:  # noqa: BLE001 — fall back to heuristics
            chosen, errors = [], [f"file choice: {e}"]
        budget = int(settings_store.get("code_read_budget", db) or 120_000)
        selected = _read_selection(root, ol, chosen, budget)
        code["selected"] = selected
        # module summaries (fast model), largest modules first
        groups: dict[str, list[dict]] = defaultdict(list)
        for s in selected:
            groups[_module_of(s["path"])].append(s)
        max_mod = int(settings_store.get("code_max_modules", db) or 8)
        mods = sorted(groups.items(), key=lambda kv: -sum(x["chars"] for x in kv[1]))[:max_mod]
        pvm = prompts.active(db, "code_module")

        def summarise(item):
            mod, files = item
            body = "\n\n".join(f"### {f['path']}\n```\n{_numbered(code_map._read(root / f['path'])[: f['chars']])}\n```"
                               for f in files)
            try:
                return {"module": mod, "files": [f["path"] for f in files],
                        "summary": llm.text(pvm.system, prompts.render(pvm.template, module=mod, code=body),
                                            task="code_module", fast=True, max_tokens=1500,
                                            ctx={"module": mod, "code": body})}
            except Exception as e:  # noqa: BLE001
                return {"module": mod, "files": [f["path"] for f in files], "summary": "", "error": str(e)}
        with ThreadPoolExecutor(max_workers=max(1, min(4, len(mods)))) as pool:
            code["modules"] = list(pool.map(jobs.carry(summarise), mods))
        pvw = prompts.active(db, "code_wiki")
        prof_view = {k: v for k, v in (idea.code_profile or {}).items() if k not in ("tree",)}
        try:
            code["wiki"] = llm.text(pvw.system, prompts.render(
                pvw.template, profile=json.dumps(prof_view, indent=1)[:6000],
                ai_usage=json.dumps(ol.get("ai_usage", {}), indent=1)[:3000],
                git=json.dumps(code.get("git", {}), indent=1)[:2000],
                mock_signals=json.dumps(ol.get("mock_signals", [])[:15], indent=1)[:3000],
                modules="\n\n".join(f"## {m['module']}\n{m['summary']}" for m in code["modules"])),
                task="code_wiki", max_tokens=3000,
                ctx={"modules": code["modules"], "profile": prof_view, "ai_usage": ol.get("ai_usage", {})})
        except Exception as e:  # noqa: BLE001
            errors.append(f"code wiki: {e}")
        idea.p2_code = code
    # video timeline
    m = dict(idea.p2_media or {})
    v = m.get("video") or {}
    segs = v.get("segments") or []
    frames = _frame_rows(db, v)
    if segs or frames:
        pvt = prompts.active(db, "video_timeline")
        transcript = "\n".join(f"[{media.fmt_t(s['start'])}] {s['text']}" for s in segs)[:30_000]
        ftext = "\n".join(f"[{media.fmt_t(f['t'])}] {f['title']}: {f['description']} {('Text: ' + f['text'][:300]) if f['text'] else ''}"
                          for f in frames)[:20_000]
        dur = (v.get("probe") or {}).get("duration") or (segs[-1]["end"] if segs else 0)
        try:
            tl = llm.json(pvt.system, prompts.render(pvt.template, duration=media.fmt_t(dur) or "unknown-length",
                                                     transcript=transcript or "_no narration_", frames=ftext or "_no frames_"),
                          prompts.TIMELINE_SCHEMA, task="video_timeline",
                          ctx={"segments": segs, "frames": frames, "duration": dur})
            m["timeline"] = tl
        except Exception as e:  # noqa: BLE001
            errors.append(f"video timeline: {e}")
        idea.p2_media = m
    _state(idea, "curate", h, "ok", "; ".join(errors))


def _numbered(text: str, start: int = 1) -> str:
    return "\n".join(f"{start + i:>4} {line}" for i, line in enumerate(text.split("\n")))


def _frame_rows(db: Session, v: dict) -> list[dict]:
    ids = [f["image_id"] for f in v.get("frames") or []]
    if not ids:
        return []
    t_of = {f["image_id"]: f["t"] for f in v["frames"]}
    out = []
    for a in db.scalars(select(ImageAsset).where(ImageAsset.id.in_(ids)).order_by(ImageAsset.idx)):
        if a.status == "described":
            out.append({"image_id": a.id, "t": t_of.get(a.id, 0), "title": a.title, "kind": a.kind,
                        "description": a.description, "text": a.text_in_image})
    return out


# =====================================================================================
# step: index
# =====================================================================================
_DOC_SPLIT = re.compile(r"^## ((?:Slide|Page) \d+[^\n]*)$", re.M)


def step_index(db: Session, idea: Idea, force: bool) -> None:
    st = idea.p2_state or {}
    h = sha("index1", *[(st.get(k) or {}).get("hash", "") for k in ("code", "docs", "video", "curate")],
            fields_text(idea))
    if _fresh(idea, "index", h, force) and db.scalar(select(Evidence.id).where(Evidence.idea_id == idea.id).limit(1)):
        return
    db.execute(delete(Evidence).where(Evidence.idea_id == idea.id))
    rows: list[Evidence] = []

    def add(**kw):
        rows.append(Evidence(idea_id=idea.id, **kw))
    # what the team wrote in Phase 1
    form = [("Problem", fields.primary_text(idea)), ("Impact claimed", fields.by_role(idea, "impact")),
            ("Already have vs will build", fields.by_role(idea, "plan")), *fields.unroled_long(idea)]
    for label, text in form:
        if text:
            add(kind="form", locator=f"Phase 1 form · {label}", title=label, text=text[:4000])
    # deck / documents, slide by slide
    for a in _p2(idea, "ppt", "doc"):
        text = a.extracted_md or ""
        parts = _DOC_SPLIT.split(text)
        if len(parts) > 1:
            for k in range(1, len(parts), 2):
                body = parts[k + 1].strip()
                if body:
                    page = re.search(r"\d+", parts[k])
                    add(kind="doc", attachment_id=a.id, locator=f"{a.filename} · {parts[k].strip()[:80]}",
                        ref={"page": int(page.group()) if page else None}, title=parts[k].strip()[:300], text=body[:6000])
        elif text.strip():
            for k in range(0, min(len(text), 60_000), 3000):
                add(kind="doc", attachment_id=a.id, locator=f"{a.filename} · part {k // 3000 + 1}",
                    ref={"offset": k}, title=a.filename, text=text[k:k + 3000])
    # video: narration windows and described frames
    v = (idea.p2_media or {}).get("video") or {}
    for w in media.windows(v.get("segments") or []):
        add(kind="speech", attachment_id=v.get("attachment_id"),
            locator=f"Video {media.fmt_t(w['start'])}–{media.fmt_t(w['end'])}",
            ref={"t": w["start"], "t_end": w["end"]}, title="Narration", text=w["text"][:4000])
    for f in _frame_rows(db, v):
        add(kind="frame", attachment_id=v.get("attachment_id"), locator=f"Video frame {media.fmt_t(f['t'])}",
            ref={"t": f["t"], "image_id": f["image_id"]}, title=f["title"][:300],
            text=f"{f['description']}\nOn screen: {f['text']}"[:3000])
    # code: the ranges read during curation, split at functions/classes
    root = _repo_dir(idea.id)
    code = idea.p2_code or {}
    syms = {f["path"]: f["symbols"] for f in (code.get("outline") or {}).get("files", [])}
    for s in code.get("selected") or []:
        text = code_map._read(root / s["path"])[: s["chars"]]
        for c in code_map.chunk_file(s["path"], text, syms.get(s["path"], []))[:40]:
            add(kind="code", locator=f"{c['path']}:{c['start']}-{c['end']}",
                ref={"path": c["path"], "start": c["start"], "end": c["end"]}, title=c["path"], text=c["text"][:6000])
    # measured facts (not model output)
    prof = idea.code_profile or {}
    if prof and not prof.get("error"):
        add(kind="fact", locator="Static analysis · profile", title="Code profile",
            text=f"{prof.get('files')} source files, {prof.get('loc')} lines; languages {prof.get('languages')}; "
                 f"{prof.get('test_files')} test files; README {prof.get('has_readme')}; CI {prof.get('has_ci')}; "
                 f"Docker {prof.get('has_docker')}; licence {prof.get('license') or 'none'}; "
                 f"possible secrets {len(prof.get('secrets_found') or [])}")
    ol = code.get("outline") or {}
    if ol.get("ai_usage"):
        add(kind="fact", locator="Static analysis · AI libraries", title="AI libraries used",
            text="; ".join(f"{k}: {', '.join(v[:6])}" for k, v in ol["ai_usage"].items()))
    if (code.get("git") or {}).get("available"):
        g = code["git"]
        add(kind="fact", locator="Static analysis · git history", title="Git history",
            text=f"{g['commits']} commits by {g['authors']} author(s) from {g['first'][:10]} to {g['last'][:10]} "
                 f"on {g['active_days']} days{' (shallow clone)' if g.get('shallow') else ''}")
    if ol.get("mock_signals"):
        add(kind="fact", locator="Static analysis · stub/mock words", title="Possible stubs or mocks",
            text="; ".join(f"{m['file']} lines {m['lines']}: {', '.join(m['words'])}" for m in ol["mock_signals"][:12]))
    db.add_all(rows)
    _state(idea, "index", h, count=len(rows))


def _evidence(db: Session, idea_id: int) -> list[Evidence]:
    return list(db.scalars(select(Evidence).where(Evidence.idea_id == idea_id).order_by(Evidence.id)))


def _ev_block(e: Evidence) -> str:
    return f"[E{e.id}] ({e.kind}) {e.locator}\n{e.text[:EV_TEXT]}"


# =====================================================================================
# step: claims
# =====================================================================================
def step_claims(db: Session, idea: Idea, force: bool) -> None:
    pvs = [prompts.active(db, k).label for k in ("claims_extract", "claims_verify")]
    h = sha("claims1", *pvs, ((idea.p2_state or {}).get("index") or {}).get("hash", ""))
    if _fresh(idea, "claims", h, force):
        return
    llm = get_llm()
    evs = _evidence(db, idea.id)
    deck = "\n\n".join(a.wiki_md or a.extracted_md[:15_000] for a in _p2(idea, "ppt", "doc"))[:25_000]
    narration = " ".join(s["text"] for s in ((idea.p2_media or {}).get("video") or {}).get("segments") or [])[:15_000]
    pv = prompts.active(db, "claims_extract")
    data = llm.json(pv.system, prompts.render(pv.template, phase1=fields_text(idea)[:8000], deck=deck or "_none_",
                                              video=narration or "_no narration_", max_claims=15),
                    prompts.CLAIMS_SCHEMA, task="claims_extract",
                    ctx={"phase1": fields_text(idea), "deck": deck, "video": narration})
    found = [c for c in (data.get("claims") or []) if (c.get("text") or "").strip()][:20]
    claims = [{"n": k + 1, "text": c["text"].strip()[:1000], "category": c.get("category") or "other",
               "source": c.get("source") or "", "status": "unchecked", "explanation": "", "evidence_ids": []}
              for k, c in enumerate(found)]
    index = Index([(e.id, f"{e.locator} {e.title} {e.text}") for e in evs])
    kinds = {e.id: e.kind for e in evs}
    by_id = {e.id: e for e in evs}
    pvv = prompts.active(db, "claims_verify")
    db.commit()  # nothing pending while the model works
    for k in range(0, len(claims), 5):
        batch = claims[k:k + 5]
        cands: dict[int, list[int]] = {c["n"]: index.search(c["text"], k=7, kinds=kinds, per_kind=3) for c in batch}
        body = "\n\n".join(f"### Claim C{c['n']}: {c['text']}\n" + ("\n\n".join(_ev_block(by_id[i]) for i in cands[c["n"]])
                                                                     or "_no candidate evidence found_") for c in batch)
        try:
            res = llm.json(pvv.system, prompts.render(pvv.template, claims=body), prompts.VERIFY_SCHEMA,
                           task="claims_verify",
                           ctx={"claims": [{"id": c["n"], "text": c["text"],
                                            "evidence": [{"id": i, "kind": kinds[i]} for i in cands[c["n"]]]}
                                           for c in batch]})
        except Exception as e:  # noqa: BLE001
            for c in batch:
                c["explanation"] = f"Verification failed: {e}"
            continue
        for r in res.get("results") or []:
            c = next((x for x in batch if x["n"] == r.get("claim_id")), None)
            if not c:
                continue
            c["status"] = r.get("status") if r.get("status") in prompts.CLAIM_STATUSES else "claimed_only"
            c["explanation"] = (r.get("explanation") or "")[:2000]
            c["evidence_ids"] = [i for i in (r.get("evidence_ids") or []) if i in cands[c["n"]]]
    db.execute(delete(Claim).where(Claim.idea_id == idea.id))
    db.add_all([Claim(idea_id=idea.id, **{k: v for k, v in c.items() if k != "n"}) for c in claims])
    _state(idea, "claims", h, count=len(claims))


# =====================================================================================
# step: score
# =====================================================================================
SCALE = ("1-2 absent or broken; 3-4 weak, mostly claimed; 5-6 works partly, some evidence; "
         "7-8 solid and demonstrated; 9-10 exceptional, fully evidenced")


def _dossier_brief(db: Session, idea: Idea) -> str:
    code = idea.p2_code or {}
    tl = (idea.p2_media or {}).get("timeline") or {}
    claims = list(db.scalars(select(Claim).where(Claim.idea_id == idea.id)))
    parts = [f"# {idea.project_id}: {idea.title}",
             "## Phase 1 promise\n" + (fields.by_role(idea, "impact") or fields.primary_text(idea))[:1500],
             "## Code\n" + (code.get("wiki") or code.get("error") or "_no code wiki_")[:5000],
             "## Demo video\n" + (tl.get("summary") or "_no timeline_") +
             (f"\nWorking system shown: {tl.get('working_system_shown')}" if tl else ""),
             "## Claims checked\n" + ("\n".join(f"- [{c.status}] {c.text}" for c in claims) or "_none_"),
             "## Submission health\n" + ("\n".join(f"- {i['level']}: {i['message']}" for i in idea.p2_health or [])
                                         or "_no issues_")]
    return "\n\n".join(parts)


def step_score(db: Session, idea: Idea, force: bool) -> None:
    from .phase2 import score_single
    crits = prompts.criteria(db, 2)
    mode = settings_store.get("eval_mode", db) or "per_criterion"
    pvs = [prompts.active(db, k).label for k in ("eval_criterion", "eval_summary", "eval_phase2")]
    st = idea.p2_state or {}
    h = sha("score1", mode, *pvs, json.dumps([[c.key, c.name, c.description, c.weight] for c in crits]),
            (st.get("claims") or {}).get("hash", ""), (st.get("index") or {}).get("hash", ""))
    if _fresh(idea, "score", h, force) and idea.p2_scores:
        return
    if mode == "single":
        score_single(db, idea)
        _state(idea, "score", h, mode="single")
        return
    llm = get_llm()
    evs = _evidence(db, idea.id)
    by_id = {e.id: e for e in evs}
    kinds = {e.id: e.kind for e in evs}
    index = Index([(e.id, f"{e.locator} {e.title} {e.text}") for e in evs])
    claims = list(db.scalars(select(Claim).where(Claim.idea_id == idea.id)))
    brief = _dossier_brief(db, idea)
    pv = prompts.active(db, "eval_criterion")
    total_w = sum(c.weight for c in crits) or 1

    def one(c) -> tuple[str, dict]:
        q = f"{c.name} {c.description} " + " ".join(x.text for x in claims[:10])
        cand = index.search(q, k=12, kinds=kinds, per_kind=4)
        for e in evs:  # measured facts are always worth having
            if e.kind == "fact" and e.id not in cand and len(cand) < 16:
                cand.append(e.id)
        ev_text = "\n\n".join(_ev_block(by_id[i]) for i in cand) or "_no evidence found_"
        crit = f"**{c.name}** ({c.key}, weight {c.weight / total_w:.0%}): {c.description}"
        user = prompts.render(pv.template, criterion=crit, scale=SCALE, dossier=brief[:12_000], evidence=ev_text)
        ctx = {"criterion": {"key": c.key, "name": c.name, "description": c.description},
               "evidence": [{"id": i, "kind": kinds[i], "text": by_id[i].text[:400]} for i in cand],
               "salt": idea.project_id, "profile": idea.code_profile or {}}
        r = llm.json(pv.system, user, prompts.CRITERION_SCHEMA, task="eval_criterion", ctx=ctx)
        ids = [i for i in (r.get("evidence_ids") or []) if i in cand]
        if not ids and cand:  # one retry asking for citations
            r = llm.json(pv.system, user + "\n\nYour previous answer cited no evidence ids. Cite the [E<id>] items "
                                           "your score relies on.", prompts.CRITERION_SCHEMA, task="eval_criterion", ctx=ctx)
            ids = [i for i in (r.get("evidence_ids") or []) if i in cand]
        conf = float(r.get("confidence") or 0.5)
        if not ids:
            conf = min(conf, 0.3)
        return c.key, {"score": max(1, min(10, int(round(float(r.get("score") or 1))))),
                       "rationale": r.get("rationale") or "", "evidence_ids": ids,
                       "evidence": "; ".join(by_id[i].locator for i in ids[:4]),
                       "missing_evidence": r.get("missing_evidence") or "", "confidence": round(max(0, min(1, conf)), 2)}
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(crits)))) as pool:
        scores = dict(pool.map(jobs.carry(one), crits))
    total = prompts.weighted_score(scores, crits)
    pvs_ = prompts.active(db, "eval_summary")
    score_lines = "\n".join(f"- {c.name}: {scores[c.key]['score']}/10. {scores[c.key]['rationale'][:400]}" for c in crits)
    summ = llm.json(pvs_.system, prompts.render(pvs_.template, dossier=brief[:15_000], scores=score_lines),
                    prompts.SUMMARY_SCHEMA, task="eval_summary", ctx={"scores": scores, "total": total, "brief": brief})
    idea.p2_scores, idea.p2_ai_score = scores, total
    idea.p2_confidence = round(statistics.fmean(v["confidence"] for v in scores.values()), 2) if scores else None
    idea.p2_summary = summ.get("summary") or ""
    idea.p2_strengths, idea.p2_weaknesses = summ.get("strengths") or [], summ.get("weaknesses") or []
    idea.p2_risks = summ.get("risks") or []
    idea.p2_promise_check = [{"promise": c.text, "status": CLAIM_TO_PROMISE.get(c.status, "PARTIAL"),
                              "evidence": c.explanation} for c in claims]
    idea.p2_prompt_version = pv.label
    db.add(AIAssessment(idea_id=idea.id, phase=2, prompt_version=pv.label, provider=llm.p.name, model=llm.p.model,
                        input_hash=h, score=total, result={"scores": scores, "summary": summ, "weighted_score": total,
                                                           "questions": summ.get("questions") or [],
                                                           "recommendation": summ.get("recommendation")}))
    code = dict(idea.p2_code or {})
    code["questions"] = summ.get("questions") or []
    idea.p2_code = code
    if idea.status in ("FINAL_SUBMITTED", "AWAITING_FINAL", "SHORTLISTED"):
        system_advance(db, idea, "AI_EVALUATED", f"Evaluated with {pv.label}")
    _state(idea, "score", h, mode="per_criterion")


# =====================================================================================
# step: dossier (+ per-idea flags)
# =====================================================================================
def _window() -> tuple[datetime | None, datetime | None]:
    def parse(v):
        try:
            d = datetime.fromisoformat(str(v)) if v else None
            return d.replace(tzinfo=timezone.utc) if d and d.tzinfo is None else d
        except ValueError:
            return None
    return parse(settings_store.get("hackathon_start")), parse(settings_store.get("hackathon_end"))


def idea_flags(db: Session, idea: Idea) -> list[dict]:
    flags: list[dict] = []
    prof = idea.code_profile or {}
    for s in (prof.get("secrets_found") or [])[:5]:
        flags.append({"level": "warning", "kind": "secret", "message": f"Possible secret in {s['file']} ({s['type']})"})
    code = idea.p2_code or {}
    g = code.get("git") or {}
    start, end = _window()
    if g.get("available") and start:
        first = datetime.fromisoformat(g["first"])
        if first < start:
            flags.append({"level": "warning", "kind": "git",
                          "message": f"Commits start {g['first'][:10]}, before the hackathon began ({start.date()})"})
    if g.get("available") and end and datetime.fromisoformat(g["last"]) > end:
        flags.append({"level": "info", "kind": "git", "message": f"Commits after the deadline (last {g['last'][:10]})"})
    mocks = (code.get("outline") or {}).get("mock_signals") or []
    if sum(m["count"] for m in mocks) >= 8:
        flags.append({"level": "info", "kind": "mock", "message": f"Many stub/mock words in {len(mocks)} non-test files; "
                                                                  "check what is real"})
    tl = (idea.p2_media or {}).get("timeline") or {}
    if tl.get("working_system_shown") in ("no", "unclear"):
        flags.append({"level": "warning", "kind": "demo", "message": f"Demo video: working system shown = {tl['working_system_shown']}"})
    claims = list(db.scalars(select(Claim).where(Claim.idea_id == idea.id)))
    bad = [c for c in claims if c.status == "contradicted"]
    if bad:
        flags.append({"level": "warning", "kind": "claims", "message": f"{len(bad)} claim(s) contradicted by the evidence"})
    if claims and sum(c.status == "claimed_only" for c in claims) / len(claims) >= 0.5:
        flags.append({"level": "info", "kind": "claims", "message": "Half or more of the claims have no supporting evidence"})
    low = [k for k, v in (idea.p2_scores or {}).items() if isinstance(v, dict) and v.get("confidence", 1) <= 0.3]
    if low:
        flags.append({"level": "info", "kind": "confidence", "message": f"Low AI confidence on: {', '.join(low)}"})
    # keep cross-team similarity flags (computed after the batch)
    flags += [f for f in idea.p2_flags or [] if f.get("kind") == "similarity"]
    return flags


def build_dossier(db: Session, idea: Idea) -> dict:
    code = idea.p2_code or {}
    m = idea.p2_media or {}
    v = m.get("video") or {}
    claims = list(db.scalars(select(Claim).where(Claim.idea_id == idea.id).order_by(Claim.id)))
    stats = Counter(c.status for c in claims)
    ol = code.get("outline") or {}
    prof = idea.code_profile or {}
    return {
        "version": 1, "built_at": now().isoformat(),
        "health": idea.p2_health or [],
        "steps": idea.p2_state or {},
        "video": {k: v.get(k) for k in ("present", "filename", "probe", "transcript_engine", "error", "note", "attachment_id")}
        | {"segments": len(v.get("segments") or []), "frames": v.get("frames") or [], "timeline": m.get("timeline") or {}},
        "code": {"error": code.get("error") or prof.get("error"),
                 "facts": {k: prof.get(k) for k in ("files", "loc", "languages", "test_files", "test_ratio", "has_readme",
                                                    "has_ci", "has_docker", "license", "module_count")},
                 "ai_usage": ol.get("ai_usage") or {}, "dependencies": ol.get("dependencies") or {},
                 "mock_signals": (ol.get("mock_signals") or [])[:10], "git": code.get("git") or {},
                 "selected": code.get("selected") or [], "modules": code.get("modules") or [], "wiki": code.get("wiki") or ""},
        "claims": [{"id": c.id, "text": c.text, "category": c.category, "source": c.source, "status": c.status,
                    "explanation": c.explanation, "evidence_ids": c.evidence_ids} for c in claims],
        "claim_stats": dict(stats),
        "flags": idea.p2_flags or [],
        "scores": idea.p2_scores or {}, "ai_score": idea.p2_ai_score, "confidence": idea.p2_confidence,
        "summary": idea.p2_summary, "strengths": idea.p2_strengths, "weaknesses": idea.p2_weaknesses,
        "risks": idea.p2_risks, "questions": code.get("questions") or [],
    }


def step_dossier(db: Session, idea: Idea, force: bool) -> None:
    idea.p2_flags = idea_flags(db, idea)
    idea.p2_dossier = build_dossier(db, idea)
    _state(idea, "dossier", sha(json.dumps(idea.p2_dossier.get("scores"), sort_keys=True, default=str)))


RUNNERS = {"health": step_health, "code": step_code, "docs": step_docs, "video": step_video, "curate": step_curate,
           "index": step_index, "claims": step_claims, "score": step_score, "dossier": step_dossier}


def process_idea(idea_id: int, steps: list[str], force: bool = False) -> str | None:
    """Run the chosen steps for one finalist. Returns an error string (or None)."""
    errors = []
    with SessionLocal() as db:
        idea = db.get(Idea, idea_id)
        if idea is None:
            return "missing"
        t0 = datetime.now()
        for step in steps:
            try:
                RUNNERS[step](db, idea, force)
                db.commit()
            except Exception as e:  # noqa: BLE001 — one step failing must not stop the others
                db.rollback()
                idea = db.get(Idea, idea_id)
                log.exception("final round: %s failed for %s", step, idea.project_id)
                _state(idea, step, "", "failed", f"{type(e).__name__}: {e}")
                errors.append(f"{step}: {type(e).__name__}: {e}")
                db.commit()  # later steps still run on whatever exists
        idea.pipeline_error = ("Final round: " + "; ".join(errors))[:2000] if errors else \
            ("" if (idea.pipeline_error or "").startswith("Final round") else idea.pipeline_error)
        db.commit()
        jobs.job_log(f"✓ {idea.project_id} · {(datetime.now() - t0).total_seconds():.0f}s"
                     + (f" · AI {idea.p2_ai_score}" if idea.p2_ai_score is not None else "")
                     + (f" · {len(errors)} step error(s)" if errors else ""), "warning" if errors else "info")
    return "; ".join(errors) or None


# =====================================================================================
# cross-team: code similarity
# =====================================================================================
def similarity(db: Session) -> int:
    """Flag finalists whose code overlaps heavily with another finalist's (ignoring code most teams share)."""
    ideas = list(db.scalars(select(Idea).where(Idea.status.in_(FINAL_STATES + ["AWAITING_FINAL", "SHORTLISTED"]))))
    prints: dict[int, set[str]] = {}
    for i in ideas:
        p = _prints_path(i.id)
        if p.exists():
            try:
                prints[i.id] = set(json.loads(p.read_text()).get("shingles") or [])
            except (OSError, json.JSONDecodeError):
                pass
    df: Counter = Counter()
    for s in prints.values():
        df.update(s)
    common = {h for h, n in df.items() if len(prints) >= 5 and n / len(prints) >= 0.2}
    clean = {k: v - common for k, v in prints.items()}
    by_id = {i.id: i for i in ideas}
    flagged = 0
    for i in ideas:
        flags = [f for f in i.p2_flags or [] if f.get("kind") != "similarity"]
        mine = clean.get(i.id) or set()
        if len(mine) >= MIN_SHARED:
            for j, theirs in clean.items():
                if j == i.id or not theirs:
                    continue
                shared = len(mine & theirs)
                share = shared / len(mine)
                if share >= 0.4 and shared >= MIN_SHARED:
                    o = by_id[j]
                    flags.append({"level": "warning", "kind": "similarity", "other_id": j,
                                  "message": f"{round(share * 100)}% of the code also appears in {o.project_id} "
                                             f"({o.title[:60]})"})
                    flagged += 1
        i.p2_flags = flags
        if i.p2_dossier:
            i.p2_dossier = {**i.p2_dossier, "flags": flags}
    db.commit()
    return flagged


def rank(db: Session) -> None:
    ideas = list(db.scalars(select(Idea).where(Idea.p2_ai_score.is_not(None)).order_by(Idea.p2_ai_score.desc())))
    for r, i in enumerate(ideas, 1):
        i.p2_rank = r
    db.commit()


# =====================================================================================
# final score: panel + AI
# =====================================================================================
def final_scores(db: Session) -> dict[int, dict]:
    w = float(settings_store.get("final_ai_weight", db) if settings_store.get("final_ai_weight", db) is not None else 0.4)
    w = max(0.0, min(1.0, w))
    need = int(settings_store.get("final_min_reviews", db) or 2)
    gap = float(settings_store.get("disagreement_gap", db) or 15)
    stats = panel.panel_stats(db, 2)
    out: dict[int, dict] = {}
    ideas = list(db.scalars(select(Idea).where(Idea.status.in_(FINAL_STATES))))
    for i in ideas:
        s = stats.get(i.id, {})
        ai, pa, n = i.p2_ai_score, s.get("panel_avg"), s.get("reviews_count", 0)
        if ai is not None and pa is not None:
            final = round(w * ai + (1 - w) * pa, 1)
            basis = "AI + panel" if n >= need else f"provisional: {n} of {need} reviews"
        elif pa is not None:
            final, basis = pa, "panel only (no AI score)"
        elif ai is not None:
            final, basis = ai, "AI only: no reviews yet"
        else:
            final, basis = None, "not evaluated"
        reasons = []
        if ai is not None and pa is not None and abs(ai - pa) >= gap:
            reasons.append(f"AI and panel differ by {abs(ai - pa):.0f}")
        if (s.get("panel_stdev") or 0) >= gap:
            reasons.append(f"reviewers disagree (spread {s['panel_stdev']})")
        if i.p2_confidence is not None and i.p2_confidence <= 0.35:
            reasons.append("low AI confidence")
        if any(f.get("level") == "warning" and f.get("kind") in ("similarity", "claims", "git") for f in i.p2_flags or []):
            reasons.append("integrity flag")
        out[i.id] = {"final_score": final, "final_basis": basis, "p2_panel_avg": pa, "p2_reviews_count": n,
                     "p2_panel_stdev": s.get("panel_stdev"), "discuss": reasons, "final_provisional": n < need}
    ranked = sorted((v["final_score"], k) for k, v in out.items() if v["final_score"] is not None)
    for r, (_, k) in enumerate(reversed(ranked), 1):
        out[k]["final_rank"] = r
    return out


# =====================================================================================
# job
# =====================================================================================
@jobs.register("phase2_evaluate")
def job_evaluate(ctx: jobs.JobContext) -> dict:
    steps = normalize_steps(ctx.params.get("steps"))
    force = bool(ctx.params.get("force"))
    with SessionLocal() as db:
        q = select(Idea.id).where(Idea.status.in_(["FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW"]))
        if ctx.params.get("idea_ids"):
            q = select(Idea.id).where(Idea.id.in_(ctx.params["idea_ids"]))
        ids = list(db.scalars(q.order_by(Idea.id)))
        labels = {i: p for i, p in db.execute(select(Idea.id, Idea.project_id).where(Idea.id.in_(ids)))}
    ctx.set_total(len(ids), f"Final round: {len(ids)} submissions · {', '.join(steps)}")
    ctx.log(f"Steps: {', '.join(steps)}" + (" (redo everything)" if force else " (unchanged steps are reused)"))
    try:
        r = ctx.run_parallel(lambda i: process_idea(i, steps, force), ids, lambda: concurrency.value("parallel_eval"),
                             "submission", labels=labels, log_success=False)
    finally:
        with SessionLocal() as db:
            if "code" in steps or "dossier" in steps:
                n = similarity(db)
                ctx.log(f"Cross-team code similarity: {n} flag(s)")
            rank(db)
    return {"evaluated": len(ids), "failed": r["failed"], "steps": steps}
