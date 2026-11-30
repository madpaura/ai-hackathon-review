"""Image understanding for extracted documents.

extract -> images saved + filtered (icons, blanks, duplicates) -> vision model explains
each meaningful image (kind, intent, description, text, key data, evidence value)
-> descriptions are written inline where the image sat -> the wiki sees them.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import concurrency, settings_store
from ..db import SessionLocal
from ..llm.base import LLMError
from ..llm.factory import get_vision_llm
from ..models import Attachment, ImageAsset
from . import jobs, prompts
from .attachments import idea_dir
from .extractors.base import MARKER_RE, ExtractResult, normalize

log = logging.getLogger(__name__)


def register_images(db: Session, att: Attachment, res: ExtractResult) -> None:
    """Persist images from an extraction result and decide which ones need the vision model."""
    for old in db.scalars(select(ImageAsset).where(ImageAsset.attachment_id == att.id)):
        if old.path:
            Path(old.path).unlink(missing_ok=True)
        db.delete(old)
    db.flush()
    min_px = int(settings_store.get("image_min_px", db) or 80)
    limit = int(settings_store.get("image_max_per_doc", db) or 25)
    out_dir = idea_dir(att.idea_id) / "images"
    out_dir.mkdir(exist_ok=True)
    seen: set[str] = set()
    analysed = 0
    for idx, img in enumerate(res.images):
        n = normalize(img, min_px=min_px)
        asset = ImageAsset(attachment_id=att.id, idea_id=att.idea_id, idx=idx, sha256=n.sha256, location=img.location,
                           context=img.context[:1000], source=img.source, width=n.width, height=n.height, mime=n.mime)
        if n.skip_reason:
            asset.status, asset.skip_reason = "skipped", n.skip_reason
        elif n.sha256 in seen:
            asset.status, asset.skip_reason = "duplicate", "same image appears earlier in this document"
        else:
            seen.add(n.sha256)
            ext = "png" if n.mime == "image/png" else "jpg"
            path = out_dir / f"a{att.id}_{idx}.{ext}"
            path.write_bytes(n.data)
            asset.path = str(path)
            if analysed >= limit:
                asset.status, asset.skip_reason = "skipped", f"over the per-document limit of {limit} images"
            else:
                analysed += 1
        db.add(asset)
    att.raw_md = res.markdown
    att.meta = {**(att.meta or {}), "images_found": len(res.images), "extract_notes": res.notes}
    db.flush()


def _describe_one(asset_id: int, filename: str, label: str) -> None:
    llm = get_vision_llm()
    with SessionLocal() as db:
        a = db.get(ImageAsset, asset_id)
        pv = prompts.active(db, "image_describe")
        # cache: the same picture (e.g. an architecture diagram reused across docs) is described once
        cached = db.scalar(select(ImageAsset).where(ImageAsset.sha256 == a.sha256, ImageAsset.status == "described",
                                                    ImageAsset.prompt_version == label, ImageAsset.id != a.id).limit(1))
        if cached:
            for f in ("kind", "title", "intent", "description", "text_in_image", "key_data", "supports_claims",
                      "relevance", "model", "prompt_version"):
                setattr(a, f, getattr(cached, f))
            a.status, a.error = "described", ""
            db.commit()
            return
        user = prompts.render(pv.template, filename=filename, location=a.location or "unknown",
                              context=a.context or "none", source="scanned page" if a.source == "page_render" else "embedded image")
        try:
            data = llm.vision_json(pv.system, user, [(Path(a.path).read_bytes(), a.mime)], prompts.IMAGE_SCHEMA,
                                   task="image_describe", max_tokens=8000 if a.source == "page_render" else 3000,
                                   ctx={"width": a.width, "height": a.height, "location": a.location,
                                        "context": a.context, "source": a.source})
        except NotImplementedError as e:
            a.status, a.error = "failed", f"{e}. Pick a vision-capable provider in Admin > Extraction."
            db.commit()
            return
        except (LLMError, OSError) as e:
            a.status, a.error = "failed", str(e)[:500]
            db.commit()
            return
        a.kind = data.get("kind") or "other"
        a.title = (data.get("title") or "")[:300]
        a.intent, a.description = data.get("intent") or "", data.get("description") or ""
        a.text_in_image = data.get("text_in_image") or ""
        a.key_data = data.get("key_data") or []
        a.supports_claims = data.get("supports_claims") or ""
        a.relevance = data.get("relevance") or "medium"
        a.model, a.prompt_version = llm.label, label
        a.status, a.error = "described", ""
        if a.relevance == "decorative" or a.kind == "logo_or_decorative":
            a.status, a.skip_reason = "skipped", "judged decorative by the vision model"
        db.commit()


def describe_pending(db: Session, att: Attachment, force: bool = False) -> None:
    mode = settings_store.get("image_mode", db) or "vision"
    if mode == "off":
        return
    label = prompts.active(db, "image_describe").label
    q = select(ImageAsset).where(ImageAsset.attachment_id == att.id, ImageAsset.path != "")
    todo = [a.id for a in db.scalars(q) if a.status in ("pending", "failed")
            or (a.status == "described" and (force or a.prompt_version != label))]
    if not todo:
        return
    db.commit()  # release the write lock before slow model calls
    # The vision limiter caps calls server-wide; this pool only lets one document use its share.
    with ThreadPoolExecutor(max_workers=min(len(todo), concurrency.value("vision_max_concurrent"))) as pool:
        list(pool.map(jobs.carry(lambda i: _describe_one(i, att.filename, label)), todo))
    db.expire_all()


def _block(a: ImageAsset) -> str:
    if a.status == "described":
        lines = [f"> **Figure ({a.location}): {a.title or a.kind}** · {a.kind.replace('_', ' ')} · relevance: {a.relevance}"]
        if a.intent:
            lines.append(f"> *Intent:* {a.intent}")
        if a.description:
            lines.append(f"> *Shows:* {a.description}")
        if a.key_data:
            lines.append("> *Key data:* " + "; ".join(a.key_data))
        if a.supports_claims:
            lines.append(f"> *Evidence value:* {a.supports_claims}")
        out = "\n".join(lines)
        if a.text_in_image.strip():
            if a.source == "page_render":
                out += f"\n\n**Transcribed text ({a.location}):**\n\n{a.text_in_image.strip()}"
            else:
                out += "\n> *Text in image:* " + a.text_in_image.strip().replace("\n", " ")[:1500]
        return "\n\n" + out + "\n\n"
    if a.status == "duplicate" or (a.status == "skipped" and ("small" in a.skip_reason or "blank" in a.skip_reason
                                                               or "decorative" in a.skip_reason)):
        return ""
    reason = a.error or a.skip_reason or "not analysed"
    return f"\n\n_[Image at {a.location}: not analysed ({reason})]_\n\n"


def image_counts(db: Session, att_id: int) -> dict[str, int]:
    rows = [a.status for a in db.scalars(select(ImageAsset).where(ImageAsset.attachment_id == att_id))]
    return {"total": len(rows), "described": rows.count("described"), "failed": rows.count("failed")}


def enrich(db: Session, att: Attachment) -> None:
    """Rebuild extracted_md from raw_md, replacing each image marker with its description."""
    if not att.raw_md:
        return
    assets = {a.idx: a for a in db.scalars(select(ImageAsset).where(ImageAsset.attachment_id == att.id))}
    def sub(m):
        a = assets.get(int(m.group(1)))
        return _block(a) if a else ""
    att.extracted_md = MARKER_RE.sub(sub, att.raw_md).strip()
    described = [a for a in assets.values() if a.status == "described"]
    att.meta = {**(att.meta or {}), "images_described": len(described),
                "images_skipped": sum(a.status in ("skipped", "duplicate") for a in assets.values()),
                "images_failed": sum(a.status == "failed" for a in assets.values())}


def asset_out(a: ImageAsset) -> dict:
    return {"id": a.id, "attachment_id": a.attachment_id, "idx": a.idx, "location": a.location, "source": a.source,
            "width": a.width, "height": a.height, "status": a.status, "skip_reason": a.skip_reason, "kind": a.kind,
            "title": a.title, "intent": a.intent, "description": a.description, "text_in_image": a.text_in_image,
            "key_data": a.key_data, "supports_claims": a.supports_claims, "relevance": a.relevance,
            "model": a.model, "error": a.error, "has_file": bool(a.path)}
