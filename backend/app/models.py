from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    employee_id: Mapped[str] = mapped_column(String(80), default="")  # used for conflict-of-interest checks
    team: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20), default="reviewer")  # admin | reviewer | viewer
    password_hash: Mapped[str] = mapped_column(String(300))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Idea(Base):
    __tablename__ = "ideas"
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(String(120), unique=True, index=True)

    # ---- submitted fields (info.csv) ----
    employee_name: Mapped[str] = mapped_column(String(200), default="")
    employee_id: Mapped[str] = mapped_column(String(80), default="")
    submitter_email: Mapped[str] = mapped_column(String(320), default="")
    team: Mapped[str] = mapped_column(String(200), default="")
    group: Mapped[str] = mapped_column("group_name", String(200), default="")
    team_name: Mapped[str] = mapped_column(String(200), default="")
    team_members: Mapped[str] = mapped_column(Text, default="")
    problem_statement: Mapped[str] = mapped_column(Text, default="")
    business_process: Mapped[str] = mapped_column(Text, default="")
    why_now: Mapped[str] = mapped_column(Text, default="")
    impact: Mapped[str] = mapped_column(Text, default="")
    have_vs_build: Mapped[str] = mapped_column(Text, default="")
    attachments_raw: Mapped[str] = mapped_column(Text, default="")
    submitted_decision: Mapped[str] = mapped_column(String(50), default="")
    submitted_reason: Mapped[str] = mapped_column(Text, default="")
    entry_status: Mapped[str] = mapped_column(String(80), default="")
    category: Mapped[str] = mapped_column(String(200), default="")
    category_reasoning: Mapped[str] = mapped_column(Text, default="")
    keywords: Mapped[str] = mapped_column(Text, default="")
    raw_json: Mapped[dict] = mapped_column(JSON, default=dict)
    # Reference data kept as imported: {field_key: value}; never changed by reviewing or AI steps.
    ref_data: Mapped[dict] = mapped_column(JSON, default=dict)
    ref_src: Mapped[dict] = mapped_column(JSON, default=dict)  # {field_key: {file, batch, at}}
    # Answers to entry-form questions that have no column of their own: {form_field_key: value}
    answers: Mapped[dict] = mapped_column(JSON, default=dict)
    import_batch_id: Mapped[int | None] = mapped_column(ForeignKey("import_batches.id"), nullable=True)

    # ---- workflow ----
    status: Mapped[str] = mapped_column(String(40), default="SUBMITTED", index=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    final_decision: Mapped[str] = mapped_column(String(40), default="")  # SHORTLISTED/REJECTED/ON_HOLD
    decision_reason: Mapped[str] = mapped_column(Text, default="")
    final_verdict: Mapped[str] = mapped_column(String(40), default="")  # WINNER/FINALIST/NOT_SELECTED
    verdict_reason: Mapped[str] = mapped_column(Text, default="")
    pipeline_error: Mapped[str] = mapped_column(Text, default="")

    # ---- AI phase 1 ----
    ai_title: Mapped[str] = mapped_column(String(300), default="")
    ai_summary: Mapped[str] = mapped_column(Text, default="")
    ai_category: Mapped[str] = mapped_column(String(200), default="")
    ai_keywords: Mapped[list] = mapped_column(JSON, default=list)
    idea_wiki: Mapped[str] = mapped_column(Text, default="")
    idea_wiki_hash: Mapped[str] = mapped_column(String(64), default="")
    ai_scores: Mapped[dict] = mapped_column(JSON, default=dict)  # {criterion_key: {score, rationale, evidence}}
    ai_score: Mapped[float | None] = mapped_column(Float, nullable=True)  # weighted 0-100
    ai_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    ai_recommendation: Mapped[str] = mapped_column(String(40), default="")
    ai_strengths: Mapped[list] = mapped_column(JSON, default=list)
    ai_weaknesses: Mapped[list] = mapped_column(JSON, default=list)
    red_flags: Mapped[list] = mapped_column(JSON, default=list)
    questions: Mapped[list] = mapped_column(JSON, default=list)
    claims_unsupported: Mapped[list] = mapped_column(JSON, default=list)
    ai_prompt_version: Mapped[str] = mapped_column(String(40), default="")
    ai_model: Mapped[str] = mapped_column(String(120), default="")

    # ---- analytics ----
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    embedding_hash: Mapped[str] = mapped_column(String(64), default="")
    cluster_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cluster_label: Mapped[str] = mapped_column(String(200), default="")
    cluster_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_overall: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rank_in_cluster: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prev_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    percentile: Mapped[float | None] = mapped_column(Float, nullable=True)
    tier: Mapped[str] = mapped_column(String(20), default="")
    z_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    outlier_flag: Mapped[str] = mapped_column(String(40), default="")
    nearest_idea_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    duplicate_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    # theme classification against the admin's category list (cluster_label holds the primary theme)
    theme_secondary: Mapped[str] = mapped_column(String(200), default="")
    theme_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    theme_reason: Mapped[str] = mapped_column(Text, default="")
    theme_hash: Mapped[str] = mapped_column(String(64), default="")
    similar: Mapped[list] = mapped_column(JSON, default=list)  # [{id, project_id, title, similarity}]

    # ---- phase 2 ----
    repo_url: Mapped[str] = mapped_column(Text, default="")
    video_url: Mapped[str] = mapped_column(Text, default="")
    final_submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    code_profile: Mapped[dict] = mapped_column(JSON, default=dict)
    p2_scores: Mapped[dict] = mapped_column(JSON, default=dict)
    p2_ai_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    p2_summary: Mapped[str] = mapped_column(Text, default="")
    p2_strengths: Mapped[list] = mapped_column(JSON, default=list)
    p2_weaknesses: Mapped[list] = mapped_column(JSON, default=list)
    p2_promise_check: Mapped[list] = mapped_column(JSON, default=list)
    p2_risks: Mapped[list] = mapped_column(JSON, default=list)
    p2_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    p2_prompt_version: Mapped[str] = mapped_column(String(40), default="")
    # ---- final-round curation (see services/finals.py) ----
    p2_state: Mapped[dict] = mapped_column(JSON, default=dict)     # {step: {hash, status, error, at}}
    p2_health: Mapped[list] = mapped_column(JSON, default=list)    # [{level, artifact, message}]
    p2_media: Mapped[dict] = mapped_column(JSON, default=dict, deferred=True)     # video probe, transcript segments, timeline
    p2_code: Mapped[dict] = mapped_column(JSON, default=dict, deferred=True)      # outline, AI usage, git, selection, wikis
    p2_dossier: Mapped[dict] = mapped_column(JSON, default=dict, deferred=True)   # assembled evaluation file for reviewers
    p2_flags: Mapped[list] = mapped_column(JSON, default=list)     # integrity / consistency flags
    p2_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    attachments: Mapped[list[Attachment]] = relationship(back_populates="idea", cascade="all, delete-orphan")

    @property
    def title(self) -> str:
        if self.ai_title:
            return self.ai_title
        from .services.fields import primary_text  # the entry form's main question (problem statement by default)
        first = (primary_text(self) or "").strip().split("\n")[0]
        return (first[:117] + "...") if len(first) > 120 else first or self.project_id


class Attachment(Base):
    """A source document (phase 1) or final artifact (phase 2)."""
    __tablename__ = "attachments"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    phase: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(20), default="doc")  # doc | ppt | video | transcript | code
    source: Mapped[str] = mapped_column(Text)  # original path / URL / "upload:<name>"
    filename: Mapped[str] = mapped_column(String(400), default="")
    stored_path: Mapped[str] = mapped_column(Text, default="")
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    fetch_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|ok|failed
    fetch_error: Mapped[str] = mapped_column(Text, default="")
    extract_status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|ok|failed|skipped
    extract_error: Mapped[str] = mapped_column(Text, default="")
    extractor: Mapped[str] = mapped_column(String(40), default="")
    extracted_md: Mapped[str] = mapped_column(Text, default="")  # final text incl. image descriptions
    raw_md: Mapped[str] = mapped_column(Text, default="")        # extractor output with [[IMG:n]] markers
    wiki_md: Mapped[str] = mapped_column(Text, default="")
    wiki_hash: Mapped[str] = mapped_column(String(64), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    idea: Mapped[Idea] = relationship(back_populates="attachments")


class AIAssessment(Base):
    """Immutable history of every AI scoring run (phase 1 & 2)."""
    __tablename__ = "ai_assessments"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    phase: Mapped[int] = mapped_column(Integer, default=1)
    prompt_version: Mapped[str] = mapped_column(String(40), default="")
    provider: Mapped[str] = mapped_column(String(40), default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    input_hash: Mapped[str] = mapped_column(String(64), default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("scoring_runs.id", ondelete="CASCADE"), nullable=True,
                                               index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ScoringRun(Base):
    """A trial re-score of many ideas with one prompt version, kept side by side with the live scores."""
    __tablename__ = "scoring_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str] = mapped_column(Text, default="")
    prompt_version: Mapped[int] = mapped_column(Integer)
    prompt_label: Mapped[str] = mapped_column(String(40), default="")
    rubric: Mapped[list] = mapped_column(JSON, default=list)  # snapshot [{key, name, weight}]
    model: Mapped[str] = mapped_column(String(160), default="")
    idea_ids: Mapped[list | None] = mapped_column(JSON, nullable=True)  # None = all ideas
    reuse: Mapped[bool] = mapped_column(Boolean, default=True)  # reuse identical earlier results
    status: Mapped[str] = mapped_column(String(20), default="queued")
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scored: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_by: Mapped[str] = mapped_column(String(80), default="")


class Evidence(Base):
    """One citable piece of a final submission: a code range, a slide, a stretch of the video, a video frame."""
    __tablename__ = "evidence"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    attachment_id: Mapped[int | None] = mapped_column(ForeignKey("attachments.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))  # code | doc | speech | frame | form | fact
    locator: Mapped[str] = mapped_column(String(300), default="")  # "src/app.py:10-60" | "Slide 3" | "02:15-02:45"
    ref: Mapped[dict] = mapped_column(JSON, default=dict)  # {path,start,end} | {page} | {t,t_end,image_id}
    title: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text, default="")


class Claim(Base):
    """Something the team says their solution does, checked against the evidence."""
    __tablename__ = "claims"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(40), default="feature")  # feature | metric | ai_usage | integration | other
    source: Mapped[str] = mapped_column(String(40), default="")  # form | deck | video
    # demonstrated_and_implemented | implemented_not_shown | shown_not_found | claimed_only | contradicted
    status: Mapped[str] = mapped_column(String(40), default="unchecked")
    explanation: Mapped[str] = mapped_column(Text, default="")
    evidence_ids: Mapped[list] = mapped_column(JSON, default=list)


class ExternalSource(Base):
    """Scores for the same projects from another review system, imported from a spreadsheet."""
    __tablename__ = "external_sources"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(20), default="ai")  # ai | human | other
    notes: Mapped[str] = mapped_column(Text, default="")
    filename: Mapped[str] = mapped_column(String(400), default="")
    headers: Mapped[list] = mapped_column(JSON, default=list)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)  # {field: header}
    options: Mapped[dict] = mapped_column(JSON, default=dict)  # scales, recommendation value map
    rows: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ExternalScore(Base):
    """One row of an external source; idea_id is empty while the row is not matched to an idea."""
    __tablename__ = "external_scores"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("external_sources.id", ondelete="CASCADE"), index=True)
    idea_id: Mapped[int | None] = mapped_column(ForeignKey("ideas.id", ondelete="SET NULL"), nullable=True,
                                                index=True)
    row_no: Mapped[int] = mapped_column(Integer, default=0)  # spreadsheet row (header = 1)
    key: Mapped[str] = mapped_column(String(400), default="")  # how the row identifies the project
    match_method: Mapped[str] = mapped_column(String(40), default="")
    raw_score: Mapped[str] = mapped_column(String(80), default="")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # normalised 0-100
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_recommendation: Mapped[str] = mapped_column(String(200), default="")
    recommendation: Mapped[str] = mapped_column(String(40), default="")  # SHORTLIST | CONSIDER | REJECT | ""
    reviewer: Mapped[str] = mapped_column(String(200), default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    criteria: Mapped[dict] = mapped_column(JSON, default=dict)  # {criterion_key: 1-10}
    raw: Mapped[dict] = mapped_column(JSON, default=dict)


class ReviewAssignment(Base):
    """An admin asked this reviewer to review this idea."""
    __tablename__ = "review_assignments"
    __table_args__ = (UniqueConstraint("idea_id", "user_id", "phase"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    phase: Mapped[int] = mapped_column(Integer, default=1)
    assigned_by: Mapped[str] = mapped_column(String(80), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    user: Mapped[User] = relationship()


class Review(Base):
    __tablename__ = "reviews"
    __table_args__ = (UniqueConstraint("idea_id", "user_id", "phase"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    phase: Mapped[int] = mapped_column(Integer, default=1)
    scores: Mapped[dict] = mapped_column(JSON, default=dict)  # {criterion_key: 1-10}
    override_reasons: Mapped[dict] = mapped_column(JSON, default=dict)  # {criterion_key: why differs from AI}
    overall: Mapped[float | None] = mapped_column(Float, nullable=True)  # weighted 0-100
    recommendation: Mapped[str] = mapped_column(String(40), default="")  # ACCEPT | REJECT | HOLD
    comment: Mapped[str] = mapped_column(Text, default="")
    submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)

    user: Mapped[User] = relationship()


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    phase: Mapped[int] = mapped_column(Integer, default=1)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    user: Mapped[User] = relationship()


class Transition(Base):
    __tablename__ = "transitions"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    from_state: Mapped[str] = mapped_column(String(40), default="")
    to_state: Mapped[str] = mapped_column(String(40))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    actor_name: Mapped[str] = mapped_column(String(120), default="system")
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AuditEvent(Base):
    """Non-state events: prompt edits, re-scores, review submissions, settings changes."""
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_name: Mapped[str] = mapped_column(String(120), default="system")
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str] = mapped_column(String(200), default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)


class PromptVersion(Base):
    __tablename__ = "prompt_versions"
    __table_args__ = (UniqueConstraint("key", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(60), index=True)
    version: Mapped[int] = mapped_column(Integer)
    system: Mapped[str] = mapped_column(Text)
    template: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(120), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    @property
    def label(self) -> str:
        return f"{self.key}@v{self.version}"


class Criterion(Base):
    __tablename__ = "criteria"
    __table_args__ = (UniqueConstraint("phase", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    phase: Mapped[int] = mapped_column(Integer)
    key: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    order: Mapped[int] = mapped_column("sort_order", Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(60))
    # queued|running|done|failed|cancelling|cancelled|pausing|paused
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    # items already finished, so a paused or interrupted job resumes where it stopped:
    # {batch key: {"done": [id, ...], "failed": {id: error}}}
    checkpoint: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(120), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class JobLog(Base):
    """One line of a background job's log (Admin > Jobs)."""
    __tablename__ = "job_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    level: Mapped[str] = mapped_column(String(10), default="info")  # info | warning | error
    message: Mapped[str] = mapped_column(Text, default="")


class FormField(Base):
    """A question on the entry form. Built-in questions keep their answers in an Idea column (idea_column);
    the rest are stored in Idea.answers under `key`."""
    __tablename__ = "form_fields"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(60), unique=True)
    label: Mapped[str] = mapped_column(String(200))
    help: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(20), default="longtext")  # text|longtext|number|choice|link|date
    options: Mapped[list] = mapped_column(JSON, default=list)  # choices for kind=choice
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    max_len: Mapped[int] = mapped_column(Integer, default=0)  # 0 = the kind's default limit
    idea_column: Mapped[str] = mapped_column(String(60), default="")
    role: Mapped[str] = mapped_column(String(20), default="")  # problem|impact|plan: used by summaries and the final round
    show_ai: Mapped[bool] = mapped_column(Boolean, default=True)
    hide_blind: Mapped[bool] = mapped_column(Boolean, default=False)
    show_in_list: Mapped[bool] = mapped_column(Boolean, default=False)
    aliases: Mapped[list] = mapped_column(JSON, default=list)  # spreadsheet headers matched on import
    order: Mapped[int] = mapped_column("sort_order", Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # entry: a question on the entry form | update: a question asked only on the team's idea-update page
    # (never imported, never read by the AI; its answers are kept in Idea.answers like any added field)
    scope: Mapped[str] = mapped_column(String(10), default="entry")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ReferenceField(Base):
    """An imported column kept as is (e.g. results from another evaluation)."""
    __tablename__ = "reference_fields"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), unique=True)
    label: Mapped[str] = mapped_column(String(200))
    source_header: Mapped[str] = mapped_column(String(400), default="")
    kind: Mapped[str] = mapped_column(String(20), default="text")  # text|longtext|number|link|date
    hide_blind: Mapped[bool] = mapped_column(Boolean, default=False)
    admin_only: Mapped[bool] = mapped_column(Boolean, default=False)
    show_ai: Mapped[bool] = mapped_column(Boolean, default=False)
    show_in_list: Mapped[bool] = mapped_column(Boolean, default=True)
    order: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(120), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ImportBatch(Base):
    __tablename__ = "import_batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(400))
    rows: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[int] = mapped_column(Integer, default=0)
    updated: Mapped[int] = mapped_column(Integer, default=0)
    issues: Mapped[list] = mapped_column(JSON, default=list)
    mapping: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(120), default="system")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(JSON)


class SavedView(Base):
    __tablename__ = "saved_views"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    owner: Mapped[User] = relationship()
    name: Mapped[str] = mapped_column(String(120))
    page: Mapped[str] = mapped_column(String(40), default="ideas")  # which grid the view belongs to
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class LLMUsage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    task: Mapped[str] = mapped_column(String(60))
    provider: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(120))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Notification(Base):
    """Outbox entry for an email to an idea's submitter (decision / verdict)."""
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(40))  # SHORTLISTED | REJECTED | ON_HOLD | WINNER | FINALIST | NOT_SELECTED
    to_email: Mapped[str] = mapped_column(String(320), default="")
    cc: Mapped[str] = mapped_column(Text, default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    # pending | needs_address | sending | sent | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(120), default="system")
    sent_by: Mapped[str] = mapped_column(String(120), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ImageAsset(Base):
    """An image found inside an attachment (or a rendered scanned page) and what the vision model saw."""
    __tablename__ = "image_assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    attachment_id: Mapped[int] = mapped_column(ForeignKey("attachments.id", ondelete="CASCADE"), index=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)             # marker number in raw_md
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    location: Mapped[str] = mapped_column(String(200), default="")
    context: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(20), default="embedded")  # embedded | page_render
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    mime: Mapped[str] = mapped_column(String(40), default="")
    path: Mapped[str] = mapped_column(Text, default="")
    # pending | described | skipped | failed | duplicate
    status: Mapped[str] = mapped_column(String(20), default="pending")
    skip_reason: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(40), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    intent: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    text_in_image: Mapped[str] = mapped_column(Text, default="")
    key_data: Mapped[list] = mapped_column(JSON, default=list)
    supports_claims: Mapped[str] = mapped_column(Text, default="")
    relevance: Mapped[str] = mapped_column(String(20), default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    prompt_version: Mapped[str] = mapped_column(String(40), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class LLMConnection(Base):
    """A named LLM endpoint: provider kind + base URL + (encrypted) key. Roles point at one."""
    __tablename__ = "llm_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    kind: Mapped[str] = mapped_column(String(30))  # anthropic | openai | openai_compatible | azure | ollama | mock
    base_url: Mapped[str] = mapped_column(Text, default="")
    api_key_enc: Mapped[str] = mapped_column(Text, default="")
    api_version: Mapped[str] = mapped_column(String(40), default="")  # azure
    json_mode: Mapped[str] = mapped_column(String(20), default="auto")  # auto | json_schema | json_object
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, onupdate=now)


class SubmissionLink(Base):
    """Unguessable per-idea link for the no-login final submission portal."""
    __tablename__ = "submission_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    idea_id: Mapped[int] = mapped_column(ForeignKey("ideas.id", ondelete="CASCADE"), unique=True, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # sha256 of the token
    token_enc: Mapped[str] = mapped_column(Text, default="")  # encrypted copy so admins can re-send / copy
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_access_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")  # submitter's notes to the panel
    locked: Mapped[bool] = mapped_column(Boolean, default=False)  # submitted and locked: no changes until an admin unlocks
    # one-time email code (only when the final round requires it): HMAC of the code, never the code itself
    code_hash: Mapped[str] = mapped_column(String(64), default="")
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    code_attempts: Mapped[int] = mapped_column(Integer, default=0)
    confirm_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # idea updates: the team may correct chosen fields of their original submission through the same link
    edit_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SubmissionActivity(Base):
    """Who did what with a submission link: address, browser, action. Shown to admins to spot misuse."""
    __tablename__ = "submission_activity"
    id: Mapped[int] = mapped_column(primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("submission_links.id", ondelete="CASCADE"), index=True)
    idea_id: Mapped[int] = mapped_column(Integer, index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    action: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(String(500), default="")
