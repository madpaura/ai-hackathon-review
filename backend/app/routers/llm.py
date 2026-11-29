"""Admin > AI models: LLM connections (full base URL + key), live model lists, role assignment."""
from __future__ import annotations

import io
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import concurrency, settings_store
from ..auth import require_admin
from ..db import get_db
from ..llm import connections as cx
from ..llm.base import LLMError
from ..llm.factory import LLM, _resolve, embedding_provider
from ..models import AuditEvent, LLMConnection, User

router = APIRouter(prefix="/api/llm", tags=["llm"])
ROLE_KEYS = {"llm_connection_id": "Scoring & evaluation", "vision_connection_id": "Vision (images)",
             "embedding_connection_id": "Embeddings (clustering)"}


def _roles_using(db: Session, conn_id: int) -> list[str]:
    return [label for key, label in ROLE_KEYS.items() if str(settings_store.get(key, db) or "") == str(conn_id)]


def conn_out(db: Session, c: LLMConnection) -> dict:
    meta = cx.KINDS.get(c.kind, {})
    return {"id": c.id, "name": c.name, "kind": c.kind, "kind_label": meta.get("label", c.kind), "base_url": c.base_url,
            "effective_url": c.base_url or meta.get("default_url", ""), "api_version": c.api_version,
            "json_mode": c.json_mode, "enabled": c.enabled, "notes": c.notes,
            "key_set": bool(c.api_key_enc), "env_key": bool(meta.get("key_env")) and bool(__import__("os").getenv(meta["key_env"])),
            "used_by": _roles_using(db, c.id)}


@router.get("/kinds")
def kinds(_: User = Depends(require_admin)):
    return cx.KINDS


