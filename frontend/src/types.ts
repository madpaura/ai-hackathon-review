export type Role = "admin" | "reviewer" | "viewer";
export interface User { id: number; username: string; full_name: string; role: Role; employee_id: string; team: string; active: boolean; }

export interface Criterion { key: string; name: string; weight: number; description: string; }
export interface CritScore { score: number; rationale: string; evidence: string; }

export interface IdeaRow {
  id: number; project_id: string; title: string; status: string; tags: string[];
  employee_name: string; employee_id: string; submitter_email: string; email_status: string; team: string; group: string; team_name: string; team_members: string;
  problem_statement: string; business_process: string; why_now: string; impact: string; have_vs_build: string;
  attachments_raw: string; submitted_decision: string; submitted_reason: string; entry_status: string;
  category: string; category_reasoning: string; keywords: string;
  final_decision: string; decision_reason: string; final_verdict: string;
  ai_summary: string; ai_category: string; ai_keywords: string; ai_score: number | null; ai_confidence: number | null;
  ai_recommendation: string; red_flags_count: number; red_flags: string; claims_unsupported_count: number;
  cluster_id: number | null; cluster_label: string; cluster_size: number | null;
  rank_overall: number | null; rank_in_cluster: number | null; rank_change: number | null; percentile: number | null;
  tier: string; z_score: number | null; outlier_flag: string; nearest_idea_id: number | null; nearest_title: string;
  max_similarity: number | null; duplicate_flag: boolean; doc_count: number; docs_ok: number; docs_failed: number;
  pipeline_error: string; ai_prompt_version: string; p2_ai_score: number | null; p2_rank: number | null;
  repo_url: string; video_url: string; conflicted: boolean;
  panel_avg: number | null; panel_stdev: number | null; reviews_count: number | null; accept: number; reject: number; hold: number;
  my_score: number | null; my_recommendation: string; my_submitted: boolean; ai_human_gap: number | null;
  p2_panel_avg?: number | null; p2_reviews_count?: number | null; p2_my_submitted?: boolean;
  [k: string]: unknown;
}

export interface AttachmentSummary {
  id: number; phase: number; kind: string; source: string; filename: string; size_bytes: number | null;
  fetch_status: string; fetch_error: string; has_file?: boolean; repo_link?: boolean; extract_status: string; extract_error: string; extractor: string;
  has_wiki: boolean; chars: number; transcriber: string;
  images_found: number; images_described: number; images_failed: number; extract_notes: string[];
}

export interface ImageAsset {
  id: number; attachment_id: number; idx: number; location: string; source: string; width: number; height: number;
  status: string; skip_reason: string; kind: string; title: string; intent: string; description: string;
  text_in_image: string; key_data: string[]; supports_claims: string; relevance: string; model: string; error: string; has_file: boolean;
}

export interface IdeaDetail extends IdeaRow {
  idea_wiki: string; ai_scores: Record<string, CritScore>; ai_strengths: string[]; ai_weaknesses: string[];
  red_flags_list: string[]; questions: string[]; claims_unsupported: string[]; ai_model: string;
  similar: { id: number; project_id: string; title: string; similarity: number; status: string; ai_score: number | null }[];
  attachments: AttachmentSummary[]; extra_columns: Record<string, string>; reference: ReferenceValue[];
  form: { key: string; data_key: string; label: string; kind: string; role: string; value: string; hidden: boolean }[];
  p2_scores: Record<string, CritScore>; p2_summary: string; p2_strengths: string[]; p2_weaknesses: string[];
  p2_promise_check: { promise: string; status: string; evidence: string }[]; p2_risks: string[];
  code_profile: Record<string, unknown>; verdict_reason: string; final_submitted_at: string | null;
  allowed_transitions: string[]; criteria: Record<string, Criterion[]>; blind: boolean;
  submitter_email_resolved: string;
  external: ExternalOnIdea[];
  notifications: { id: number; event: string; label?: string; status: string; to_email: string; error: string; created_at: string; sent_at: string | null }[];
}

export interface ExternalOnIdea {
  source_id: number; name: string; kind: string; score: number | null; recommendation: string; criteria: Record<string, number>;
  rows: { reviewer: string; score: number | null; raw_score: string; recommendation: string; raw_recommendation: string; comment: string }[];
}

export interface Notification {
  id: number; idea_id: number; project_id: string; title: string; submitter: string; event: string; label?: string; to_email: string; cc: string;
  subject: string; body: string; status: string; error: string; attempts: number; created_by: string; sent_by: string;
  created_at: string; sent_at: string | null;
}

export interface Review {
  id: number; user_id: number; reviewer: string; reviewer_name: string; phase: number; scores: Record<string, number>;
  override_reasons: Record<string, string>; overall: number | null; recommendation: string; comment: string;
  submitted: boolean; updated_at: string;
}

export interface Job {
  id: number; kind: string; status: string; progress: number; total: number; message: string; error: string;
  result: Record<string, unknown>; created_by: string; created_at: string; finished_at: string | null;
}

export interface PromptVersion { id: number; key: string; version: number; system: string; template: string; notes: string; active: boolean; created_by: string; created_at: string; }
export interface PromptGroup { key: string; description: string; placeholders: string; stage: string; section: string; name: string; versions: PromptVersion[]; }
export interface PromptStage { key: string; label: string; description: string; }

export interface ReferenceField {
  id: number; key: string; label: string; source_header: string; kind: string; hide_blind: boolean; admin_only: boolean;
  show_ai: boolean; show_in_list: boolean; order: number; filled: number; created_by: string; created_at: string | null;
}
export interface ReferenceValue { key: string; label: string; kind: string; value: string; hidden: boolean; source: { file?: string; at?: string; by?: string } }
