"""Flatten ideas into grid rows / detail payloads (with blind-mode masking)."""
from __future__ import annotations

from .. import settings_store
from ..models import Attachment, Idea, User

IDENTITY_FIELDS = ("employee_name", "employee_id", "submitter_email", "team", "group", "team_name", "team_members")
SUBMITTED_FIELDS = ("project_id", "employee_name", "employee_id", "submitter_email", "team", "group", "team_name", "team_members",
                    "problem_statement", "business_process", "why_now", "impact", "have_vs_build",
                    "attachments_raw", "submitted_decision", "submitted_reason", "entry_status", "category",
                    "category_reasoning", "keywords")


def blind_for(user: User, db=None) -> bool:
    return bool(settings_store.get("blind_mode", db)) and user.role != "admin"


def attachment_summary(a: Attachment) -> dict:
    return {"id": a.id, "phase": a.phase, "kind": a.kind, "source": a.source, "filename": a.filename,
            "size_bytes": a.size_bytes, "fetch_status": a.fetch_status, "fetch_error": a.fetch_error,
            "has_file": bool(a.stored_path), "repo_link": a.kind == "code" and not a.stored_path
            and a.source.startswith(("http://", "https://", "git@", "ssh://")),
            "extract_status": a.extract_status, "extract_error": a.extract_error, "extractor": a.extractor,
            "has_wiki": bool(a.wiki_md), "chars": len(a.extracted_md or ""),
            "transcriber": (a.meta or {}).get("transcriber", ""),
            "images_found": (a.meta or {}).get("images_found", 0),
            "images_described": (a.meta or {}).get("images_described", 0),
            "images_failed": (a.meta or {}).get("images_failed", 0),
            "extract_notes": (a.meta or {}).get("extract_notes", [])}


def idea_row(idea: Idea, stats: dict, blind: bool, p2stats: dict | None = None, conflicted: bool = False,
             refs: list | None = None) -> dict:
    """refs: the reference fields this user may see (values added as ref_<key>)."""
    row = {f: getattr(idea, f) for f in SUBMITTED_FIELDS}
    if blind:
        for f in IDENTITY_FIELDS:
            row[f] = "•••"
    from .fields import for_idea, row_values  # entry-form answers (added fields as f_<key>), masked if set to hide
    row.update({k: v for k, v in row_values(idea, for_idea(idea), blind).items() if not (blind and k in IDENTITY_FIELDS)})
    docs = [a for a in idea.attachments if a.phase == 1]
    row.update({
        "id": idea.id, "title": idea.title, "status": idea.status, "tags": idea.tags or [],
        "final_decision": idea.final_decision, "decision_reason": idea.decision_reason,
        "final_verdict": idea.final_verdict,
        "ai_summary": idea.ai_summary, "ai_category": idea.ai_category,
        "ai_keywords": ", ".join(idea.ai_keywords or []),
        "ai_score": idea.ai_score, "ai_confidence": idea.ai_confidence, "ai_recommendation": idea.ai_recommendation,
        "red_flags_count": len(idea.red_flags or []), "red_flags": "; ".join(idea.red_flags or []),
        "claims_unsupported_count": len(idea.claims_unsupported or []),
        "cluster_id": idea.cluster_id, "cluster_label": idea.cluster_label, "cluster_size": idea.cluster_size,
        "rank_overall": idea.rank_overall, "rank_in_cluster": idea.rank_in_cluster,
        "rank_change": (idea.prev_rank - idea.rank_overall) if idea.prev_rank and idea.rank_overall else None,
        "percentile": idea.percentile, "tier": idea.tier, "z_score": idea.z_score, "outlier_flag": idea.outlier_flag,
        "nearest_idea_id": idea.nearest_idea_id,
        "nearest_title": (idea.similar or [{}])[0].get("title", "") if idea.similar else "",
        "max_similarity": idea.max_similarity, "duplicate_flag": idea.duplicate_flag,
        "doc_count": len(docs), "docs_ok": sum(a.extract_status == "ok" for a in docs),
        "docs_failed": sum(a.fetch_status == "failed" or a.extract_status == "failed" for a in docs),
        "pipeline_error": idea.pipeline_error, "ai_prompt_version": idea.ai_prompt_version,
        "p2_ai_score": idea.p2_ai_score, "p2_rank": idea.p2_rank,
        "repo_url": idea.repo_url, "video_url": idea.video_url,
        "conflicted": conflicted,
        "theme_secondary": idea.theme_secondary, "theme_confidence": idea.theme_confidence,
        "theme_reason": idea.theme_reason,
        "updated_at": idea.updated_at.isoformat() if idea.updated_at else None,
    })
    for k, v in (idea.ai_scores or {}).items():
        row[f"score_{k}"] = (v or {}).get("score") if isinstance(v, dict) else v
    for k, v in (idea.p2_scores or {}).items():
        row[f"p2_{k}"] = (v or {}).get("score") if isinstance(v, dict) else v
    s = stats or {}
    row.update({k: s.get(k) for k in ("panel_avg", "panel_stdev", "my_score")})
    row.update({k: s.get(k) or 0 for k in ("reviews_count", "accept", "reject", "hold")})
    row["my_recommendation"], row["my_submitted"] = s.get("my_recommendation") or "", bool(s.get("my_submitted"))
    row["ai_human_gap"] = round(row["panel_avg"] - idea.ai_score, 1) \
        if row.get("panel_avg") is not None and idea.ai_score is not None else None
    if refs:
        from .reference import row_values
        row.update(row_values(idea, refs, blind))
    if p2stats:
        row.update({"p2_panel_avg": p2stats.get("panel_avg"), "p2_reviews_count": p2stats.get("reviews_count"),
                    "p2_my_submitted": p2stats.get("my_submitted")})
    return row
