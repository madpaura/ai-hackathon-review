"""Theme builder (admin) and the public theme the teams' pages use."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import require_admin, require_reviewer
from ..db import get_db
from ..models import User
from ..services import notify, theme

router = APIRouter(prefix="/api/theme", tags=["theme"])
public = APIRouter(prefix="/api/public/theme", tags=["public"])

SAMPLE = """Hi Asha,

Great news: your idea **"Smart ticket routing"** (HACK-1001) has been shortlisted for the final round.

## What happens next

| What | When |
|---|---|
| Final submissions open | 10 Dec |
| Demo day | 18 Dec |

Open your team's page here. No login is needed:
**https://review.example.com/submit/your-private-link**
*(This link is personal to your team.)*

> Keep this link private: anyone with it can act for your team.

The review panel"""


def _out(db: Session, t: dict) -> dict:
    return {"theme": t, "images": theme.image_meta(db), "warnings": theme.warnings(t),
            "presets": theme.PRESETS, "fonts": {k: {"label": v[0], "css": v[1]} for k, v in theme.FONTS.items()},
            "hackathon_name": notify.get_config(db).get("hackathon_name") or ""}


@router.get("")
def get_theme(db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    return _out(db, theme.get(db))


@router.put("")
def put_theme(body: dict, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    return _out(db, theme.save(db, body, user.username))


@router.post("/image/{kind}")
async def upload_image(kind: str, file: UploadFile = File(...), db: Session = Depends(get_db),
                       user: User = Depends(require_admin)):
    raw = await file.read(theme.MAX_UPLOAD + 1)
    return {"image": theme.store_image(db, kind, raw, user.username), "images": theme.image_meta(db)}


@router.get("/image/{kind}")
def get_image(kind: str, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    got = theme.image_bytes(db, kind) if kind in theme.IMAGES else None
    if not got:
        raise HTTPException(404, "No image")
    return Response(content=got[0], media_type=got[1])


@router.delete("/image/{kind}")
def delete_image(kind: str, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    theme.delete_image(db, kind, user.username)
    return {"images": theme.image_meta(db)}


class PreviewIn(BaseModel):
    theme: dict = {}
    event: str = ""            # render this email template for a sample idea; empty = a built-in sample
    body: str = Field("", max_length=200_000)


@router.post("/preview")
def preview(body: PreviewIn, db: Session = Depends(get_db), _: User = Depends(require_reviewer)):
    """An email in the (unsaved) theme, with images inline, plus readability warnings."""
    t = theme.clean(body.theme, theme.get(db))
    md, subject = body.body, ""
    if not md and body.event:
        templates = notify.get_templates(db)
        if body.event not in templates:
            raise HTTPException(404, "Unknown email template")
        idea = notify.sample_idea(db, body.event)
        if idea:
            pv = notify.preview(db, idea, body.event, notify.latest_reason(idea))
            md, subject = pv["body"], pv["subject"]
    html, _imgs = theme.render(db, md or SAMPLE, t, inline_images=False, force=True,
                               hackathon_name=notify.get_config(db).get("hackathon_name") or "")
    return {"html": html, "subject": subject or "Congratulations! Your idea is shortlisted", "warnings": theme.warnings(t)}


# ---------------- public (teams' pages) ----------------
@public.get("")
def public_theme(db: Session = Depends(get_db)):
    return theme.public(db)


@public.get("/image/{kind}")
def public_image(kind: str, db: Session = Depends(get_db)):
    if kind not in theme.IMAGES or not theme.get(db)["enabled"]:
        raise HTTPException(404, "No image")
    got = theme.image_bytes(db, kind)
    if not got:
        raise HTTPException(404, "No image")
    data, mime = got
    return Response(content=data, media_type=mime)
