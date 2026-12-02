"""Final round: admin-defined guidelines, per-idea submission links and artifact uploads (no login)."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import AppSetting, Attachment, AuditEvent, Idea, SubmissionActivity, SubmissionLink, now
from ..state import transition
from .attachments import idea_dir, safe_name

ARTIFACTS: dict[str, dict] = {
    "source": {"label": "Source code", "kind": "code", "ext": [".zip", ".tar", ".tar.gz", ".tgz"],
               "hint": "Zip or tar of your repository (no node_modules / venv / build output)"},
    "doc": {"label": "Presentation / document", "kind": "ppt", "ext": [".ppt", ".pptx", ".doc", ".docx", ".md", ".html", ".htm", ".pdf"],
            "hint": "Final deck or write-up: PPT/PPTX, DOC/DOCX, Markdown, HTML or PDF"},
    "video": {"label": "Demo video", "kind": "video", "ext": [".mp4"], "hint": "MP4, up to the size limit below"},
}

DEFAULT_CONFIG: dict = {
    "portal_open": False,          # global switch: links only work while this is on (and the link is activated)
    "deadline": "",                # ISO 8601, e.g. 2026-12-15T18:00:00+05:30
    "allow_late": False,
    "title": "Final round submission",
    "guidelines_md": """## What to submit
1. **Source code**: a zip/tar of your repository. Include a README with setup steps.
2. **Presentation**: the deck you will present (problem, solution, demo, impact, next steps).
3. **Demo video**: a 3–5 minute MP4 walkthrough of the working solution (max 100 MB).

## Judging criteria
Business value · Reuse · Efficiency gain · Code quality · Modularity · Performance · Innovation · Demo completeness

