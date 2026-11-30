/**
 * Row filters carried in the URL so any chart, number or link can open the Shortlisting grid
 * showing exactly those ideas.
 *
 *   f.<field>=a|b       field equals one of the values (array fields: contains one of them)
 *   r.<field>=lo:hi     lo <= field < hi   (either side may be blank)
 *   quick=<key>         one of the grid's quick filters
 */
import type { IdeaRow } from "./types";

export type RowFilter =
  | { kind: "eq"; field: string; values: string[] }
  | { kind: "range"; field: string; lo: number | null; hi: number | null };

export const FIELD_LABELS: Record<string, string> = {
  ai_score: "AI score", panel_avg: "Panel avg", cluster_label: "Theme", theme_secondary: "Second theme",
  status: "Status", final_decision: "Decision", tier: "Tier", ai_recommendation: "AI rec.", team: "Team", group: "Group",
  category: "Category (submitted)", assigned_users: "Assigned to", tags: "Tag", reviews_count: "# Reviews",
  percentile: "Percentile", ai_confidence: "AI confidence", z_score: "Z", max_similarity: "Max similarity",
  ai_human_gap: "Panel − AI", panel_stdev: "Panel spread", red_flags_count: "Red flags", doc_count: "Docs",
  rank_overall: "Rank", my_recommendation: "My rec.", entry_status: "Entry status", duplicate_flag: "Possible duplicate",
  outlier_flag: "Outlier", theme_confidence: "Theme confidence", employee_name: "Submitter",
};

export function parseFilters(sp: URLSearchParams): RowFilter[] {
  const out: RowFilter[] = [];
  sp.forEach((v, k) => {
    if (k.startsWith("f.")) out.push({ kind: "eq", field: k.slice(2), values: v.split("|") });
    else if (k.startsWith("r.")) {
      const [lo, hi] = v.split(":");
      out.push({ kind: "range", field: k.slice(2), lo: lo === "" || lo == null ? null : Number(lo), hi: hi === "" || hi == null ? null : Number(hi) });
    }
  });
  return out;
}

const asText = (v: unknown) => (v == null ? "" : typeof v === "boolean" ? (v ? "yes" : "no") : String(v));

export function matches(row: IdeaRow, f: RowFilter): boolean {
  const v = row[f.field];
  if (f.kind === "eq") {
    if (Array.isArray(v)) return v.some((x) => f.values.includes(asText(x)));
    return f.values.includes(asText(v));
  }
  if (typeof v !== "number") return false;
  return (f.lo == null || v >= f.lo) && (f.hi == null || v < f.hi);
}

export function applyFilters(rows: IdeaRow[], fs: RowFilter[]) {
  return fs.length ? rows.filter((r) => fs.every((f) => matches(r, f))) : rows;
}

const num = (n: number) => (Number.isInteger(n) ? String(n) : n.toFixed(1));

export function describe(f: RowFilter): string {
  const label = FIELD_LABELS[f.field] ?? f.field.replace(/^score_/, "").replaceAll("_", " ");
  if (f.kind === "eq") return `${label}: ${f.values.map((x) => x || "(blank)").join(" or ")}`;
  if (f.lo != null && f.hi != null) return `${label} ${num(f.lo)}–${num(f.hi > 100 && f.field === "ai_score" ? 100 : f.hi)}`;
  if (f.lo != null) return `${label} ≥ ${num(f.lo)}`;
  return `${label} < ${num(f.hi ?? 0)}`;
}

/** URL query for the Shortlisting grid. */
export function ideasLink(fs: RowFilter[], quick?: string): string {
  const sp = new URLSearchParams();
  if (quick) sp.set("quick", quick);
  for (const f of fs) {
    if (f.kind === "eq") sp.set(`f.${f.field}`, f.values.join("|"));
    else sp.set(`r.${f.field}`, `${f.lo ?? ""}:${f.hi ?? ""}`);
  }
  const q = sp.toString();
  return `/ideas${q ? `?${q}` : ""}`;
}

export const eq = (field: string, ...values: string[]): RowFilter => ({ kind: "eq", field, values });
export const range = (field: string, lo: number | null, hi: number | null): RowFilter => ({ kind: "range", field, lo, hi });

export const SHORTLISTED_STATES = new Set(["SHORTLISTED", "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED"]);

/** The Shortlisting grid's quick filters; also used as a chart's "which ideas" scope. */
export const QUICK: { key: string; label: string; test: (r: IdeaRow) => boolean }[] = [
  { key: "all", label: "All", test: () => true },
  { key: "top", label: "Top tier", test: (r) => r.tier === "Top" },
  { key: "bottom", label: "Bottom tier", test: (r) => r.tier === "Bottom" },
  { key: "outliers", label: "Outliers", test: (r) => !!r.outlier_flag },
  { key: "dupes", label: "Possible duplicates", test: (r) => r.duplicate_flag },
  { key: "flags", label: "Red flags", test: (r) => r.red_flags_count > 0 },
  { key: "assigned", label: "Assigned to me", test: (r) => !!r.assigned_to_me },
  { key: "assigned_todo", label: "My assigned, not reviewed", test: (r) => !!r.assigned_to_me && !r.my_submitted },
  { key: "unreviewed", label: "Not reviewed by me", test: (r) => !r.my_submitted && !r.conflicted },
  { key: "shortlisted", label: "Shortlisted", test: (r) => r.final_decision === "SHORTLISTED" || SHORTLISTED_STATES.has(r.status) },
  { key: "unassigned", label: "Unassigned", test: (r) => !(r.assigned_users as string[] | undefined)?.length },
  { key: "disagree", label: "AI vs panel gap ≥15", test: (r) => r.ai_human_gap != null && Math.abs(r.ai_human_gap) >= 15 },
  { key: "docs", label: "Docs failed", test: (r) => r.docs_failed > 0 || !!r.pipeline_error },
  { key: "undecided", label: "Undecided", test: (r) => !r.final_decision },
];
