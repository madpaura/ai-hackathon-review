"""Theme classification: put every idea into one of the admin's broad categories.

The category list lives in Admin > Prompt Studio > classify_ideas (setting `taxonomy`). Ideas are
sent in batches so the model sees several at once and applies the categories consistently.
Results are cached per idea: only ideas whose text, the category list or the prompt changed are
classified again.
"""
from __future__ import annotations

import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from .. import concurrency, settings_store
from ..db import SessionLocal
from ..llm.base import LLMError
from ..llm.factory import get_llm
from ..models import Idea
from . import fields, jobs, prompts

log = logging.getLogger(__name__)
BATCH = 12
OTHER = "Other"
UNCLASSIFIED = "Unclassified"

DEFAULT_TAXONOMY: list[dict[str, str]] = [
    {"name": "Physical Design, STA, Signoff & Design Enablement",
     "description": "Place & route, floorplanning, timing closure/STA, power/IR/EM, physical verification (DRC/LVS), "
                    "signoff flows, PDK/library and EDA design-enablement automation."},
    {"name": "Post-Silicon Validation, Failure Analysis & Customer Support",
     "description": "Silicon bring-up, lab validation, characterisation, debug of returned parts, failure analysis, "
                    "yield, RMA and field / customer issue triage and support."},
    {"name": "Firmware & Embedded SW Engineering",
     "description": "Firmware, drivers, BSPs, bootloaders, RTOS and embedded software development, porting and test."},
    {"name": "SDLC, Code Intelligence & CI/CD",
     "description": "Code generation and review, refactoring, static analysis, unit-test generation, build systems, "
                    "CI/CD pipelines, release engineering and developer tooling."},
    {"name": "Design Verification & Test Generation",
     "description": "Pre-silicon DV: testbench/UVM generation, stimulus and test-plan generation, coverage closure, "
                    "assertions and formal verification."},
    {"name": "Knowledge Management, Docs & Onboarding",
     "description": "Search and Q&A over internal knowledge, documentation generation, wikis, chatbots for "
                    "engineers, training and onboarding of new joiners."},
    {"name": "Workflow, Project & Productivity Automation",
     "description": "Automating business and engineering workflows, project tracking, reporting, meetings, email, "
                    "ticket handling and general office productivity."},
    {"name": "AI/LLM Infrastructure & On-Device AI Optimization",
     "description": "Platforms for building/serving models, RAG and agent frameworks, MLOps, model compression, "
                    "quantisation and running AI efficiently on our devices or edge hardware."},
    {"name": "Verification Debug & Regression Triage",
     "description": "Automatic analysis of failing simulations and regressions: log/waveform triage, failure "
                    "clustering, root-cause hints and bug filing."},
    {"name": "Emulation & Virtual Platforms",
     "description": "Emulation and FPGA prototyping, virtual platforms/models, hardware-software co-verification "
                    "and pre-silicon software bring-up."},
    {"name": "RTL Design & Implementation",
     "description": "Micro-architecture and RTL coding, RTL generation from specs, lint/CDC/RDC, synthesis "
                    "and design-quality automation."},
    {"name": "Spec & Requirements Intelligence",
     "description": "Understanding, generating, checking and tracing specifications, standards and requirements; "
                    "spec-to-design / spec-to-test consistency."},
    {"name": "Enterprise Infra, Lab & IT Operations",
     "description": "Compute farms, license and storage management, lab equipment and asset management, IT "
                    "helpdesk, infrastructure monitoring and operations."},
    {"name": "People, HR & Wellness",
     "description": "Recruiting, HR processes, performance and skills, employee engagement, wellbeing and "
                    "workplace services."},
    {"name": "Security, Safety & Compliance",
     "description": "Cyber and product security, functional safety (e.g. ISO 26262), export control, legal, "
                    "audit and regulatory compliance."},
    {"name": "Consumer & Smart-Life Applications",
     "description": "End-user or consumer-facing applications and smart-home / smart-life use cases built on our "
                    "products."},
    {"name": "Research, IP & Innovation Management",
     "description": "Patent and IP analysis, research exploration, technology scouting, competitive analysis and "
                    "managing innovation programmes."},
]


def get_taxonomy(db=None) -> list[dict[str, str]]:
    t = settings_store.get("taxonomy", db)
    if not isinstance(t, list) or not t:
        return DEFAULT_TAXONOMY
    out = [{"name": str(c.get("name", "")).strip()[:200], "description": str(c.get("description", "")).strip()}
           for c in t if isinstance(c, dict) and str(c.get("name", "")).strip()]
    return out or DEFAULT_TAXONOMY


def enabled(db=None) -> bool:
    return (settings_store.get("clustering_mode", db) or "taxonomy") == "taxonomy"


def taxonomy_text(tax: list[dict[str, str]]) -> str:
    lines = [f"- {c['name']}: {c['description']}" if c["description"] else f"- {c['name']}" for c in tax]
    return "\n".join(lines + [f"- {OTHER}: none of the above fits well."])


