"""Scoring runs: re-score ideas with a chosen prompt version without touching live scores, compare
runs with each other and with the panel's judgement, then promote the best run to live.

Run id 0 is the virtual "Live" run: the scores currently shown everywhere in the app.
Negative ids are external sources (scores imported from another review system): -3 = source 3.
"""
from __future__ import annotations

import logging
import math
import statistics

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import concurrency, settings_store
from ..db import SessionLocal
from ..llm.factory import get_llm
from ..models import AIAssessment, ExternalSource, Idea, PromptVersion, ScoringRun, now
from . import external, jobs, panel, phase1, prompts

log = logging.getLogger(__name__)
LIVE = 0
DECIDED = {"SHORTLISTED": 1, "AWAITING_FINAL": 1, "FINAL_SUBMITTED": 1, "AI_EVALUATED": 1, "IN_FINAL_REVIEW": 1,
           "WINNER": 1, "FINALIST": 1, "NOT_SELECTED": 1, "REJECTED": 0}


def run_out(r: ScoringRun) -> dict:
    return {"id": r.id, "name": r.name, "notes": r.notes, "prompt_version": r.prompt_version,
            "prompt_label": r.prompt_label, "model": r.model, "rubric": r.rubric,
            "scope": len(r.idea_ids) if r.idea_ids else "all", "reuse": r.reuse, "status": r.status,
            "job_id": r.job_id, "scored": r.scored, "failed": r.failed, "created_by": r.created_by,
            "created_at": r.created_at.isoformat(), "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            "applied_at": r.applied_at.isoformat() if r.applied_at else None, "applied_by": r.applied_by}


def create(db: Session, *, name: str, notes: str, prompt_version: int, idea_ids: list[int] | None, reuse: bool,
           actor: str) -> ScoringRun:
    pv = prompts.get_version(db, "score_phase1", prompt_version)
    llm = get_llm()
    run = ScoringRun(name=name.strip() or f"v{pv.version} run", notes=notes, prompt_version=pv.version,
                     prompt_label=pv.label, model=llm.label, idea_ids=idea_ids or None, reuse=reuse,
                     rubric=[{"key": c.key, "name": c.name, "weight": c.weight} for c in prompts.criteria(db, 1)],
                     created_by=actor)
    db.add(run)
    db.commit()
    job = jobs.submit("scoring_run", {"run_id": run.id}, actor)
    run.job_id = job.id
    db.commit()
    return run


def _score_one(run_id: int, idea_id: int, version: int, reuse: bool) -> str | None:
    with SessionLocal() as db:
        idea = db.get(Idea, idea_id)
        if idea is None:
            return "missing"
        pv = db.scalar(select(PromptVersion).where(PromptVersion.key == "score_phase1", PromptVersion.version == version))
        try:
            phase1.score_idea(db, idea, get_llm(), system=pv.system, template=pv.template, version_label=pv.label,
                              dry_run=True, run_id=run_id, reuse=reuse)
            db.commit()
        except Exception as e:  # noqa: BLE001 — one idea failing must not stop the run
            db.rollback()
            log.warning("run %s: idea %s failed: %s", run_id, idea_id, e)
            return f"{type(e).__name__}: {e}"
    return None


@jobs.register("scoring_run")
def job_scoring_run(ctx: jobs.JobContext) -> dict:
    run_id = int(ctx.params["run_id"])
    with SessionLocal() as db:
        run = db.get(ScoringRun, run_id)
        run.status = "running"
        q = select(Idea.id).where(Idea.status != "WITHDRAWN")
        if run.idea_ids:
            q = q.where(Idea.id.in_(run.idea_ids))
        ids = list(db.scalars(q.order_by(Idea.id)))
        version, reuse = run.prompt_version, run.reuse
        db.commit()
    ctx.set_total(len(ids), f"Scoring {len(ids)} ideas with prompt v{version}")
    status = "done"
    r: dict = {"done": 0, "failed": {}}
    try:
        with SessionLocal() as db:
            labels = {i: p for i, p in db.execute(select(Idea.id, Idea.project_id).where(Idea.id.in_(ids)))}
        ctx.log(f"Run {run_id}: {len(ids)} ideas with prompt v{version}"
                + (" (reusing identical earlier results)" if reuse else " (fresh model calls)"))
        r = ctx.run_parallel(lambda i: _score_one(run_id, i, version, reuse), ids,
                             lambda: concurrency.value("parallel_ideas"), "idea", labels=labels)
    except jobs.Cancelled as c:
        status = "paused" if ctx.is_pausing() else "cancelled"
        r = {"done": c.result.get("done", 0), "failed": c.result.get("failed", {})}
        raise
    except Exception:
        status = "failed"
        raise
    finally:
        with SessionLocal() as db:
            run = db.get(ScoringRun, run_id)
            run.status, run.finished_at = status, (None if status == "paused" else now())
            run.failed = len(r.get("failed") or {})
            run.scored = max(0, r.get("done", 0) - run.failed)
            db.commit()
    return {"run_id": run_id, "scored": r["done"] - len(r["failed"]), "failed": r["failed"]}


# ---------------- reading runs ----------------
def run_scores(db: Session, run_id: int) -> dict[int, dict]:
    """{idea_id: {"score", "recommendation", "scores": {crit: n}}} for one run (0 = live, <0 = external source)."""
    if run_id < 0:
        return external.source_scores(db, -run_id)
    if run_id == LIVE:
        out = {}
        for i in db.scalars(select(Idea).where(Idea.ai_score.is_not(None), Idea.status != "WITHDRAWN")):
            out[i.id] = {"score": i.ai_score, "recommendation": i.ai_recommendation,
                         "scores": {k: (v or {}).get("score") for k, v in (i.ai_scores or {}).items() if isinstance(v, dict)}}
        return out
    out = {}
    for a in db.scalars(select(AIAssessment).where(AIAssessment.run_id == run_id).order_by(AIAssessment.id)):
        res = a.result or {}
        out[a.idea_id] = {"score": a.score, "recommendation": res.get("recommendation") or "",
                          "scores": {k: (v or {}).get("score") for k, v in (res.get("scores") or {}).items()
                                     if isinstance(v, dict)}}
    return out


def _rank(vals: list[float]) -> list[float]:
    order = sorted(range(len(vals)), key=lambda k: vals[k])
    ranks = [0.0] * len(vals)
    k = 0
    while k < len(order):
        j = k
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[k]]:
            j += 1
        for m in range(k, j + 1):
            ranks[order[m]] = (k + j) / 2 + 1
        k = j + 1
    return ranks