@router.get("/connections")
def list_connections(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return [conn_out(db, c) for c in db.scalars(select(LLMConnection).order_by(LLMConnection.name))]


class ConnIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str
    base_url: str = ""
    api_key: str = ""            # write-only; blank on update = keep
    clear_api_key: bool = False
    api_version: str = ""
    json_mode: str = "auto"
    enabled: bool = True
    notes: str = ""


def _validate(body: ConnIn) -> str:
    if body.kind not in cx.KINDS:
        raise HTTPException(400, f"kind must be one of {list(cx.KINDS)}")
    if body.json_mode not in ("auto", "json_schema", "json_object"):
        raise HTTPException(400, "json_mode must be auto, json_schema or json_object")
    try:
        url = cx.normalize_url(body.kind, body.base_url)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if cx.KINDS[body.kind]["url_required"] and not url:
        raise HTTPException(400, f"{cx.KINDS[body.kind]['label']} needs a base URL")
    return url


@router.post("/connections")
def create_connection(body: ConnIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    url = _validate(body)
    if db.scalar(select(LLMConnection.id).where(LLMConnection.name == body.name)):
        raise HTTPException(409, f"A connection named '{body.name}' exists")
    c = LLMConnection(name=body.name, kind=body.kind, base_url=url, api_version=body.api_version,
                      json_mode=body.json_mode, enabled=body.enabled, notes=body.notes)
    cx.set_key(c, body.api_key)
    db.add(c)
    db.add(AuditEvent(actor_name=user.username, action="llm.connection.create", target=body.name,
                      details={"kind": body.kind, "base_url": url}))
    db.commit()
    return conn_out(db, c)


@router.patch("/connections/{conn_id}")
def update_connection(conn_id: int, body: ConnIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = db.get(LLMConnection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    url = _validate(body)
    if body.name != c.name and db.scalar(select(LLMConnection.id).where(LLMConnection.name == body.name)):
        raise HTTPException(409, f"A connection named '{body.name}' exists")
    if not body.enabled and _roles_using(db, c.id):
        raise HTTPException(409, f"In use by: {', '.join(_roles_using(db, c.id))}. Reassign those roles first.")
    c.name, c.kind, c.base_url, c.api_version = body.name, body.kind, url, body.api_version
    c.json_mode, c.enabled, c.notes = body.json_mode, body.enabled, body.notes
    if body.api_key:
        cx.set_key(c, body.api_key)
    elif body.clear_api_key:
        cx.set_key(c, "")
    db.add(AuditEvent(actor_name=user.username, action="llm.connection.update", target=c.name,
                      details={"kind": c.kind, "base_url": url, "key_changed": bool(body.api_key or body.clear_api_key)}))
    db.commit()
    return conn_out(db, c)


@router.delete("/connections/{conn_id}")
def delete_connection(conn_id: int, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    c = db.get(LLMConnection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    if used := _roles_using(db, c.id):
        raise HTTPException(409, f"In use by: {', '.join(used)}. Reassign those roles first.")
    db.delete(c)
    db.add(AuditEvent(actor_name=user.username, action="llm.connection.delete", target=c.name))
    db.commit()
    return {"ok": True}


class ProbeIn(ConnIn):
    id: int | None = None
    name: str = "probe"


@router.post("/probe")
def probe(body: ProbeIn, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    """Test a connection form before (or after) saving: reachability, auth and how many models it reports."""
    url = _validate(body)
    saved = db.get(LLMConnection, body.id) if body.id else None
    key = body.api_key or (cx.get_key(saved) if saved and not body.clear_api_key else "")
    tmp = LLMConnection(name=body.name, kind=body.kind, base_url=url, api_version=body.api_version, json_mode=body.json_mode)
    return cx.probe(tmp, api_key=key)


@router.get("/connections/{conn_id}/models")
def models(conn_id: int, refresh: bool = False, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    c = db.get(LLMConnection, conn_id)
    if not c:
        raise HTTPException(404, "Connection not found")
    try:
        return {"models": cx.list_models(c, refresh=refresh)}
    except LLMError as e:
        return {"models": [], "error": str(e)}


# ---------------- roles ----------------
@router.get("/roles")
def get_roles(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    g = lambda k: settings_store.get(k, db)  # noqa: E731
    return {
        "text": {"connection_id": g("llm_connection_id"), "model": g("llm_model") or "", "fast_model": g("llm_model_fast") or ""},
        "vision": {"connection_id": g("vision_connection_id"), "model": g("vision_model") or ""},
        "embedding": {"connection_id": g("embedding_connection_id"), "model": g("embedding_model") or ""},
        "effort": g("llm_effort") or "medium", "image_mode": g("image_mode") or "vision",
    }


class RoleIn(BaseModel):
    connection_id: int | None = None
    model: str = ""
    fast_model: str = ""


class RolesIn(BaseModel):
    text: RoleIn
    vision: RoleIn
    embedding: RoleIn
    effort: str = "medium"


@router.get("/parallel")
def get_parallel(_: User = Depends(require_admin)):
    """Current parallelism limits, live usage (calls in flight / waiting) and recent provider throttling."""
    return concurrency.status()


@router.put("/parallel")
def put_parallel(body: dict[str, int], db: Session = Depends(get_db), user: User = Depends(require_admin)):
    clean: dict[str, int] = {}
    for k, v in body.items():
        if k not in concurrency.LIMITS:
            raise HTTPException(400, f"Unknown setting '{k}'")
        label, lo, hi = concurrency.LIMITS[k]
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise HTTPException(400, f"{label} must be a whole number from {lo} to {hi}")
        clean[k] = v
    settings_store.set_many(db, clean)
    db.add(AuditEvent(actor_name=user.username, action="llm.parallel", details=clean))
    db.commit()
    concurrency.invalidate()  # running jobs pick the new limits up within a second
    return concurrency.status()


@router.put("/roles")
def put_roles(body: RolesIn, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    def check(cid, role, need_embed=False):
        if cid is None:
            return None
        c = db.get(LLMConnection, cid)
        if not c:
            raise HTTPException(400, f"{role}: connection {cid} not found")
        if not c.enabled:
            raise HTTPException(400, f"{role}: connection '{c.name}' is disabled")
        if need_embed and c.kind not in cx.EMBEDDING_CAPABLE:
            raise HTTPException(400, f"{role}: '{c.name}' ({c.kind}) has no embeddings API")
        return c
    if body.text.connection_id is None:
        raise HTTPException(400, "Choose a connection for scoring & evaluation")
    t = check(body.text.connection_id, "Scoring")
    if t.kind in ("ollama", "openai_compatible", "azure") and not body.text.model:
        raise HTTPException(400, f"Scoring: choose a model for '{t.name}'")
    v = check(body.vision.connection_id, "Vision")
    if v and v.kind in ("ollama", "openai_compatible", "azure") and not body.vision.model:
        raise HTTPException(400, f"Vision: choose a model for '{v.name}'")
    e = check(body.embedding.connection_id, "Embeddings", need_embed=True)
    if e and not body.embedding.model:
        raise HTTPException(400, f"Embeddings: choose a model for '{e.name}'")
    if body.effort not in ("low", "medium", "high", "xhigh", "max"):
        raise HTTPException(400, "effort must be low|medium|high|xhigh|max")
    values = {"llm_connection_id": body.text.connection_id, "llm_model": body.text.model,
              "llm_model_fast": body.text.fast_model, "vision_connection_id": body.vision.connection_id,
              "vision_model": body.vision.model, "embedding_connection_id": body.embedding.connection_id,
              "embedding_model": body.embedding.model, "llm_effort": body.effort,
              "llm_provider": t.kind if t.kind in ("anthropic", "openai", "azure", "ollama", "mock") else "openai"}
    from ..models import AppSetting
    for k, val in values.items():  # explicit None must clear (set_many would keep env fallback)
        row = db.get(AppSetting, k)
        if row:
            row.value = val
        else:
            db.add(AppSetting(key=k, value=val))
    db.add(AuditEvent(actor_name=user.username, action="llm.roles", details=values))
    db.commit()
    return get_roles(db, user)


def _test_png() -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (480, 200), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([20, 60, 180, 140], outline="#2952d9", width=4)
    d.rectangle([300, 60, 460, 140], outline="#2952d9", width=4)
    d.line([180, 100, 300, 100], fill="black", width=4)
    try:
        f = ImageFont.load_default(size=22)
    except TypeError:
        f = ImageFont.load_default()
    d.text((45, 88), "Tickets", fill="black", font=f)
    d.text((320, 88), "Classifier", fill="black", font=f)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


@router.post("/roles/{role}/test")
def test_role(role: str, _: User = Depends(require_admin)):
    """Make one real, tiny call with the saved role settings."""
    t0 = time.time()
    try:
        if role == "text":
            llm = LLM(_resolve("text"))
            data = llm.json("You are a health check.", "Return ok=true and the word 'ready' in note.",
                            {"type": "object", "properties": {"ok": {"type": "boolean"}, "note": {"type": "string"}},
                             "required": ["ok", "note"], "additionalProperties": False}, task="health", max_tokens=2000)
            return {"ok": True, "label": llm.label, "response": data, "ms": int((time.time() - t0) * 1000)}
        if role == "vision":
            from ..services import prompts
            llm = LLM(_resolve("vision"))
            data = llm.vision_json("You describe images.", "Describe this diagram.", [(_test_png(), "image/png")],
                                   prompts.IMAGE_SCHEMA, task="health_vision", max_tokens=3000,
                                   ctx={"width": 480, "height": 200, "location": "test", "context": "diagram"})
            return {"ok": True, "label": llm.label, "response": {k: data.get(k) for k in ("kind", "title", "description", "text_in_image")},
                    "ms": int((time.time() - t0) * 1000)}
        if role == "embedding":
            p, label = embedding_provider()
            if p is None:
                return {"ok": True, "label": "local TF-IDF (offline)", "response": {"dimensions": "computed per corpus"}, "ms": 0}
            vec = p.embed(["hackathon idea about support ticket routing"])[0]
            return {"ok": True, "label": label, "response": {"dimensions": len(vec)}, "ms": int((time.time() - t0) * 1000)}
    except NotImplementedError as e:
        return {"ok": False, "error": str(e)}
    except (LLMError, Exception) as e:  # noqa: BLE001 — report any failure to the admin
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:600]}
    raise HTTPException(404, "role must be text, vision or embedding")