def _idea_card(i: Idea) -> str:
    def cut(s: str, n: int) -> str:
        s = " ".join((s or "").split())
        return s if len(s) <= n else s[:n] + "…"
    parts = [f"Title: {cut(i.title, 160)}"]
    if i.ai_summary:
        parts.append(f"Summary: {cut(i.ai_summary, 700)}")
    parts.append(f"Problem: {cut(fields.primary_text(i), 600)}")
    if users := fields.by_role(i, "users"):
        parts.append(f"Users & process: {cut(users, 300)}")
    for label, v in fields.unroled_long(i)[:3]:
        parts.append(f"{cut(label, 60)}: {cut(v, 300)}")
    kw = ", ".join((i.ai_keywords or [])[:10]) or fields.by_role(i, "keywords")
    if kw:
        parts.append(f"Keywords: {cut(kw, 200)}")
    if cat := fields.by_role(i, "category"):
        parts.append(f"Category chosen by the team: {cut(cat, 120)}")
    return "\n".join(parts)


def _hash(label: str, tax_json: str, card: str) -> str:
    return hashlib.sha256(f"{label}\x00{tax_json}\x00{card}".encode("utf-8", "replace")).hexdigest()


def schema(names: list[str]) -> dict:
    cats = names + [OTHER]
    return {
        "type": "object",
        "properties": {"items": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "id": {"type": "integer"},
                "category": {"type": "string", "enum": cats},
                "secondary": {"type": "string", "enum": cats + [""]},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["id", "category", "secondary", "confidence", "reason"],
            "additionalProperties": False,
        }}},
        "required": ["items"],
        "additionalProperties": False,
    }


def _classify_batch(batch: list[tuple[int, str]], tax: list[dict[str, str]], pv) -> dict[int, dict]:
    names = [c["name"] for c in tax]
    ideas_txt = "\n\n".join(f"### Idea {iid}\n{card}" for iid, card in batch)
    data = get_llm().json(pv.system, prompts.render(pv.template, taxonomy=taxonomy_text(tax), ideas=ideas_txt),
                          schema(names), task="classify_ideas", fast=True,
                          ctx={"taxonomy": tax, "ideas": dict(batch)})
    canon = {n.lower(): n for n in names + [OTHER]}
    out: dict[int, dict] = {}
    for it in data.get("items") or []:
        try:
            iid = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        cat = canon.get(str(it.get("category", "")).strip().lower(), OTHER)
        sec = canon.get(str(it.get("secondary", "")).strip().lower(), "")
        conf = it.get("confidence")
        out[iid] = {"category": cat, "secondary": "" if sec == cat else sec,
                    "confidence": max(0.0, min(1.0, float(conf))) if isinstance(conf, (int, float)) else None,
                    "reason": str(it.get("reason") or "")[:500]}
    return out


def classify(force: bool = False, progress=None) -> dict:
    """Classify all active ideas whose inputs changed. Returns counts."""
    with SessionLocal() as db:
        tax = get_taxonomy(db)
        pv = prompts.active(db, "classify_ideas")
        tax_json = json.dumps(tax, sort_keys=True)
        ideas = list(db.scalars(select(Idea).where(Idea.status != "WITHDRAWN").order_by(Idea.id)))
        todo: list[tuple[int, str]] = []
        hashes: dict[int, str] = {}
        for i in ideas:
            card = _idea_card(i)
            h = _hash(pv.label, tax_json, card)
            hashes[i.id] = h
            if force or i.theme_hash != h or not i.cluster_label:
                todo.append((i.id, card))
    batches = [todo[k:k + BATCH] for k in range(0, len(todo), BATCH)]
    results: dict[int, dict] = {}
    errors: list[str] = []

    def run(b):
        try:
            return _classify_batch(b, tax, pv)
        except LLMError as e:
            errors.append(str(e))
            log.warning("theme classification batch failed: %s", e)
            return {}

    if batches:
        workers = max(1, min(len(batches), concurrency.value("llm_max_concurrent")))
        jobs.job_log(f"Themes: classifying {len(todo)} idea(s) in {len(batches)} batch(es) with {pv.label}; "
                     f"{len(hashes) - len(todo)} unchanged")
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="classify") as pool:
            for r in pool.map(jobs.carry(run), batches):
                results.update(r)
                if progress:
                    progress(len(results), len(todo))
    if todo and not results and errors:
        # Nothing could be classified (provider down, out of credits, bad model...): fail loudly and leave
        # every idea's current theme alone rather than relabelling them all "Unclassified".
        raise LLMError(f"Theme classification failed for all {len(todo)} ideas; themes left unchanged. "
                       f"First error: {errors[0]}")
    with SessionLocal() as db:
        names = [c["name"] for c in tax]
        index = {n: k for k, n in enumerate(names + [OTHER])}
        for i in db.scalars(select(Idea).where(Idea.status != "WITHDRAWN")):
            r = results.get(i.id)
            if r:
                i.cluster_label, i.theme_secondary = r["category"], r["secondary"]
                i.theme_confidence, i.theme_reason, i.theme_hash = r["confidence"], r["reason"], hashes.get(i.id, "")
            elif i.cluster_label not in index:  # never classified, or category since removed/renamed
                i.cluster_label, i.theme_secondary, i.theme_hash = UNCLASSIFIED, "", ""
            i.cluster_id = index.get(i.cluster_label, len(index))
        db.commit()
    return {"classified": len(results), "unchanged": len(hashes) - len(todo),
            "failed": len(todo) - len(results), "errors": errors[:3]}
