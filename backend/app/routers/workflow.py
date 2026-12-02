"""Reviewer assignments, scoring runs (trial re-scores and comparison) and the theme list."""
from __future__ import annotations

from collections import Counter, defaultdict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import settings_store
from ..auth import get_current_user, require_admin, require_reviewer
from ..db import get_db
from ..models import AuditEvent, Idea, Review, ReviewAssignment, ScoringRun, User
from ..services import jobs, panel, runs, taxonomy

router = APIRouter(prefix="/api", tags=["workflow"])


# ---------------- reviewer assignments ----------------
class AssignIn(BaseModel):
    idea_ids: list[int] = Field(min_length=1, max_length=5000)
    user_ids: list[int] = Field(min_length=1, max_length=200)
    mode: str = "each"  # each: every reviewer gets every idea | spread: per_idea reviewers each, load-balanced
    per_idea: int = Field(default=2, ge=1, le=20)
    replace: bool = False  # drop the ideas' existing assignments first
    phase: int = 1


def _reviewers(db: Session, ids: list[int]) -> list[User]:
    users = list(db.scalars(select(User).where(User.id.in_(ids))))
    bad = [u.username for u in users if u.role not in ("admin", "reviewer") or not u.active]
    if bad:
        raise HTTPException(400, f"Not active reviewers: {', '.join(bad)}")
    if len(users) != len(set(ids)):
        raise HTTPException(400, "Unknown reviewer id")
    return users


@router.post("/assignments")
def assign(body: AssignIn, db: Session = Depends(get_db), admin: User = Depends(require_reviewer)):
    if body.mode not in ("each", "spread"):
        raise HTTPException(400, "mode must be 'each' or 'spread'")
    users = _reviewers(db, body.user_ids)
    ideas = list(db.scalars(select(Idea).where(Idea.id.in_(body.idea_ids)).order_by(Idea.id)))
    coi = bool(settings_store.get("coi_enforced", db))
    if body.replace:
        db.execute(delete(ReviewAssignment).where(ReviewAssignment.idea_id.in_([i.id for i in ideas]),
                                                  ReviewAssignment.phase == body.phase))
    existing = set(db.execute(select(ReviewAssignment.idea_id, ReviewAssignment.user_id)
                              .where(ReviewAssignment.phase == body.phase)).all())
    load = Counter(uid for _, uid in existing)
    created: list[tuple[int, int]] = []
    conflicts: list[dict] = []
    short: list[str] = []
    for idea in ideas:
        allowed = []
        for u in users:
            if coi and panel.is_conflicted(u, idea):
                conflicts.append({"idea": idea.project_id, "reviewer": u.username})
            else:
                allowed.append(u)
        if body.mode == "each":
            picks = [u for u in allowed if (idea.id, u.id) not in existing]
        else:
            have = sum(1 for u in allowed if (idea.id, u.id) in existing)
            free = sorted((u for u in allowed if (idea.id, u.id) not in existing), key=lambda u: (load[u.id], u.id))
            picks = free[:max(0, body.per_idea - have)]
            if have + len(picks) < body.per_idea:
                short.append(idea.project_id)
        for u in picks:
            db.add(ReviewAssignment(idea_id=idea.id, user_id=u.id, phase=body.phase, assigned_by=admin.username))
            existing.add((idea.id, u.id))
            load[u.id] += 1
            created.append((idea.id, u.id))
    db.add(AuditEvent(actor_name=admin.username, action="assignments.create",
                      details={"ideas": len(ideas), "reviewers": [u.username for u in users], "mode": body.mode,
                               "per_idea": body.per_idea, "replace": body.replace, "created": len(created)}))
    db.commit()
    names = {u.id: u.username for u in users}
    per_user = Counter(names[uid] for _, uid in created)
    return {"created": len(created), "per_reviewer": dict(per_user), "conflicts_skipped": conflicts[:50],
            "conflicts": len(conflicts), "under_assigned": short[:50], "under_assigned_count": len(short)}


class UnassignIn(BaseModel):
    idea_ids: list[int] = Field(min_length=1, max_length=5000)
    user_ids: list[int] | None = None  # None = everyone
    phase: int = 1


@router.post("/assignments/remove")
def unassign(body: UnassignIn, db: Session = Depends(get_db), admin: User = Depends(require_reviewer)):
    q = delete(ReviewAssignment).where(ReviewAssignment.idea_id.in_(body.idea_ids), ReviewAssignment.phase == body.phase)
    if body.user_ids:
        q = q.where(ReviewAssignment.user_id.in_(body.user_ids))
    n = db.execute(q).rowcount
    db.add(AuditEvent(actor_name=admin.username, action="assignments.remove",
                      details={"ideas": len(body.idea_ids), "user_ids": body.user_ids, "removed": n}))
    db.commit()
    return {"removed": n}


