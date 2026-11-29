"""Reviewer aggregation: panel averages, calibration, conflict of interest."""
from __future__ import annotations

import re
import statistics
from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Idea, Review, User


def is_conflicted(user: User, idea: Idea) -> bool:
    """A reviewer may not score their own or their team's idea."""
    people = {p.strip().lower() for p in [idea.employee_name, idea.employee_id,
                                          *re.split(r"[,;\n]+", idea.team_members or "")]} - {""}
    # team members are often written "Name (ID)"; index both parts
    for p in list(people):
        m = re.match(r"(.+?)\s*\((.+)\)$", p)
        if m:
            people |= {m.group(1).strip(), m.group(2).strip()}
    if user.employee_id and user.employee_id.strip().lower() in people:
        return True
    if user.full_name and user.full_name.strip().lower() in people:
        return True
    if user.team and idea.team_name and user.team.strip().lower() == idea.team_name.strip().lower():
        return True
    return False


def calibration(db: Session, phase: int) -> dict[int, dict]:
    """Per-reviewer mean/stdev of submitted overall scores, and bias versus the panel."""
    rows = db.execute(select(Review.user_id, Review.overall, Review.idea_id)
                      .where(Review.phase == phase, Review.submitted.is_(True), Review.overall.is_not(None))).all()
    by_user: dict[int, list[float]] = defaultdict(list)
    by_idea: dict[int, list[float]] = defaultdict(list)
    for uid, ov, iid in rows:
        by_user[uid].append(ov)
        by_idea[iid].append(ov)
    idea_mean = {i: statistics.fmean(v) for i, v in by_idea.items()}
    bias: dict[int, list[float]] = defaultdict(list)
    for uid, ov, iid in rows:
        if len(by_idea[iid]) > 1:
            bias[uid].append(ov - idea_mean[iid])
    return {uid: {"count": len(v), "mean": round(statistics.fmean(v), 1),
                  "stdev": round(statistics.pstdev(v), 1) if len(v) > 1 else 0.0,
                  "bias": round(statistics.fmean(bias[uid]), 1) if bias[uid] else 0.0}
            for uid, v in by_user.items()}


def panel_stats(db: Session, phase: int, me: User | None = None) -> dict[int, dict]:
    """Per idea: avg, stdev, count, recommendations tally, my review, ai-human gap."""
    normalize = bool(settings_store.get("normalize_reviewers", db))
    reviews = list(db.scalars(select(Review).where(Review.phase == phase)))
    submitted = [r for r in reviews if r.submitted and r.overall is not None]
    cal = calibration(db, phase) if normalize else {}
    all_vals = [r.overall for r in submitted]
    g_mean = statistics.fmean(all_vals) if all_vals else 0
    g_sd = statistics.pstdev(all_vals) if len(all_vals) > 1 else 0

    def adj(r: Review) -> float:
        c = cal.get(r.user_id)
        if not normalize or not c or c["stdev"] == 0 or g_sd == 0 or c["count"] < 3:
            return r.overall
        return g_mean + (r.overall - c["mean"]) / c["stdev"] * g_sd

    out: dict[int, dict] = defaultdict(lambda: {"panel_avg": None, "panel_stdev": None, "reviews_count": 0,
                                                "accept": 0, "reject": 0, "hold": 0,
                                                "my_score": None, "my_recommendation": "", "my_submitted": False})
    grouped: dict[int, list[Review]] = defaultdict(list)
    for r in submitted:
        grouped[r.idea_id].append(r)
    for iid, rs in grouped.items():
        vals = [adj(r) for r in rs]
        o = out[iid]
        o["panel_avg"] = round(statistics.fmean(vals), 1)
        o["panel_stdev"] = round(statistics.pstdev(vals), 1) if len(vals) > 1 else 0.0
        o["reviews_count"] = len(rs)
        for r in rs:
            key = {"ACCEPT": "accept", "REJECT": "reject", "HOLD": "hold"}.get(r.recommendation)
            if key:
                o[key] += 1
    if me:
        for r in reviews:
            if r.user_id == me.id:
                o = out[r.idea_id]
                o["my_score"], o["my_recommendation"], o["my_submitted"] = r.overall, r.recommendation, r.submitted
    return out
