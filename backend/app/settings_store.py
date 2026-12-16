"""Runtime settings stored in DB, falling back to env defaults."""
from typing import Any

from sqlalchemy.orm import Session

from .config import get_settings
from .db import SessionLocal
from .models import AppSetting

RUNTIME_KEYS: dict[str, Any] = {
    "llm_provider": None, "llm_model": None, "llm_model_fast": None, "llm_effort": None,
    "embedding_provider": None, "embedding_model": None,
    # connection ids (Admin > AI models); None = not set
    "llm_connection_id": None, "vision_connection_id": None, "embedding_connection_id": None,
    "blind_mode": False,            # hide submitter identity from reviewers
    "shortlist_quota": 20,          # target number of shortlisted ideas
    "min_reviews": 2,               # coverage target per idea
    "duplicate_threshold": 0.85,    # cosine similarity for duplicate flag
    "tier_top_pct": 20,             # top X% -> Top tier
    "tier_bottom_pct": 20,          # bottom X% -> Bottom tier
    "normalize_reviewers": False,   # z-normalise reviewer scores for panel average
    "coi_enforced": True,           # block reviewers from scoring own team
    "clustering_mode": "taxonomy",  # taxonomy (admin's theme list, LLM-classified) | auto (embedding clusters)
    "taxonomy": None,               # [{name, description}]; None = built-in default list
    # ---- document extraction ----
    "extractor_chain": ["docling", "builtin"],   # tried in order; builtin is always the final fallback
    "docling_ocr": True,
    "docling_serve_url": "",
    "mineru_command": "mineru -p {input} -o {output_dir} -b pipeline",
    "custom_command": "",            # e.g. marker_single {input} --output_dir {output_dir}
    "custom_extensions": ".pdf,.docx,.pptx",
    "custom_http_url": "",
    "extract_timeout": 600,
    "render_scanned_pages": True,
    # ---- image understanding ----
    "image_mode": "vision",          # vision | off
    "vision_provider": "",           # blank = same as llm_provider
    "vision_model": "",              # blank = provider default
    "image_min_px": 80,
    "image_max_per_doc": 25,
    # ---- final round: curation & evaluation (services/finals.py) ----
    "stt_engine": "auto",            # auto | faster-whisper | openai | off  (openai = OpenAI-compatible /audio/transcriptions)
    "stt_connection_id": None,       # connection for the openai engine (e.g. a Whisper server on the GPU box)
    "stt_model": "",                 # e.g. whisper-1, Systran/faster-whisper-large-v3; faster-whisper size: small
    "video_max_frames": 30,          # key frames sent to the vision model per video
    "video_scene_threshold": 0.3,    # ffmpeg scene-change sensitivity (lower = more frames)
    "code_read_budget": 120000,      # characters of source the evaluator reads per team
    "code_max_modules": 8,           # module summaries per team
    "eval_mode": "per_criterion",    # per_criterion (one call each, cited) | single (one call, cheaper)
    "hackathon_start": "",           # ISO date; commits before it are flagged
    "hackathon_end": "",
    "final_ai_weight": 0.4,          # final score = w * AI + (1 - w) * panel
    "final_min_reviews": 2,          # fewer panel reviews than this -> provisional
    "disagreement_gap": 15,          # |AI - panel| or reviewer spread that sends an entry to discussion
    # ---- GitHub (Admin > Settings): the token itself is the secret github_token ----
    "github_host": "github.com",    # or a GitHub Enterprise Server host, e.g. github.example.com
    # ---- automatic backups (Admin > Backups) ----
    "auto_backup_hours": 24,        # 0 = off
    "auto_backup_keep": 7,          # automatic backups kept; older ones are removed
    "auto_backup_files": True,      # include attachments & uploads, not just the database
    # ---- parallelism (see app/concurrency.py); None = env default ----
    "parallel_ideas": None, "parallel_docs": None, "llm_max_concurrent": None,
    "vision_max_concurrent": None, "extract_max_concurrent": None, "parallel_eval": None,
}
SECRET_KEYS = ("custom_http_auth", "github_token")


def get(key: str, db: Session | None = None) -> Any:
    own = db is None
    db = db or SessionLocal()
    try:
        row = db.get(AppSetting, key)
        if row is not None and row.value is not None and row.value != "":
            return row.value
    finally:
        if own:
            db.close()
    default = RUNTIME_KEYS.get(key)
    if default is None:
        return getattr(get_settings(), key, None)
    return default


def all_settings(db: Session) -> dict[str, Any]:
    return {k: get(k, db) for k in RUNTIME_KEYS}


def set_many(db: Session, values: dict[str, Any]) -> None:
    for k, v in values.items():
        if k not in RUNTIME_KEYS:
            continue
        row = db.get(AppSetting, k)
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()


def get_secret(key: str, db: Session | None = None) -> str:
    from .services.notify import decrypt
    return decrypt(get(f"{key}_enc", db) or "") if key in SECRET_KEYS else ""


def set_secret(db: Session, key: str, value: str) -> None:
    from .services.notify import encrypt
    if key not in SECRET_KEYS:
        return
    row = db.get(AppSetting, f"{key}_enc")
    enc = encrypt(value) if value else ""
    if row:
        row.value = enc
    else:
        db.add(AppSetting(key=f"{key}_enc", value=enc))
    db.commit()
