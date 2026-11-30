"""Idea lifecycle state machine. Every move is recorded in `transitions`."""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from .models import Idea, Transition, User

STATES = [
    "SUBMITTED", "INGESTED", "PROCESSING", "AI_SCREENED", "IN_REVIEW",
    "SHORTLISTED", "ON_HOLD", "REJECTED",
    "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW",
    "WINNER", "FINALIST", "NOT_SELECTED", "WITHDRAWN",
]
PHASE1_DECISIONS = {"SHORTLISTED", "ON_HOLD", "REJECTED"}
PHASE2_VERDICTS = {"WINNER", "FINALIST", "NOT_SELECTED"}

ALLOWED: dict[str, set[str]] = {
    "SUBMITTED": {"INGESTED", "PROCESSING"},
    "INGESTED": {"PROCESSING", "AI_SCREENED"},
    "PROCESSING": {"AI_SCREENED", "INGESTED", "IN_REVIEW"},
    "AI_SCREENED": {"PROCESSING", "IN_REVIEW", *PHASE1_DECISIONS},
    "IN_REVIEW": {"PROCESSING", "AI_SCREENED", *PHASE1_DECISIONS},
    "ON_HOLD": {"IN_REVIEW", "SHORTLISTED", "REJECTED", "PROCESSING"},
    "REJECTED": {"IN_REVIEW", "ON_HOLD"},  # re-open (admin)
    "SHORTLISTED": {"AWAITING_FINAL", "FINAL_SUBMITTED", "IN_REVIEW", "ON_HOLD", "REJECTED"},
    "AWAITING_FINAL": {"FINAL_SUBMITTED", "SHORTLISTED"},
    "FINAL_SUBMITTED": {"AI_EVALUATED", "IN_FINAL_REVIEW", "AWAITING_FINAL"},
    "AI_EVALUATED": {"IN_FINAL_REVIEW", "FINAL_SUBMITTED", *PHASE2_VERDICTS},
    "IN_FINAL_REVIEW": {"AI_EVALUATED", "FINAL_SUBMITTED", *PHASE2_VERDICTS},
    "WINNER": {"IN_FINAL_REVIEW"},
    "FINALIST": {"IN_FINAL_REVIEW", "WINNER"},
    "NOT_SELECTED": {"IN_FINAL_REVIEW"},
    "WITHDRAWN": {"SUBMITTED", "IN_REVIEW"},
}
for _s in STATES:
    if _s != "WITHDRAWN":
        ALLOWED.setdefault(_s, set()).add("WITHDRAWN")

PHASE2_STATES = {"SHORTLISTED", "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED",
                 "IN_FINAL_REVIEW", *PHASE2_VERDICTS}


def can_transition(src: str, dst: str) -> bool:
    return dst in ALLOWED.get(src, set())


def transition(db: Session, idea: Idea, to_state: str, actor: User | None = None,
               reason: str = "", force: bool = False, actor_name: str | None = None) -> bool:
    """Move idea to `to_state`. Returns False if already there. Raises 409 if illegal."""
    if to_state not in STATES:
        raise HTTPException(400, f"Unknown state {to_state}")
    src = idea.status
    if src == to_state:
        return False
    if not force and not can_transition(src, to_state):
        raise HTTPException(409, f"Illegal transition {src} -> {to_state}")
    idea.status = to_state
    db.add(Transition(idea_id=idea.id, from_state=src, to_state=to_state,
                      actor_id=actor.id if actor else None,
                      actor_name=actor_name or (actor.username if actor else "system"), reason=reason))
    return True


def system_advance(db: Session, idea: Idea, to_state: str, reason: str = "") -> None:
    """Pipeline-driven move: never pulls an idea back out of a human decision."""
    human_states = PHASE1_DECISIONS | PHASE2_STATES | {"WITHDRAWN"}
    if idea.status in human_states and to_state in {"PROCESSING", "AI_SCREENED", "INGESTED"}:
        return
    if idea.status == "IN_REVIEW" and to_state in {"PROCESSING", "AI_SCREENED", "INGESTED"}:
        return  # re-running AI on an idea under review must not take it out of review
    if idea.status != to_state:
        transition(db, idea, to_state, None, reason, force=True)