## Rules
- Only work done for this hackathon is evaluated; reuse of existing assets must be stated.
- Do not include secrets, credentials or customer data in any artifact.
- You can replace files until you press **Submit**. After that your entry is locked; contact the organisers if you need to change it.""",
    "links": [],                   # [{"label": "...", "url": "..."}]
    "contact_email": "",
    "portal_base_url": "",         # public URL of this app, used to build links in emails
    "required": {"source": True, "doc": True, "video": True},
    "max_mb": {"source": 200, "doc": 50, "video": 100},
    "lock_after_submit": True,     # submitting locks the entry until an admin unlocks it
    "confirm_email": True,         # email the team a list of what they submitted, straight away
    "require_email_code": False,   # changes need a 6-digit code emailed to the idea's address
}
CODE_MINUTES = 10       # an emailed code is valid this long
CODE_TRIES = 5          # wrong guesses allowed per code
SESSION_HOURS = 12      # a browser that entered a code can make changes this long
CONFIRM_EVERY = 600     # at most one confirmation email per link per 10 minutes
MIN_FREE_BYTES = 1_000_000_000  # refuse uploads if the disk would drop below ~1 GB free


# ---------------- config ----------------
def get_config(db: Session) -> dict:
    row = db.get(AppSetting, "final_round")
    stored = (row.value if row and isinstance(row.value, dict) else {}) or {}
    cfg = {**DEFAULT_CONFIG, **stored}
    cfg["required"] = {**DEFAULT_CONFIG["required"], **(stored.get("required") or {})}
    cfg["max_mb"] = {**DEFAULT_CONFIG["max_mb"], **(stored.get("max_mb") or {})}
    return cfg


def save_config(db: Session, data: dict, actor: str) -> dict:
    cfg = get_config(db)
    for k in DEFAULT_CONFIG:
        if k in data:
            cfg[k] = data[k]
    if cfg["deadline"]:
        try:
            parse_deadline(cfg["deadline"])
        except ValueError as e:
            raise HTTPException(400, f"Deadline must be an ISO date-time, e.g. 2026-12-15T18:00:00+05:30 ({e})") from e
    links = []
    for ln in cfg.get("links") or []:
        label, url = str(ln.get("label", "")).strip(), str(ln.get("url", "")).strip()
        if not label and not url:
            continue
        if not re.match(r"^https?://", url):
            raise HTTPException(400, f"Link '{label or url}' must start with http:// or https://")
        links.append({"label": label or url, "url": url})
    cfg["links"] = links
    if cfg["portal_base_url"] and not re.match(r"^https?://", cfg["portal_base_url"]):
        raise HTTPException(400, "Portal base URL must start with http:// or https://")
    cfg["portal_base_url"] = cfg["portal_base_url"].rstrip("/")
    for t, mb in cfg["max_mb"].items():
        if t not in ARTIFACTS or not isinstance(mb, (int, float)) or mb <= 0:
            raise HTTPException(400, f"Invalid size limit for {t}")
    if cfg["max_mb"]["video"] > 100:
        raise HTTPException(400, "Demo video limit cannot exceed 100 MB")
    row = db.get(AppSetting, "final_round")
    if row:
        row.value = cfg
    else:
        db.add(AppSetting(key="final_round", value=cfg))
    for k in ("lock_after_submit", "confirm_email", "require_email_code"):
        cfg[k] = bool(cfg[k])
    db.add(AuditEvent(actor_name=actor, action="final_round.config",
                      details={k: cfg[k] for k in ("portal_open", "deadline", "allow_late", "required", "max_mb",
                                                   "lock_after_submit", "confirm_email", "require_email_code")}))
    db.commit()
    return cfg


def parse_deadline(s: str) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def deadline_passed(cfg: dict) -> bool:
    d = parse_deadline(cfg.get("deadline", ""))
    return bool(d and datetime.now(timezone.utc) > d)


def _md_link(ln: dict) -> str:
    label, url = str(ln.get("label") or ln.get("url") or "").strip(), str(ln.get("url") or "").strip()
    if not url or re.search(r"[\s()<>]", url):  # not safe inside (...): show it as text
        return f"- {label}: {url}"
    return "- [" + re.sub(r"([\[\]\\])", r"\\\1", label) + f"]({url})"


def guide_text(cfg: dict) -> str:
    """Guidelines + links for emails, as Markdown (email bodies are Markdown)."""
    # one heading level down: the guide sits under a heading in the email
    txt = re.sub(r"^(#{1,5})(?=\s)", r"#\1", (cfg.get("guidelines_md") or "").strip(), flags=re.M)
    if cfg.get("links"):
        txt += "\n\n**Useful links:**\n\n" + "\n".join(_md_link(ln) for ln in cfg["links"])
    if cfg.get("contact_email"):
        txt += f"\n\nQuestions? Contact {cfg['contact_email']}."
    return txt.strip()


# ---------------- links ----------------
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def ensure_link(db: Session, idea: Idea) -> tuple[SubmissionLink, str]:
    """Return (link, plaintext token), creating an inactive link if the idea has none."""
    from .notify import decrypt, encrypt
    link = db.scalar(select(SubmissionLink).where(SubmissionLink.idea_id == idea.id))
    if link:
        return link, decrypt(link.token_enc)
    token = secrets.token_urlsafe(32)
    link = SubmissionLink(idea_id=idea.id, token_hash=_hash(token), token_enc=encrypt(token), active=False)
    db.add(link)
    db.flush()
    return link, token


def regenerate(db: Session, idea: Idea, actor: str) -> str:
    from .notify import encrypt
    link, _ = ensure_link(db, idea)
    token = secrets.token_urlsafe(32)
    link.token_hash, link.token_enc = _hash(token), encrypt(token)  # also ends every verified browser session
    link.code_hash, link.code_expires_at, link.code_attempts = "", None, 0
    db.add(AuditEvent(actor_name=actor, action="final_round.link.regenerate", target=idea.project_id))
    log(db, link, "regenerated", detail=f"new link created by {actor}")
    db.flush()
    return token


def url_for(cfg: dict, token: str, email_cfg: dict | None = None) -> str:
    base = cfg.get("portal_base_url") or (email_cfg or {}).get("app_url", "").rstrip("/")
    return f"{base}/submit/{token}" if base else f"/submit/{token}"


def set_active(db: Session, idea: Idea, active: bool, actor) -> SubmissionLink:
    link, _ = ensure_link(db, idea)
    if link.active != active:
        link.active = active
        if active:
            link.activated_at = now()
            if idea.status == "SHORTLISTED":
                transition(db, idea, "AWAITING_FINAL", actor, "Submission link activated")
        db.add(AuditEvent(actor_name=actor.username if actor else "system",
                          action="final_round.link." + ("activate" if active else "deactivate"), target=idea.project_id))
    return link


def resolve(db: Session, token: str) -> tuple[SubmissionLink, Idea] | None:
    if not token or len(token) > 100:
        return None
    link = db.scalar(select(SubmissionLink).where(SubmissionLink.token_hash == _hash(token)))
    if not link:
        return None
    idea = db.get(Idea, link.idea_id)
    return (link, idea) if idea else None


def access_state(cfg: dict, link: SubmissionLink, idea: Idea) -> tuple[bool, str]:
    """(can_upload, reason). The page is viewable either way so teams see the guidelines."""
    if idea.status in ("WITHDRAWN", "REJECTED", "NOT_SELECTED", "WINNER", "FINALIST"):
        return False, "closed_decided"
    if not cfg.get("portal_open"):
        return False, "portal_closed"
    if not link.active:
        return False, "link_inactive"
    if link.locked:
        return False, "submitted_locked"
    if deadline_passed(cfg) and not cfg.get("allow_late"):
        return False, "deadline_passed"
    return True, "open"


# ---------------- uploads ----------------
def _ext(name: str) -> str:
    n = name.lower()
    for double in (".tar.gz",):
        if n.endswith(double):
            return double
    return Path(n).suffix


def _sniff_ok(artifact: str, ext: str, head: bytes) -> bool:
    if artifact == "video":
        return len(head) > 12 and head[4:8] == b"ftyp"
    if artifact == "source":
        if ext == ".zip":
            return head[:4] in (b"PK\x03\x04", b"PK\x05\x06")
        if ext in (".tar.gz", ".tgz"):
            return head[:2] == b"\x1f\x8b"
        if ext == ".tar":
            return len(head) > 262 and head[257:262] == b"ustar"
    if artifact == "doc":
        if ext in (".pptx", ".docx"):
            return head[:4] == b"PK\x03\x04"
        if ext in (".ppt", ".doc"):
            return head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        if ext == ".pdf":
            return head[:5] == b"%PDF-"
        if ext in (".md", ".html", ".htm"):
            return b"\x00" not in head[:4096]
    return False


async def save_upload(db: Session, idea: Idea, link: SubmissionLink, artifact: str, file: UploadFile,
                      content_length: int | None, cfg: dict) -> Attachment:
    if artifact not in ARTIFACTS:
        raise HTTPException(400, "Unknown artifact type")
    spec = ARTIFACTS[artifact]
    name = file.filename or "upload"
    ext = _ext(name)
    if ext not in spec["ext"]:
        raise HTTPException(400, f"{spec['label']}: allowed file types are {', '.join(spec['ext'])}")
    cap = int(cfg["max_mb"][artifact] * 1024 * 1024)
    if content_length and content_length > cap + 1024 * 1024:
        raise HTTPException(413, f"{spec['label']} is larger than {cfg['max_mb'][artifact]} MB")
    dest_dir = idea_dir(idea.id) / "final"
    dest_dir.mkdir(exist_ok=True)
    if shutil.disk_usage(dest_dir).free < MIN_FREE_BYTES + cap:
        raise HTTPException(507, "The server is low on storage. Please contact the organisers.")
    tmp = dest_dir / f".upload-{secrets.token_hex(6)}"
    size, head, digest = 0, b"", hashlib.sha256()
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                digest.update(chunk)
                if len(head) < 4096:
                    head += chunk[: 4096 - len(head)]
                size += len(chunk)
                if size > cap:
                    raise HTTPException(413, f"{spec['label']} is larger than {cfg['max_mb'][artifact]} MB")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "The file is empty")
        if not _sniff_ok(artifact, ext, head):
            raise HTTPException(400, f"{name} doesn't look like a valid {ext} file")
        # one current file per artifact type: replace the previous upload
        for old in db.scalars(select(Attachment).where(Attachment.idea_id == idea.id, Attachment.phase == 2,
                                                       Attachment.source.like(f"portal:{artifact}:%"))):
            if old.stored_path:
                Path(old.stored_path).unlink(missing_ok=True)
            db.delete(old)
        db.flush()
        att = Attachment(idea_id=idea.id, phase=2, kind=spec["kind"], source=f"portal:{artifact}:{name}"[:2000],
                         filename=name[:400], size_bytes=size, fetch_status="ok", meta={"artifact": artifact})
        db.add(att)
        db.flush()
        final_path = dest_dir / f"{artifact}_{att.id}_{safe_name(name)}"
        tmp.replace(final_path)
        att.stored_path = str(final_path)
        att.sha256 = digest.hexdigest()
        db.add(AuditEvent(actor_name=f"submitter:{idea.project_id}", action="final_round.upload", target=idea.project_id,
                          details={"artifact": artifact, "file": name, "bytes": size}))
        return att
    finally:
        tmp.unlink(missing_ok=True)


def iso(dt: datetime | None) -> str | None:
    """ISO 8601 with timezone (SQLite returns naive UTC datetimes)."""
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def artifacts_of(db: Session, idea: Idea) -> dict[str, dict | None]:
    out: dict[str, dict | None] = {k: None for k in ARTIFACTS}
    for a in db.scalars(select(Attachment).where(Attachment.idea_id == idea.id, Attachment.phase == 2,
                                                 Attachment.source.like("portal:%"))):
        t = (a.meta or {}).get("artifact")
        if t in out:
            out[t] = {"id": a.id, "filename": a.filename, "size_bytes": a.size_bytes,
                      "uploaded_at": iso(a.created_at), "checks": (a.meta or {}).get("checks") or []}
    return out


def submit(db: Session, idea: Idea, link: SubmissionLink, cfg: dict) -> None:
    have = artifacts_of(db, idea)
    missing = [ARTIFACTS[t]["label"] for t, req in cfg["required"].items() if req and not have.get(t)
               and not (t == "source" and idea.repo_url) and not (t == "video" and idea.video_url)]
    if missing:
        raise HTTPException(400, "Still missing: " + ", ".join(missing))
    link.submitted_at = now()
    idea.final_submitted_at = now()
    team = f"submitter:{idea.project_id}"
    if idea.status in ("SHORTLISTED", "AWAITING_FINAL"):
        if idea.status == "SHORTLISTED":
            transition(db, idea, "AWAITING_FINAL", None, "Submitted via portal", actor_name=team)
        transition(db, idea, "FINAL_SUBMITTED", None, "Final artifacts submitted via portal", actor_name=team)
    db.add(AuditEvent(actor_name=f"submitter:{idea.project_id}", action="final_round.submit", target=idea.project_id))
    if cfg.get("lock_after_submit"):
        link.locked = True


def unlock(db: Session, idea: Idea, link: SubmissionLink, actor: str) -> bool:
    if not link.locked:
        return False
    link.locked = False
    db.add(AuditEvent(actor_name=actor, action="final_round.link.unlock", target=idea.project_id))
    log(db, link, "unlocked", detail=f"unlocked for changes by {actor}")
    return True


# ---------------- activity log ----------------
def log(db: Session, link: SubmissionLink, action: str, ip: str = "", ua: str = "", detail: str = "") -> None:
    db.add(SubmissionActivity(link_id=link.id, idea_id=link.idea_id, ip=ip[:64], user_agent=ua[:300],
                              action=action[:40], detail=detail[:500]))


def log_view(db: Session, link: SubmissionLink, ip: str, ua: str) -> None:
    """Page visits are logged once per address and browser per 10 minutes, so reloads don't flood the log."""
    since = now() - timedelta(minutes=10)
    seen = db.scalar(select(SubmissionActivity.id).where(
        SubmissionActivity.link_id == link.id, SubmissionActivity.action == "view", SubmissionActivity.ip == ip,
        SubmissionActivity.user_agent == ua[:300], SubmissionActivity.at >= since).limit(1))
    if not seen:
        log(db, link, "view", ip, ua)


