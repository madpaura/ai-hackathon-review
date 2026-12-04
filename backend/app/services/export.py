"""Excel export: original submitted columns + every system-added column."""
from __future__ import annotations

import io

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Idea, Notification, Review, User
from . import fields, panel, prompts, reference

ADDED = [
    ("title", "AI Title"), ("status", "Status"), ("final_decision", "Phase 1 Decision"),
    ("decision_reason", "Decision Reason"), ("ai_score", "AI Score (0-100)"), ("rank_overall", "Rank"),
    ("rank_in_cluster", "Rank in Cluster"), ("percentile", "Percentile"), ("tier", "Tier"),
    ("z_score", "Z-Score"), ("outlier_flag", "Outlier"), ("ai_recommendation", "AI Recommendation"),
    ("ai_confidence", "AI Confidence"), ("ai_category", "AI Category"), ("ai_keywords", "AI Keywords"),
    ("cluster_label", "Cluster"), ("cluster_size", "Cluster Size"), ("max_similarity", "Max Similarity"),
    ("nearest_title", "Most Similar Idea"), ("duplicate_flag", "Possible Duplicate"),
    ("red_flags", "Red Flags"), ("ai_summary", "AI Summary"), ("panel_avg", "Panel Avg"),
    ("panel_stdev", "Panel Std Dev"), ("reviews_count", "# Reviews"), ("ai_human_gap", "Panel - AI"),
    ("accept", "# Accept"), ("reject", "# Reject"), ("hold", "# Hold"), ("tags", "Tags"),
    ("p2_ai_score", "Final AI Score"), ("p2_rank", "Final Rank"), ("final_verdict", "Final Verdict"),
    ("repo_url", "Repo"), ("video_url", "Demo Video"), ("email_status", "Email"),
]


def build_xlsx(db: Session, user: User) -> bytes:
    from .serialize import idea_row
    crits1, crits2 = prompts.criteria(db, 1), prompts.criteria(db, 2)
    stats = panel.panel_stats(db, 1)
    refs = reference.visible_fields(db, user)
    spec = fields.import_fields(db)
    form = {f.key: f for f in fields.active(db)}
    ideas = list(db.scalars(select(Idea).order_by(Idea.rank_overall.is_(None), Idea.rank_overall, Idea.id)))
    rows = []
    latest = {}
    for n in db.scalars(select(Notification).where(Notification.status != "cancelled").order_by(Notification.id)):
        latest[n.idea_id] = f"{n.event}: {n.status}"
    for i in ideas:
        r = idea_row(i, stats.get(i.id, {}), blind=False, refs=refs)
        r["email_status"] = latest.get(i.id, "")
        out = {label: r.get(form[f].data_key if f in form else f) for f, (label, _) in spec.items()}
        for f in refs:  # reference data exactly as imported
            out[f"{f.label} (reference)"] = (i.ref_data or {}).get(f.key)
        for f, label in ADDED:
            v = r.get(f)
            out[label] = ", ".join(v) if isinstance(v, list) else v
        for c in crits1:
            out[f"P1 {c.name}"] = r.get(f"score_{c.key}")
        for c in crits2:
            out[f"P2 {c.name}"] = r.get(f"p2_{c.key}")
        rows.append(out)
    reviews = db.execute(select(Review, User.username).join(User, Review.user_id == User.id)).all()
    pid = {i.id: i.project_id for i in ideas}
    rev_rows = [{"Project ID": pid.get(r.idea_id), "Phase": r.phase, "Reviewer": u, "Overall": r.overall,
                 "Recommendation": r.recommendation, "Submitted": r.submitted, "Comment": r.comment,
                 **{f"{k}": v for k, v in (r.scores or {}).items()}} for r, u in reviews]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(rows).to_excel(xw, sheet_name="Ideas", index=False)
        pd.DataFrame(rev_rows).to_excel(xw, sheet_name="Reviews", index=False)
        n_sub = len(spec) + len(refs)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "B2"
            for idx, cell in enumerate(ws[1], 1):
                cell.font = Font(bold=True)
                if ws.title == "Ideas" and idx > n_sub:
                    cell.fill = PatternFill("solid", fgColor="DDEBF7")
                ws.column_dimensions[get_column_letter(idx)].width = 18
    return buf.getvalue()
