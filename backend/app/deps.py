from fastapi import HTTPException
from sqlalchemy.orm import Session

from .models import Idea


def get_idea(db: Session, idea_id: int) -> Idea:
    idea = db.get(Idea, idea_id)
    if not idea:
        raise HTTPException(404, "Idea not found")
    return idea