ALERT_IPS = 4  # addresses within 24 h that make a link worth a look


def alerts(db: Session, link_ids: list[int]) -> dict[int, list[str]]:
    """Signs of misuse in the last 24 hours, per link."""
    from sqlalchemy import func
    since = now() - timedelta(hours=24)
    out: dict[int, list[str]] = {}
    rows = db.execute(select(SubmissionActivity.link_id, func.count(func.distinct(SubmissionActivity.ip)))
                      .where(SubmissionActivity.link_id.in_(link_ids), SubmissionActivity.at >= since,
                             SubmissionActivity.ip != "")
                      .group_by(SubmissionActivity.link_id)).all()
    for lid, n in rows:
        if n >= ALERT_IPS:
            out.setdefault(lid, []).append(f"used from {n} addresses in 24 h")
    rows = db.execute(select(SubmissionActivity.link_id, SubmissionActivity.action, func.count())
                      .where(SubmissionActivity.link_id.in_(link_ids), SubmissionActivity.at >= since,
                             SubmissionActivity.action.in_(("rate_limited", "code_wrong")))
                      .group_by(SubmissionActivity.link_id, SubmissionActivity.action)).all()
    for lid, action, n in rows:
        out.setdefault(lid, []).append(f"slowed down {n}× for too many requests" if action == "rate_limited"
                                       else f"{n} wrong email code(s)")
    return out


