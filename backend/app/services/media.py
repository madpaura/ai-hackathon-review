"""Demo video handling: probe, audio, speech-to-text, key frames. Uses ffmpeg/ffprobe; never runs team code.

Speech-to-text engines (setting `stt_engine`):
- faster-whisper: local, runs on CPU or GPU (`pip install faster-whisper`); `stt_model` = size, e.g. small / large-v3
- openai: any OpenAI-compatible /audio/transcriptions endpoint (OpenAI, or a Whisper server on your GPU box such
  as faster-whisper-server / speaches / vLLM), chosen by `stt_connection_id` + `stt_model`
- auto: openai when a connection is set, else faster-whisper if installed, else none
- off: only transcripts the team uploaded (.vtt / .srt / .txt) are used
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

from .. import settings_store

log = logging.getLogger(__name__)
FFMPEG_TIMEOUT = 900


class MediaError(Exception):
    pass


def available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def _run(args: list[str], timeout: int = FFMPEG_TIMEOUT) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as e:
        raise MediaError(f"{args[0]} is not installed") from e
    except subprocess.TimeoutExpired as e:
        raise MediaError(f"{args[0]} timed out after {timeout}s") from e


def fmt_t(sec: float | None) -> str:
    if sec is None:
        return ""
    sec = max(0, int(round(sec)))
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


# ---------------- probe ----------------
def probe(path: Path) -> dict:
    r = _run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], 120)
    if r.returncode != 0:
        raise MediaError(f"Not a readable video: {r.stderr.decode(errors='replace')[-300:]}")
    data = json.loads(r.stdout or b"{}")
    streams = data.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = float((data.get("format") or {}).get("duration") or (v or {}).get("duration") or 0)
    fps = 0.0
    if v and v.get("avg_frame_rate") and "/" in v["avg_frame_rate"]:
        n, d = v["avg_frame_rate"].split("/")
        fps = round(float(n) / float(d), 2) if float(d) else 0.0
    return {"duration": round(dur, 2), "has_video": bool(v), "has_audio": bool(a),
            "width": int((v or {}).get("width") or 0), "height": int((v or {}).get("height") or 0), "fps": fps,
            "video_codec": (v or {}).get("codec_name", ""), "audio_codec": (a or {}).get("codec_name", ""),
            "size_bytes": int((data.get("format") or {}).get("size") or 0)}


def audio_level(path: Path) -> float | None:
    """Mean volume in dB (about -91 = silence). None when it cannot be measured."""
    r = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"], 300)
    m = re.search(rb"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else None


# ---------------- key frames ----------------
def keyframes(path: Path, out_dir: Path, *, max_frames: int = 30, threshold: float = 0.3,
              duration: float = 0) -> list[dict]:
    """Frames where the picture changes (plus the first), thinned evenly to max_frames. [{t, path}]"""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("frame_*.jpg"):
        old.unlink()
    pattern = str(out_dir / "frame_%04d.jpg")
    r = _run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
              "-vf", f"select='eq(n\\,0)+gt(scene\\,{threshold})',showinfo,scale='min(1280,iw)':-2",
              "-fps_mode", "vfr", "-q:v", "4", "-frames:v", str(max_frames * 4), pattern])
    times = [float(x) for x in re.findall(rb"pts_time:([\d.]+)", r.stderr)]
    files = sorted(out_dir.glob("frame_*.jpg"))
    frames = [{"t": t, "path": f} for t, f in zip(times, files)]
    # a mostly static screen recording has few scene changes: add evenly spaced frames
    want = min(max_frames, max(6, int(duration // 20))) if duration else 6
    if len(frames) < want and duration > 0:
        step = duration / (want + 1)
        have = [f["t"] for f in frames]
        for k in range(1, want + 1):
            t = round(step * k, 2)
            if any(abs(t - h) < step / 2 for h in have):
                continue
            target = out_dir / f"frame_u{k:04d}.jpg"
            rr = _run(["ffmpeg", "-hide_banner", "-nostats", "-ss", str(t), "-i", str(path), "-frames:v", "1",
                       "-vf", "scale='min(1280,iw)':-2", "-q:v", "4", "-y", str(target)], 120)
            if rr.returncode == 0 and target.exists():
                frames.append({"t": t, "path": target})
    frames.sort(key=lambda f: f["t"])
    if len(frames) > max_frames:  # keep the first, thin the rest evenly
        step = (len(frames) - 1) / (max_frames - 1)
        keep = {round(k * step) for k in range(max_frames)}
        drop = [f for k, f in enumerate(frames) if k not in keep]
        frames = [f for k, f in enumerate(frames) if k in keep]
        for f in drop:
            Path(f["path"]).unlink(missing_ok=True)
    return [{"t": round(f["t"], 2), "path": Path(f["path"])} for f in frames]


# ---------------- transcripts ----------------
_TS = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?")


def _secs(m: re.Match) -> float:
    h, mnt, s, ms = m.group(1), m.group(2), m.group(3), m.group(4)
    return int(h or 0) * 3600 + int(mnt) * 60 + int(s) + (int(ms.ljust(3, "0")) / 1000 if ms else 0)


def parse_transcript(text: str) -> list[dict]:
    """.vtt / .srt cues, "[12s] text" or "[01:23] text" lines, or plain text (one segment)."""
    segs: list[dict] = []
    lines = text.replace("\r", "").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "-->" in line:
            a, b = line.split("-->", 1)
            ma, mb = _TS.search(a), _TS.search(b)
            body = []
            i += 1
            while i < len(lines) and lines[i].strip():
                body.append(re.sub(r"<[^>]+>", "", lines[i].strip()))
                i += 1
            if ma and body:
                segs.append({"start": _secs(ma), "end": _secs(mb) if mb else _secs(ma), "text": " ".join(body)})
            continue
        m = re.match(r"^\[(\d+(?:\.\d+)?)s\]\s*(.*)$", line) or re.match(r"^\[?((?:\d+:)?\d{1,2}:\d{2})\]?\s+(.*)$", line)
        if m:
            t = float(m.group(1)) if m.group(1).replace(".", "").isdigit() else _secs(_TS.search(m.group(1)))
            segs.append({"start": t, "end": t, "text": m.group(2).strip()})
        i += 1
    if segs:
        for k in range(len(segs) - 1):  # timestamp-only formats: a segment lasts until the next one
            if segs[k]["end"] <= segs[k]["start"]:
                segs[k]["end"] = segs[k + 1]["start"]
        return [s for s in segs if s["text"]]
    body = " ".join(x.strip() for x in lines if x.strip() and not x.startswith("WEBVTT"))
    return [{"start": 0.0, "end": 0.0, "text": body}] if body else []


def extract_audio(path: Path, out: Path) -> Path:
    r = _run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
              "-c:a", "libmp3lame", "-b:a", "48k", str(out)])
    if r.returncode != 0 or not out.exists():
        raise MediaError(f"Could not extract audio: {r.stderr.decode(errors='replace')[-300:]}")
    return out


def stt_engine(db=None) -> str:
    eng = (settings_store.get("stt_engine", db) or "auto").lower()
    if eng != "auto":
        return eng
    if settings_store.get("stt_connection_id", db):
        return "openai"
    try:
        import faster_whisper  # type: ignore  # noqa: F401
        return "faster-whisper"
    except ImportError:
        return "off"


def transcribe(path: Path, work: Path) -> tuple[list[dict], str]:
    """Returns (segments, engine label). Empty segments with a reason when no engine is available."""
    eng = stt_engine()
    model = settings_store.get("stt_model") or ""
    if eng == "off":
        return [], "speech-to-text is off (Admin > AI models > Speech-to-text)"
    audio = extract_audio(path, work / "audio.mp3")
    if eng == "faster-whisper":
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError:
            return [], "faster-whisper is not installed (pip install faster-whisper)"
        m = WhisperModel(model or "small", device="auto", compute_type="auto")
        segs, _ = m.transcribe(str(audio), vad_filter=True)
        return [{"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()} for s in segs], \
            f"faster-whisper:{model or 'small'}"
    if eng == "openai":
        return _transcribe_openai(audio, model)
    if eng == "mock":  # tests / demos without a speech model
        return [{"start": 0.0, "end": 5.0, "text": "(mock transcript) Welcome to our demo."}], "mock"
    return [], f"unknown speech-to-text engine '{eng}'"


def _transcribe_openai(audio: Path, model: str) -> tuple[list[dict], str]:
    from ..db import SessionLocal
    from ..llm.connections import get_connection, get_key
    import openai
    with SessionLocal() as db:
        conn = get_connection(db, settings_store.get("stt_connection_id", db))
        if conn is None:
            return [], "no speech-to-text connection chosen"
        key = get_key(conn) or "none"
        base = conn.base_url or None
        name = conn.name
    client = openai.OpenAI(api_key=key, base_url=base, max_retries=3, timeout=900)
    with open(audio, "rb") as fh:
        r = client.audio.transcriptions.create(model=model or "whisper-1", file=fh, response_format="verbose_json")
    data = r.model_dump() if hasattr(r, "model_dump") else dict(r)
    segs = [{"start": round(float(s.get("start", 0)), 2), "end": round(float(s.get("end", 0)), 2),
             "text": (s.get("text") or "").strip()} for s in data.get("segments") or []]
    if not segs and data.get("text"):
        segs = [{"start": 0.0, "end": 0.0, "text": data["text"].strip()}]
    return segs, f"{name}:{model or 'whisper-1'}"


def windows(segs: list[dict], span: float = 45.0) -> list[dict]:
    """Merge transcript segments into ~span-second windows for citing."""
    out: list[dict] = []
    for s in segs:
        if out and s["start"] - out[-1]["start"] < span:
            out[-1]["end"] = max(out[-1]["end"], s["end"])
            out[-1]["text"] += " " + s["text"]
        else:
            out.append(dict(s))
    return out
