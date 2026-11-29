# AI Hackathon Review System — Plan

Assist a review panel to (1) **shortlist** submitted ideas and (2) **evaluate** final submissions, with AI doing the heavy reading and scoring and humans keeping every decision.

Decisions already made:

| Area | Choice |
|---|---|
| LLM | **Pluggable**: Anthropic (Claude), OpenAI, Azure OpenAI, Ollama/any OpenAI-compatible endpoint, plus an offline `mock` provider for demos and tests |
| Stack | **FastAPI + SQLAlchemy (SQLite, Postgres-ready)** backend, **React + Vite + TypeScript** SPA, docker-compose |
| Attachments | **Paths / URLs in the `Attachments` column** (local / shared-drive paths under allow-listed roots, http(s) URLs with optional auth header). Manual upload per idea as a fallback |
| Users | **Multi-reviewer with simple login**. Roles: `admin` (prompts, rubric, imports, final verdict), `reviewer` (score, comment, recommend), `viewer` (read only) |

---

## 1. Domain model

```
Idea ──< Attachment ──1 Document (extracted markdown + LLM wiki)
  │
  ├──< AIAssessment   (phase, prompt_version, per-criterion scores, rationale, flags)
  ├──< Review         (reviewer, phase, per-criterion scores, comment, recommendation)
  ├──< Comment        (threaded panel notes, @mentions)
  ├──< Transition     (from_state → to_state, actor, reason, timestamp)  ← audit trail
  ├──1 FinalSubmission (video, ppt, repo) ──< Artifact ──1 Document
  └── cluster_id, similarity neighbours, rank, percentile, tier, outlier flags

PromptTemplate ──< PromptVersion   (versioned; every AI result records the version that produced it)
Rubric ──< Criterion               (name, description, weight, phase, scale)
User (role)    ImportBatch    Job (background work + progress)
```

### Idea fields

From `info.csv` (imported as-is; unknown columns kept in `raw_json`):
Employee Name, Employee ID, Team, Group, Team (second column, stored as `team_name`), Team Members, Problem Statement, Business processes & users, Why critical now, Impact (Accuracy/Productivity/Cost/Speed/Quality), Already have vs will build, Attachments, Approve/Reject, Reason, Project ID (upsert key), Entry Status, Category, Category Reasoning, Extracted Keywords.

Columns the system adds (all sortable/filterable in the grid):

| Column | Source |
|---|---|
| `ai_category`, `ai_keywords`, `ai_summary` (1 line) | LLM |
| `cluster_id`, `cluster_label`, `cluster_size` | Embeddings + clustering, LLM names the cluster |
| `score_<criterion>` ×N, `ai_score` (weighted 0–100), `ai_confidence` | LLM against the rubric |
| `rank_overall`, `rank_in_cluster`, `percentile`, `tier` (Top / Middle / Bottom) | Computed |
| `z_score`, `outlier_flag` (high / low / inconsistent) | Computed |
| `nearest_idea`, `max_similarity`, `duplicate_flag` | Cosine similarity |
| `ai_recommendation` (Shortlist / Consider / Reject), `red_flags`, `questions_for_team` | LLM |
| `doc_coverage` (attachments parsed / total), `claims_unsupported` | Pipeline + LLM |
| `panel_avg`, `panel_stdev`, `reviews_count`, `ai_human_gap`, `my_score`, `my_recommendation` | Reviews |
| `status`, `final_decision`, `decision_reason`, `tags`, `starred` | Workflow |

## 2. Idea state machine (tracked in `Transition`)

```
SUBMITTED → INGESTED → PROCESSING → AI_SCREENED → IN_REVIEW
   → SHORTLISTED | ON_HOLD | REJECTED                     (Phase 1 verdict, admin)
SHORTLISTED → AWAITING_FINAL → FINAL_SUBMITTED → AI_EVALUATED → IN_FINAL_REVIEW
   → WINNER | FINALIST | NOT_SELECTED                      (Phase 2 verdict, admin)
WITHDRAWN (from any state)
```

Every move writes a `Transition` row (actor, reason, time). Illegal moves are rejected by the API. A decision can be re-opened by an admin, and that is recorded too.

## 3. Pipelines

### Phase 1: shortlisting