def _pearson(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3:
        return None
    mx, my = statistics.fmean(x), statistics.fmean(y)
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    if sx == 0 or sy == 0:
        return None
    return round(sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy), 3)


def spearman(x: list[float], y: list[float]) -> float | None:
    return _pearson(_rank(x), _rank(y)) if len(x) >= 3 else None


def _top(scores: dict[int, dict], n: int) -> set[int]:
    ranked = sorted(scores.items(), key=lambda kv: (-(kv[1]["score"] or 0), kv[0]))
    return {iid for iid, _ in ranked[:n]}


def _hist(vals: list[float], width: int = 5) -> list[int]:
    bins = [0] * (100 // width + 1)
    for v in vals:
        bins[min(int(v // width), len(bins) - 1)] += 1
    return bins


def compare(db: Session, run_ids: list[int]) -> dict:
    quota = int(settings_store.get("shortlist_quota", db) or 0)
    stats = panel.panel_stats(db, 1)
    ideas = {i.id: i for i in db.scalars(select(Idea).where(Idea.status != "WITHDRAWN"))}
    runs_meta = {r.id: r for r in db.scalars(select(ScoringRun).where(ScoringRun.id.in_(run_ids)))}
    ext_meta = {-s.id: s for s in db.scalars(select(ExternalSource).where(
        ExternalSource.id.in_([-r for r in run_ids if r < 0])))}
    data = {rid: run_scores(db, rid) for rid in run_ids}
    # ground truth from the panel: human decisions and submitted review averages
    decided = {iid: DECIDED[i.status] for iid, i in ideas.items() if i.status in DECIDED}
    panel_avg = {iid: s["panel_avg"] for iid, s in stats.items() if s.get("panel_avg") is not None}

    summaries = []
    for rid in run_ids:
        sc = {k: v for k, v in data[rid].items() if v["score"] is not None and k in ideas}
        vals = [v["score"] for v in sc.values()]
        n_top = quota or max(1, round(len(sc) * 0.2))
        top = _top(sc, n_top)
        recs = {"SHORTLIST": 0, "CONSIDER": 0, "REJECT": 0}
        for v in sc.values():
            if v["recommendation"] in recs:
                recs[v["recommendation"]] += 1
        common_p = [k for k in sc if k in panel_avg]
        common_d = [k for k in sc if k in decided]
        tp = sum(1 for k in common_d if k in top and decided[k] == 1)
        fp = sum(1 for k in common_d if k in top and decided[k] == 0)
        fn = sum(1 for k in common_d if k not in top and decided[k] == 1)
        tn = sum(1 for k in common_d if k not in top and decided[k] == 0)
        meta = runs_meta.get(rid)
        ext = ext_meta.get(rid)
        summaries.append({
            "id": rid, "external": rid < 0,
            "name": "Live scores" if rid == LIVE else ext.name if ext else meta.name if meta
            else f"External {-rid}" if rid < 0 else f"Run {rid}",
            "prompt_label": "external" if rid < 0 else "" if rid == LIVE else meta.prompt_label if meta else "",
            "model": "" if rid <= LIVE else meta.model if meta else "",
            "scored": len(sc), "mean": round(statistics.fmean(vals), 1) if vals else None,
            "stdev": round(statistics.pstdev(vals), 1) if len(vals) > 1 else None,
            "min": round(min(vals), 1) if vals else None, "max": round(max(vals), 1) if vals else None,
            "histogram": _hist(vals), "recommendations": recs, "top_n": n_top,
            "cut_score": round(sorted(vals, reverse=True)[n_top - 1], 1) if len(vals) >= n_top else None,
            "panel": {
                "ideas_with_reviews": len(common_p),
                "spearman": spearman([sc[k]["score"] for k in common_p], [panel_avg[k] for k in common_p]),
                "mean_abs_gap": round(statistics.fmean(abs(sc[k]["score"] - panel_avg[k]) for k in common_p), 1)
                if common_p else None,
                "decided": len(common_d), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
                "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                "accuracy": round((tp + tn) / len(common_d), 3) if common_d else None,
            },
        })

    pairs = []
    for a_i in range(len(run_ids)):
        for b_i in range(a_i + 1, len(run_ids)):
            a, b = run_ids[a_i], run_ids[b_i]
            common = [k for k in data[a] if k in data[b] and k in ideas
                      and data[a][k]["score"] is not None and data[b][k]["score"] is not None]
            xa = [data[a][k]["score"] for k in common]
            xb = [data[b][k]["score"] for k in common]
            with_rec = [k for k in common if data[a][k]["recommendation"] and data[b][k]["recommendation"]]
            n_top = quota or max(1, round(len(common) * 0.2))
            ta = _top({k: data[a][k] for k in common}, n_top)
            tb = _top({k: data[b][k] for k in common}, n_top)
            pairs.append({
                "a": a, "b": b, "common": len(common), "spearman": spearman(xa, xb),
                "mean_abs_diff": round(statistics.fmean(abs(p - q) for p, q in zip(xa, xb)), 1) if common else None,
                "mean_diff": round(statistics.fmean(q - p for p, q in zip(xa, xb)), 1) if common else None,
                "rec_agreement": round(sum(data[a][k]["recommendation"] == data[b][k]["recommendation"]
                                           for k in with_rec) / len(with_rec), 3) if with_rec else None,
                "top_n": n_top, "top_overlap": len(ta & tb),
                "entered_top": sorted(tb - ta), "left_top": sorted(ta - tb),
            })

    rows = []
    for iid, i in ideas.items():
        cells = {str(rid): data[rid].get(iid) for rid in run_ids}
        if not any(cells.values()):
            continue
        rows.append({"id": iid, "project_id": i.project_id, "title": i.title, "cluster_label": i.cluster_label,
                     "status": i.status, "panel_avg": panel_avg.get(iid), "decided": decided.get(iid),
                     "runs": {k: ({"score": v["score"], "recommendation": v["recommendation"]} if v else None)
                              for k, v in cells.items()}})
    return {"runs": summaries, "pairs": pairs, "ideas": rows, "quota": quota}


def apply(db: Session, run_id: int, actor: str) -> dict:
    """Promote a finished run: its results become the live AI scores and its prompt version becomes active."""
    run = db.get(ScoringRun, run_id)
    if run is None:
        raise ValueError("run not found")
    if run.status != "done":
        raise ValueError("only finished runs can be applied")
    applied = 0
    latest: dict[int, AIAssessment] = {}
    for a in db.scalars(select(AIAssessment).where(AIAssessment.run_id == run_id).order_by(AIAssessment.id)):
        latest[a.idea_id] = a
    for iid, a in latest.items():
        idea = db.get(Idea, iid)
        if idea is None or not a.result:
            continue
        material, _, _ = phase1.score_input(db, idea, "", "", "")
        phase1.apply_result(idea, a.result, run.prompt_label, f"{a.provider}:{a.model}" if a.provider else run.model,
                            material)
        db.add(AIAssessment(idea_id=iid, phase=1, prompt_version=run.prompt_label, provider=a.provider, model=a.model,
                            input_hash=a.input_hash, score=a.score, result=a.result, dry_run=False))
        applied += 1
    prompts.set_active(db, "score_phase1", run.prompt_version, actor)
    run.applied_at, run.applied_by = now(), actor
    db.commit()
    return {"applied": applied, "prompt_version": run.prompt_version}