# ---------------- email code + verified session ----------------
def _mac(*parts) -> str:
    key = ("submit:" + get_settings().secret_key).encode()
    return hmac.new(key, "|".join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


def mask_email(addr: str) -> str:
    user, _, domain = addr.partition("@")
    return (user[:2] + "•" * max(1, min(6, len(user) - 2)) + "@" + domain) if domain else ""


def new_code(link: SubmissionLink) -> str:
    code = f"{secrets.randbelow(10**6):06d}"
    link.code_hash = _mac(link.id, link.token_hash, code)
    link.code_expires_at = now() + timedelta(minutes=CODE_MINUTES)
    link.code_attempts = 0
    return code


def _aware(d: datetime | None) -> datetime | None:
    return d.replace(tzinfo=timezone.utc) if d and d.tzinfo is None else d


def check_code(link: SubmissionLink, code: str) -> str:
    """'ok', 'wrong', 'expired' (no code or out of time) or 'spent' (too many wrong guesses)."""
    exp = _aware(link.code_expires_at)
    if not link.code_hash or not exp or exp < now():
        return "expired"
    if link.code_attempts >= CODE_TRIES:
        return "spent"
    link.code_attempts += 1
    if hmac.compare_digest(link.code_hash, _mac(link.id, link.token_hash, (code or "").strip())):
        link.code_hash, link.code_expires_at, link.code_attempts = "", None, 0
        return "ok"
    if link.code_attempts >= CODE_TRIES:
        link.code_hash, link.code_expires_at = "", None
        return "spent"
    return "wrong"


def new_session(link: SubmissionLink) -> str:
    """A signed pass for one browser. Regenerating the link (new token) ends it."""
    exp = int((now() + timedelta(hours=SESSION_HOURS)).timestamp())
    return f"{link.id}.{exp}.{_mac('session', link.id, exp, link.token_hash)}"


def session_ok(link: SubmissionLink, value: str | None) -> bool:
    try:
        lid, exp, sig = (value or "").split(".")
        if int(lid) != link.id or int(exp) < now().timestamp():
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sig, _mac("session", link.id, int(exp), link.token_hash))