@router.get("/assignments/summary")
def assignment_summary(phase: int = 1, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    rows = db.execute(select(ReviewAssignment.user_id, ReviewAssignment.idea_id)
                      .where(ReviewAssignment.phase == phase)).all()
    done = set(db.execute(select(Review.user_id, Review.idea_id)
                          .where(Review.phase == phase, Review.submitted.is_(True))).all())
    by_user: dict[int, list[int]] = defaultdict(list)
    for uid, iid in rows:
        by_user[uid].append(iid)
    users = {u.id: u for u in db.scalars(select(User))}
    out = []
    for uid, iids in by_user.items():
        u = users.get(uid)
        n_done = sum((uid, i) in done for i in iids)
        out.append({"user_id": uid, "username": u.username if u else "?", "name": u.full_name if u else "",
                    "assigned": len(iids), "done": n_done, "pending": len(iids) - n_done})
    return sorted(out, key=lambda r: r["username"])


def assignments_by_idea(db: Session, phase: int = 1) -> dict[int, list[ReviewAssignment]]:
    out: dict[int, list[ReviewAssignment]] = defaultdict(list)
    for a in db.scalars(select(ReviewAssignment).where(ReviewAssignment.phase == phase)):
        out[a.idea_id].append(a)
    return out


# ---------------- scoring runs ----------------
class RunIn(BaseModel):
    name: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=4000)
    prompt_version: int
    idea_ids: list[int] | None = None
    reuse: bool = True


@router.get("/runs")
def list_runs(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return [runs.run_out(r) for r in db.scalars(select(ScoringRun).order_by(ScoringRun.id.desc()))]


@router.post("/runs")
def create_run(body: RunIn, db: Session = Depends(get_db), admin: User = Depends(require_reviewer)):
    busy = db.scalar(select(ScoringRun).where(ScoringRun.status.in_(["queued", "running", "paused"])))
    if busy:
        raise HTTPException(409, f"Run {busy.id} is {'paused' if busy.status == 'paused' else 'still in progress'}; "
                                 "resume or cancel it first (Jobs)")
    try:
        run = runs.create(db, name=body.name, notes=body.notes, prompt_version=body.prompt_version,
                          idea_ids=body.idea_ids, reuse=body.reuse, actor=admin.username)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    db.add(AuditEvent(actor_name=admin.username, action="run.create", target=run.prompt_label,
                      details={"run_id": run.id, "name": run.name}))
    db.commit()
    return runs.run_out(run)


@router.get("/runs/compare")
def compare_runs(ids: str, db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    try:
        run_ids = list(dict.fromkeys(int(x) for x in ids.split(",") if x.strip()))
    except ValueError as e:
        raise HTTPException(400, "ids must be comma-separated run ids (0 = live scores)") from e
    if not 1 <= len(run_ids) <= 6:
        raise HTTPException(400, "Compare between 1 and 6 runs")
    return runs.compare(db, run_ids)


@router.post("/runs/{run_id}/apply")
def apply_run(run_id: int, db: Session = Depends(get_db), admin: User = Depends(require_reviewer)):
    try:
        out = runs.apply(db, run_id, admin.username)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    db.add(AuditEvent(actor_name=admin.username, action="run.apply", details={"run_id": run_id, **out}))
    db.commit()
    job = jobs.submit("analytics", {}, admin.username)
    return {**out, "analytics_job": job.id}


@router.delete("/runs/{run_id}")
def delete_run(run_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    run = db.get(ScoringRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if run.status in ("queued", "running", "paused"):
        raise HTTPException(409, "Cancel the run before deleting it")
    db.delete(run)
    db.add(AuditEvent(actor_name=admin.username, action="run.delete", details={"run_id": run_id, "name": run.name}))
    db.commit()
    return {"ok": True}


# ---------------- themes ----------------
class Theme(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)


class TaxonomyIn(BaseModel):
    mode: str = "taxonomy"
    categories: list[Theme] = Field(default_factory=list, max_length=60)
    reclassify: bool = True


@router.get("/taxonomy")
def get_taxonomy(db: Session = Depends(get_db), _: User = Depends(get_current_user)):
    return {"mode": settings_store.get("clustering_mode", db) or "taxonomy", "categories": taxonomy.get_taxonomy(db),
            "default": taxonomy.DEFAULT_TAXONOMY,
            "counts": dict(Counter(i.cluster_label or taxonomy.UNCLASSIFIED
                                   for i in db.scalars(select(Idea).where(Idea.status != "WITHDRAWN"))))}


@router.put("/taxonomy")
def put_taxonomy(body: TaxonomyIn, db: Session = Depends(get_db), admin: User = Depends(require_reviewer)):
    if body.mode not in ("taxonomy", "auto"):
        raise HTTPException(400, "mode must be 'taxonomy' or 'auto'")
    names = [c.name.strip() for c in body.categories]
    if body.mode == "taxonomy" and len(names) < 2:
        raise HTTPException(400, "Define at least two themes")
    dupes = [n for n, k in Counter(n.lower() for n in names).items() if k > 1]
    if dupes:
        raise HTTPException(400, f"Duplicate theme names: {', '.join(dupes)}")
    if any(n.lower() in (taxonomy.OTHER.lower(), taxonomy.UNCLASSIFIED.lower()) for n in names):
        raise HTTPException(400, f"'{taxonomy.OTHER}' and '{taxonomy.UNCLASSIFIED}' are added automatically")
    settings_store.set_many(db, {"clustering_mode": body.mode,
                                 "taxonomy": [{"name": c.name.strip(), "description": c.description.strip()}
                                              for c in body.categories]})
    db.add(AuditEvent(actor_name=admin.username, action="taxonomy.update",
                      details={"mode": body.mode, "themes": names}))
    db.commit()
    job_id = jobs.submit("analytics", {}, admin.username).id if body.reclassify else None
    return {**get_taxonomy(db, admin), "job_id": job_id}