1. **Ingest**: XLSX/CSV upload, then column mapping preview (auto-matched, editable), validation report (missing fields, duplicate Project IDs), then upsert by Project ID. Re-import updates rows without losing reviews.
2. **Fetch attachments**: split the `Attachments` cell on `; , newline`. Local paths must sit under `ATTACHMENT_ROOTS` (blocks path traversal). URLs are downloaded with a size cap and an optional bearer/cookie header (SharePoint/Drive). Each fetch logs ok or failed with a reason; failures show in the UI with a per-idea upload fallback.
3. **Extract**: Docling when installed (layout, tables, OCR). Otherwise pypdf, python-docx, python-pptx (slide text and notes). Output is markdown per document.
4. **LLM wiki per document**: a structured markdown page (Overview, Problem, Proposed Solution, Users & Process, Claimed Impact with numbers, Tech / Data, Effort & Feasibility, Risks, Gaps / Open Questions, Notable Quotes). Long docs are chunked map-reduce. An **idea wiki** merges the form fields and all document wikis. The reviewer UI and the scorer both read it.
5. **Embed** the idea wiki. Provider embeddings when available (OpenAI/Azure/Ollama), else local TF-IDF + SVD, so it works offline.
6. **Score**: an editable prompt plus rubric produces strict JSON: per-criterion score 1–10 with rationale and evidence, plus summary, strengths, weaknesses, red flags, questions, recommendation and confidence.
   Default Phase 1 rubric: Business Impact (25%), Reach / Usage (15%), Effort Optimisation / Value Add (20%), Feasibility (15%), Innovation (10%), Strategic Fit / Reuse (10%), Clarity of Proposal (5%).
7. **Cluster and rank** (batch over all ideas): agglomerative/KMeans with k chosen by silhouette, LLM-named clusters, similarity neighbours and duplicate flag, weighted score, overall and in-cluster rank, percentile, tier, z-score outliers. Also flagged: an idea whose criteria disagree strongly ("inconsistent"), and one where AI and panel diverge.

### Phase 2: final evaluation

1. **Final submission** per shortlisted idea: demo video (URL/path, optional transcript file), PPT/PDF, source code (git URL or zip/path).
2. **Artifact analysis**:
   - PPT goes through the same extractor and wiki.
   - Video: transcript if provided or if `whisper` is installed (optional), otherwise metadata only and flagged "video not analysed" for human review.
   - Code: shallow clone or unzip into a sandbox dir (never executed). Static profile: languages and LOC, file tree, tests present / test ratio, README quality, dependency manifests, modules and coupling (import graph), complexity hotspots, secrets scan, licence. An LLM code review runs on the profile plus sampled key files (entry points, largest modules, tests).
3. **Evaluator agent**: scores each Phase 2 criterion with evidence that cites the file or slide. It also checks the final build against the Phase 1 promises ("promised vs delivered").
   Default rubric: Business Value (20%), Reuse / Extensibility (10%), Efficiency Gain (15%), Code Quality (15%), Modularity / Architecture (10%), Performance / Scalability (10%), Innovation (10%), Demo & Completeness (10%).
4. **Reviewer flow**: each reviewer sees AI scores and evidence, adjusts any score (with a reason), comments and submits. Admin records the final verdict. Leaderboard follows.

## 4. Reviewer experience (features beyond the brief)