# ---------------- confirmation email ----------------
def _fmt_size(n: int | None) -> str:
    n = n or 0
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{max(1, round(n / 1e3))} KB"


def _md_cell(v: str) -> str:
    return re.sub(r"([|\\`*_\[\]<>])", r"\\\1", v.replace("\n", " "))


def submission_summary(db: Session, idea: Idea, cfg: dict) -> str:
    """Markdown table of what the team has submitted, for the confirmation email."""
    arts = artifacts_of(db, idea)
    rows = []
    for k, spec in ARTIFACTS.items():
        a = arts.get(k)
        if a:
            rows.append((spec["label"], f"{a['filename']} ({_fmt_size(a['size_bytes'])})"))
        elif k == "video" and idea.video_url:
            rows.append((spec["label"], idea.video_url))
        elif cfg["required"].get(k):
            rows.append((spec["label"], "not uploaded"))
    if idea.repo_url:
        rows.append(("Repository link", idea.repo_url))
    table = "| Item | Received |\n|---|---|\n" + "\n".join(f"| {_md_cell(a)} | {_md_cell(b)} |" for a, b in rows)
    when = idea.final_submitted_at or now()
    when = _aware(when)
    d = parse_deadline(cfg.get("deadline", "")) if cfg.get("deadline") else None
    if d:
        when = when.astimezone(d.tzinfo)
    off = when.strftime("%z")
    stamp = when.strftime("%d %b %Y, %H:%M") + (f" (UTC{off[:3]}:{off[3:]})" if off else " UTC")
    return f"{table}\n\nReceived on {stamp}."


def after_submit_note(cfg: dict, link: SubmissionLink | None) -> str:
    who = f" at {cfg['contact_email']}" if cfg.get("contact_email") else ""
    if link is not None and link.locked or link is None and cfg.get("lock_after_submit"):
        return f"Your entry is now locked, so nothing can be changed by mistake. If you need to change something, contact the organisers{who}."
    return "You can still replace files and submit again until the deadline, using the same link."

