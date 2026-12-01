"""Final round evaluation file (dossier), evidence, read-only code viewer and the ranking overview."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from .. import settings_store
from ..auth import get_current_user
from ..db import get_db
from ..models import Claim, Evidence, Idea, User
from ..services import finals, media
from ..services.serialize import blind_for

router = APIRouter(prefix="/api/finals", tags=["finals"])
SETTING_KEYS = ("stt_engine", "stt_connection_id", "stt_model", "video_max_frames", "video_scene_threshold",
                "code_read_budget", "code_max_modules", "eval_mode", "hackathon_start", "hackathon_end",
                "final_ai_weight", "final_min_reviews", "disagreement_gap")


def _idea(db: Session, idea_id: int) -> Idea:
    idea = db.scalar(select(Idea).where(Idea.id == idea_id).options(
        undefer(Idea.p2_dossier), undefer(Idea.p2_media), undefer(Idea.p2_code)))
    if not idea:
        raise HTTPException(404, "Idea not found")
    return idea


def ev_out(e: Evidence, full: bool = False) -> dict:
    return {"id": e.id, "kind": e.kind, "locator": e.locator, "ref": e.ref, "title": e.title,
            "attachment_id": e.attachment_id, "text": e.text if full else e.text[:600]}


@router.get("/options")
def options(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    ideas = list(db.scalars(select(Idea).where(Idea.status.in_(finals.FINAL_STATES))))
    done = {s: sum(((i.p2_state or {}).get(s) or {}).get("status") == "ok" for i in ideas) for s in finals.STEPS}
    failed = {s: sum(((i.p2_state or {}).get(s) or {}).get("status") == "failed" for i in ideas) for s in finals.STEPS}
    return {"steps": [{"key": k, "label": v, "models": finals.MODEL_STEPS.get(k, "")} for k, v in finals.STEPS.items()],
            "presets": [{"key": k, **v} for k, v in finals.PRESETS.items()],
            "status": {"submissions": len(ideas), "done": done, "failed": failed},
            "settings": {k: settings_store.get(k, db) for k in SETTING_KEYS},
            "stt_engine_effective": media.stt_engine(db), "ffmpeg": media.available()}


@router.get("/overview")
def overview(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    fs = finals.final_scores(db)
    rows = []
    blind = blind_for(user, db)
    for i in db.scalars(select(Idea).where(Idea.id.in_(list(fs)))):
        st = i.p2_state or {}
        claims = list(db.scalars(select(Claim.status).where(Claim.idea_id == i.id)))
        rows.append({"id": i.id, "project_id": i.project_id, "title": i.title, "status": i.status,
                     "team": "" if blind else (i.team_name or i.team), "p2_ai_score": i.p2_ai_score,
                     "p2_rank": i.p2_rank, "p2_confidence": i.p2_confidence, **fs[i.id],
                     "claims": len(claims),
                     "claims_backed": sum(c in ("demonstrated_and_implemented", "implemented_not_shown") for c in claims),
                     "flags": len([f for f in i.p2_flags or [] if f.get("level") == "warning"]),
                     "health_errors": sum(h.get("level") == "error" for h in i.p2_health or []),
                     "steps_ok": sum((st.get(s) or {}).get("status") == "ok" for s in finals.STEPS),
                     "steps_failed": [s for s in finals.STEPS if (st.get(s) or {}).get("status") == "failed"]})
    rows.sort(key=lambda r: (r.get("final_rank") is None, r.get("final_rank") or 0))
    return {"steps": list(finals.STEPS), "rows": rows,
            "weights": {"ai": settings_store.get("final_ai_weight", db),
                        "min_reviews": settings_store.get("final_min_reviews", db),
                        "gap": settings_store.get("disagreement_gap", db)}}


@router.get("/{idea_id}/dossier")
def dossier(idea_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    idea = _idea(db, idea_id)
    evs = list(db.scalars(select(Evidence).where(Evidence.idea_id == idea_id).order_by(Evidence.id)))
    fs = finals.final_scores(db).get(idea_id, {})
    d = dict(idea.p2_dossier or {})
    if blind_for(user, db) and (d.get("code") or {}).get("git"):  # commit author names identify the team
        d["code"] = {**d["code"], "git": {k: v for k, v in d["code"]["git"].items() if k != "top_authors"}}
    return {"dossier": d, "evidence": [ev_out(e) for e in evs], "final": fs,
            "claims": (idea.p2_dossier or {}).get("claims") or [],
            "timeline": (idea.p2_media or {}).get("timeline") or {},
            "segments": ((idea.p2_media or {}).get("video") or {}).get("segments") or [],
            "state": idea.p2_state or {}}


@router.get("/{idea_id}/evidence/{eid}")
def evidence(idea_id: int, eid: int, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    e = db.get(Evidence, eid)
    if not e or e.idea_id != idea_id:
        raise HTTPException(404, "Evidence not found")
    return ev_out(e, full=True)


@router.get("/{idea_id}/code")
def code_file(idea_id: int, path: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    """Read-only view of one file of the submitted code (text only, size-capped, inside the repo folder)."""
    _idea(db, idea_id)
    root = (finals._repo_dir(idea_id)).resolve()
    target = (root / path).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404, "File not found in the submitted code")
    if target.stat().st_size > 1_000_000:
        raise HTTPException(400, "File too large to view")
    text = target.read_text(errors="replace")
    return {"path": Path(path).as_posix(), "lines": text.count("\n") + 1, "text": text}