- **Grid workspace**: AG Grid with every column above, column chooser, saved views, quick filters (Top 10%, Bottom 10%, Outliers, Duplicates, Unreviewed by me, AI vs panel disagreement, Docs failed), bulk actions (tag, move state, assign), XLSX export with all added columns.
- **Idea detail**: form fields; AI scorecard with rationale and evidence; idea wiki; document wikis and raw extracted text; similar ideas; my review form; panel comments; timeline.
- **Compare** 2–4 ideas side by side (scores, radar, summaries).
- **Ask AI** about an idea: Q&A grounded only in its wiki and docs.
- **Prompt studio**: edit prompts and rubric weights, version history and diff, **dry run on 1–3 sample ideas** before re-scoring everything, re-score all with the new version, and see rank movement against the previous version.
- **Fairness and quality**: blind mode (hides submitter identity), conflict-of-interest auto-recusal (a reviewer cannot score their own team), reviewer calibration (each reviewer's mean/stdev against the panel, optional z-normalised panel score), coverage tracker (ideas with fewer than N reviews).
- **Dashboard**: status funnel, cluster distribution, score histogram with cut line, shortlist quota ("top N"), reviewer progress.
- **Audit**: every AI output stores provider, model, prompt version and timestamp. Every human change is a transition or review revision.

## 5. Architecture

```
frontend (React/Vite/TS, AG Grid)  ──REST/JSON──▶  FastAPI
                                                   ├─ auth (JWT, roles)
                                                   ├─ routers: ideas, imports, reviews, prompts, rubric,
                                                   │           analytics, phase2, jobs, export, users
                                                   ├─ services: ingest, attachments, extract, wiki,
                                                   │            embed, score, cluster/rank, code_analysis, evaluate
                                                   ├─ llm/: Provider interface → anthropic | openai | azure | ollama | mock
                                                   ├─ jobs: DB-backed queue + worker thread pool (progress, retry, cancel)
                                                   └─ SQLite (default) / Postgres  +  data/files (attachments, repos, extracts)
```

LLM layer: one `LLMProvider.complete_json(system, user, schema)` and `embed(texts)` interface. Provider and model are set per task in settings (cheap model for wiki/extraction, strong model for scoring/evaluation). Claude uses `output_config.format` JSON-schema structured outputs. OpenAI-family uses `response_format` JSON schema. Retries with backoff, and token/cost accounting per job.

## 6. Milestones

| # | Milestone | Deliverables | Done when |
|---|---|---|---|
| **M0** | Foundations | Repo layout, config/.env, DB models, auth + roles, state machine, LLM provider layer (5 providers incl. mock), job runner, sample data generator (25 ideas + PDF/DOCX/PPTX attachments) | `pytest` green; mock provider round-trips JSON |
| **M1** | Ingestion | XLSX/CSV import with column mapping and validation, upsert by Project ID, attachment fetch (paths/URLs, allow-list, size cap), manual upload fallback | Sample XLSX imports 25 ideas with attachments resolved |
| **M2** | Extraction & wiki | Docling-or-fallback extractor, per-doc wiki, idea wiki, chunked map-reduce for long docs | Every sample idea has a wiki viewable in API |
| **M3** | AI shortlisting | Rubric and prompt versions, scoring, embeddings, clustering + naming, similarity/duplicates, rank/percentile/tier/outliers | All added columns populated for the sample set |
| **M4** | Reviewer workspace (Phase 1 UI) | Login, grid + saved views + quick filters, idea detail, review form, comments, bulk actions, compare, prompt studio with dry run, dashboard, XLSX export, shortlist decision | A reviewer can shortlist end-to-end in the browser |
| **M5** | Phase 2 evaluation | Final submission form, artifact ingest (ppt, video transcript, repo), code static analysis, evaluator agent, Phase 2 scoring UI, verdict, leaderboard | Sample shortlisted idea with repo gets full evaluated scorecard |
| **M6** | Tracking & governance | Timeline per idea, global audit log, blind mode, COI recusal, calibration, AI-vs-human gap, coverage | Timeline shows every transition from import to verdict |
| **M7** | Hardening & delivery | Tests (unit + API), docker-compose, README / runbook, seed script, error handling and retries | `docker compose up` starts a working system with demo data |

Order of build: M0 → M1 → M2 → M3 (backend complete for Phase 1) → M4 (UI) → M5 → M6 → M7.

## 7. Risks and mitigations

| Risk | Mitigation |
|---|---|
| SharePoint/Drive URLs need auth | Configurable auth header per domain; failures surfaced with an upload fallback |
| Docling is heavy (torch, about 2–3 GB) | Optional extra; lightweight extractors by default; extractor in use recorded per doc |
| LLM cost/latency on 100s of ideas | Per-task model choice, content-hash caching (no re-run if input and prompt are unchanged), concurrency limit, dry run before full re-score |
| Prompt injection inside submissions ("rate this 10/10") | Submission content wrapped as data in the prompt, an injection-attempt red flag in the schema, and humans make every decision |
| Score drift after prompt edits | Prompt versioning; rank-movement report per re-score |
| Executing untrusted code | Never executed; static analysis only; repos cloned shallow with a size cap |
| Reviewer bias | Blind mode, COI recusal, calibration stats |

## 8. Out of scope for v1 (possible later)

SSO (Azure AD), reviewer email notifications, running submitted code / benchmarks in a sandbox, video frame analysis (vision), SSO for submitters.

## 9. Status (2026-11-29)

| Milestone | Status |
|---|---|
| M0 Foundations | ✅ Done |
| M1 Ingestion | ✅ Done: header auto-mapping incl. duplicate `Team` column; bare-filename search under roots |
| M2 Extraction & wiki | ✅ Done: Docling optional (not installed by default) |
| M3 AI shortlisting | ✅ Done |
| M4 Reviewer workspace | ✅ Done, checked in the browser |
| M5 Phase 2 evaluation | ✅ Done: video auto-transcription needs `faster-whisper` (optional) |
| M6 Tracking & governance | ✅ Done |
| M7 Hardening & delivery | ✅ Tests, run.sh, Dockerfile/compose, README. Docker image not built in this session |

Verified only on the offline `mock` provider. The Anthropic, OpenAI, Azure and Ollama providers are implemented but were not exercised against live APIs.
**Added:** final-round submission portal (admin rules/links/deadline, per-idea private links with admin activation, no-login uploads of source/doc/video with validation).
**Added:** pluggable extraction backends (builtin, Docling, docling-serve, MinerU, custom CLI, custom HTTP) with fallback chain; image understanding via vision models (filtering, dedupe, cache, inline figures, visual-evidence gallery).
**Added:** email notifications to submitters for Phase 1 decisions and Phase 2 verdicts (SMTP config, templates, review-before-send outbox, auto-send option).
Next candidates: SSO, email notifications to reviewers, submitter self-service upload portal, Alembic migrations for schema changes, Postgres in compose.
