import type { ColDef, ColGroupDef, GridApi, GridReadyEvent, ICellRendererParams, RowClassParams } from "ag-grid-community";
import { themeQuartz } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { canReview, isAdmin, useAuth } from "../auth";
import { AssignModal } from "../components/AssignModal";
import { PipelineDialog } from "../components/PipelineDialog";
import { DeleteConfirm, deletedMessage, type DeleteResult } from "../components/DeleteConfirm";
import { ColumnChooser, ViewManager, type ColumnPreset } from "../components/GridViews";
import { refColumns, useReferenceFields } from "../components/Reference";
import { ErrorNote, JobProgress, Modal, RecBadge, ScoreBar, StatusBadge, TierBadge, useJob } from "../components/ui";
import { applyFilters, describe, parseFilters, QUICK, type RowFilter } from "../filters";
import type { Criterion, IdeaRow } from "../types";

const theme = themeQuartz.withParams({ fontSize: 13, headerFontSize: 12, rowHeight: 38, headerHeight: 36, accentColor: "#2952d9", borderColor: "#e2e8f0" });


const DECISIONS = ["SHORTLISTED", "ON_HOLD", "REJECTED", "IN_REVIEW"];

// Always visible so every row stays identifiable.
const LOCKED = ["rank_overall", "project_id", "title"];
const ESSENTIAL = ["status", "cluster_label", "ai_score", "tier", "ai_recommendation", "red_flags_count", "panel_avg",
  "reviews_count", "assigned_to", "my_score", "final_decision"];

function presets(critKeys: string[], refKeys: string[], listRefKeys: string[]): ColumnPreset[] {
  return [
    { key: "essential", label: "Essential", hint: "Status, AI score, tier, recommendation, flags, panel, decision and reference data", cols: [...ESSENTIAL, ...listRefKeys.map((k) => `ref_${k}`)] },
    { key: "ai", label: "AI deep-dive", hint: "Every AI signal incl. per-criterion scores, outliers and similarity",
      cols: ["status", "cluster_label", "ai_score", "tier", "percentile", "rank_change", "rank_in_cluster", "ai_recommendation", "ai_confidence",
        "z_score", "outlier_flag", "max_similarity", "nearest_title", "red_flags_count", "docs_ok", ...critKeys.map((k) => `score_${k}`)] },
    { key: "panel", label: "Panel & decisions", hint: "Reviews, disagreement, votes, decisions and emails",
      cols: ["status", "ai_score", "tier", "panel_avg", "reviews_count", "assigned_to", "panel_stdev", "ai_human_gap", "votes", "my_score",
        "my_recommendation", "final_decision", "decision_reason", "email_status", "tags"] },
    { key: "submission", label: "Submission", hint: "What the team submitted",
      cols: ["status", "employee_name", "team", "team_name", "team_members", "problem_statement", "impact", "category", "keywords", "docs_ok"] },
    ...(refKeys.length ? [{ key: "reference", label: "Reference data", hint: "Imported results kept as is, next to the AI and panel",
      cols: ["status", "ai_score", "panel_avg", "final_decision", ...refKeys.map((k) => `ref_${k}`)] }] : []),
    { key: "all", label: "All columns", hint: "Show everything", cols: "all" },
  ];
}

export default function Ideas() {
  const { user } = useAuth();
  const nav = useNavigate();
  const [rows, setRows] = useState<IdeaRow[]>([]);
  const [crits, setCrits] = useState<Criterion[]>([]);
  const [sp, setSp] = useSearchParams();
  const urlFilters = useMemo(() => parseFilters(sp), [sp]);
  const [quick, setQuickState] = useState(() => (QUICK.some((q) => q.key === sp.get("quick")) ? sp.get("quick")! : "all"));
  useEffect(() => { const q = sp.get("quick"); if (q && QUICK.some((x) => x.key === q)) setQuickState(q); }, [sp]);
  const setQuick = useCallback((q: string) => {
    setQuickState(q);
    setSp((prev) => { const n = new URLSearchParams(prev); if (q === "all") n.delete("quick"); else n.set("quick", q); return n; }, { replace: true });
  }, [setSp]);
  const removeFilter = (f: RowFilter) => setSp((prev) => { const n = new URLSearchParams(prev); n.delete(`${f.kind === "eq" ? "f" : "r"}.${f.field}`); return n; }, { replace: true });
  const clearFilters = () => setSp(new URLSearchParams(), { replace: true });
  const [assignOpen, setAssignOpen] = useState(false);
  const [pipeline, setPipeline] = useState<{ ids?: number[] } | null>(null);
  const [search, setSearch] = useState("");
  const [gridApi, setGridApi] = useState<GridApi<IdeaRow> | null>(null);
  const [selected, setSelected] = useState<IdeaRow[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const [canDelete, setCanDelete] = useState(false);
  const [info, setInfo] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const [bulk, setBulk] = useState<{ action: string; value: string; reason: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const [r, c] = await Promise.all([api.get<IdeaRow[]>("/api/ideas"), api.get<Criterion[]>("/api/rubric/1")]);
      setRows(r);
      setCrits(c.filter((x) => (x as unknown as { active: boolean }).active !== false));
    } catch (e) { setErr((e as Error).message); }
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (isAdmin(user)) api.get<{ delete_allowed: boolean }>("/api/data/status").then((r) => setCanDelete(r.delete_allowed)).catch(() => {}); }, [user]);
  const { fields: refs } = useReferenceFields();
  const critKeys = useMemo(() => crits.map((c) => c.key), [crits]);
  const viewPresets = useMemo(() => presets(critKeys, refs.map((f) => f.key), refs.filter((f) => f.show_in_list).map((f) => f.key)), [critKeys, refs]);
  const job = useJob(jobId, () => load());

  const base = useMemo(() => applyFilters(rows, urlFilters), [rows, urlFilters]);
  const filtered = useMemo(() => base.filter((QUICK.find((q) => q.key === quick) ?? QUICK[0]).test), [base, quick]);

  const columnDefs = useMemo<(ColDef<IdeaRow> | ColGroupDef<IdeaRow>)[]>(() => [
    {
      headerName: "Idea", children: [
        { field: "rank_overall", headerName: "#", initialWidth: 70, initialPinned: "left", initialSort: "asc" },
        { field: "project_id", headerName: "ID", initialWidth: 110, initialPinned: "left" },
        {
          field: "title", headerName: "Title", initialWidth: 300, initialPinned: "left",
          cellRenderer: (p: ICellRendererParams<IdeaRow>) => (
            <span className="flex items-center gap-1.5">
              {p.data?.conflicted && <span title="Conflict of interest: you cannot review this" className="chip bg-slate-200 text-slate-600">COI</span>}
              {p.data?.duplicate_flag && <span title={`Similar to: ${p.data.nearest_title}`} className="chip bg-orange-100 text-orange-800">dup?</span>}
              <span className="truncate font-medium text-brand-700">{p.value}</span>
            </span>
          ),
        },
        { field: "status", initialWidth: 140, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <StatusBadge status={p.value} /> },
        { field: "cluster_label", headerName: "Theme", initialWidth: 220, tooltipValueGetter: (p) => (p.data?.theme_reason as string) || "" },
        { field: "theme_secondary", headerName: "Second theme", initialWidth: 180, initialHide: true },
        { field: "theme_confidence", headerName: "Theme conf.", initialWidth: 100, initialHide: true, valueFormatter: (p) => (p.value != null ? `${Math.round(p.value * 100)}%` : "") },
        { field: "ai_category", headerName: "AI Category", initialWidth: 160, initialHide: true },
        { field: "tags", initialWidth: 140, valueFormatter: (p) => (p.value || []).join(", ") },
      ],
    },
    {
      headerName: "AI Assessment", children: [
        { field: "ai_score", headerName: "AI Score", initialWidth: 140, filter: "agNumberColumnFilter", cellRenderer: (p: ICellRendererParams<IdeaRow>) => <ScoreBar value={p.value} width={60} /> },
        { field: "tier", initialWidth: 90, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <TierBadge tier={p.value} /> },
        { field: "percentile", headerName: "Pctl", initialWidth: 80, filter: "agNumberColumnFilter" },
        { field: "rank_change", headerName: "Δ Rank", initialWidth: 85, valueFormatter: (p) => (p.value ? (p.value > 0 ? `▲${p.value}` : `▼${-p.value}`) : "") },
        { field: "rank_in_cluster", headerName: "Rank in cluster", initialWidth: 110 },
        { field: "ai_recommendation", headerName: "AI Rec.", initialWidth: 120, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <RecBadge rec={p.value} /> },
        { field: "ai_confidence", headerName: "Conf.", initialWidth: 80, valueFormatter: (p) => (p.value != null ? `${Math.round(p.value * 100)}%` : "") },
        { field: "z_score", headerName: "Z", initialWidth: 70 },
        { field: "outlier_flag", headerName: "Outlier", initialWidth: 110 },
        { field: "max_similarity", headerName: "Max sim.", initialWidth: 90, valueFormatter: (p) => (p.value != null ? p.value.toFixed(2) : "") },
        { field: "nearest_title", headerName: "Most similar", initialWidth: 200, initialHide: true },
        { field: "red_flags_count", headerName: "Flags", initialWidth: 75, tooltipField: "red_flags", cellClass: (p) => (p.value ? "text-rose-700 font-semibold" : "") },
        { field: "docs_ok", headerName: "Docs", initialWidth: 80, valueGetter: (p) => `${p.data?.docs_ok}/${p.data?.doc_count}`, cellClass: (p) => (p.data?.docs_failed ? "text-rose-700" : "") },
        ...crits.map<ColDef<IdeaRow>>((c) => ({ field: `score_${c.key}`, headerName: c.name, initialWidth: 110, filter: "agNumberColumnFilter", headerTooltip: c.description })),
      ],
    },
    {
      headerName: "Panel", children: [
        { field: "panel_avg", headerName: "Panel avg", initialWidth: 120, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <ScoreBar value={p.value} width={50} /> },
        { field: "reviews_count", headerName: "# Rev.", initialWidth: 80 },
        { field: "assigned_to", headerName: "Assigned to", initialWidth: 170, tooltipField: "assigned_to",
          cellClass: (p) => (p.data?.assigned_to_me && !p.data?.my_submitted ? "font-semibold text-brand-700" : "") },
        { field: "panel_stdev", headerName: "Spread", initialWidth: 85 },
        { field: "ai_human_gap", headerName: "Panel−AI", initialWidth: 95, cellClass: (p) => (p.value != null && Math.abs(p.value) >= 15 ? "text-orange-700 font-semibold" : "") },
        { colId: "votes", headerName: "Votes", initialWidth: 110, valueGetter: (p) => (p.data ? `✓${p.data.accept} ✗${p.data.reject} ⏸${p.data.hold}` : "") },
        { field: "my_score", headerName: "My score", initialWidth: 95 },
        { field: "my_recommendation", headerName: "My rec.", initialWidth: 100, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <RecBadge rec={p.value} /> },
        { field: "final_decision", headerName: "Decision", initialWidth: 120 },
        { field: "email_status", headerName: "Email", initialWidth: 150, cellClass: (p) => (/needs address|failed/.test(p.value || "") ? "text-rose-700" : /sent/.test(p.value || "") ? "text-emerald-700" : "") },
        { field: "decision_reason", headerName: "Decision reason", initialWidth: 200, initialHide: true },
      ],
    },
    {
      headerName: "Submission", children: [
        { field: "employee_name", headerName: "Submitter", initialWidth: 150 },
        { field: "submitter_email", headerName: "Email address", initialWidth: 200, initialHide: true },
        { field: "team", initialWidth: 130 }, { field: "group", initialWidth: 130, initialHide: true }, { field: "team_name", headerName: "Team name", initialWidth: 140, initialHide: true },
        { field: "team_members", headerName: "Members", initialWidth: 180, initialHide: true },
        { field: "problem_statement", headerName: "Problem statement", initialWidth: 320, tooltipField: "problem_statement" },
        { field: "impact", headerName: "Impact (submitted)", initialWidth: 280, initialHide: true, tooltipField: "impact" },
        { field: "category", headerName: "Category (submitted)", initialWidth: 150, initialHide: true },
        { field: "keywords", headerName: "Keywords (submitted)", initialWidth: 180, initialHide: true },
        { field: "ai_keywords", headerName: "AI keywords", initialWidth: 220, initialHide: true },
        { field: "entry_status", headerName: "Entry status", initialWidth: 120, initialHide: true },
        { field: "ai_prompt_version", headerName: "Prompt", initialWidth: 140, initialHide: true },
      ],
    },
    ...(refs.length ? [{ headerName: "Reference data (imported)", children: refColumns<IdeaRow>(refs) }] : []),
  ], [crits, refs]);

  const defaultColDef = useMemo<ColDef>(() => ({ sortable: true, filter: true, resizable: true, floatingFilter: false }), []);

  function onReady(e: GridReadyEvent<IdeaRow>) { setGridApi(e.api); }

  async function runPipeline(kind: string, ids?: number[]) {
    setErr(null);
    try { const r = await api.post<{ job_id: number }>(`/api/pipeline/${kind}`, { idea_ids: ids ?? null }); setJobId(r.job_id); }
    catch (e) { setErr((e as Error).message); }
  }

  async function applyBulk() {
    if (!bulk) return;
    try {
      const r = await api.post<{ updated: number; errors: Record<string, string>; emails_queued?: number; emails_need_address?: number; auto_send_job?: number | null }>("/api/ideas/bulk", { ids: selected.map((s) => s.id), ...bulk });
      const errs = Object.entries(r.errors);
      setErr(errs.length ? `${r.updated} updated; ${errs.length} failed: ${errs.slice(0, 3).map(([k, v]) => `#${k} ${v}`).join("; ")}` : null);
      if (r.emails_queued) setNotice(`${r.emails_queued} notification email(s) ${r.auto_send_job ? "being sent" : "queued in the Outbox"}${r.emails_need_address ? `; ${r.emails_need_address} need an address` : ""}.`);
      setBulk(null); load();
    } catch (e) { setErr((e as Error).message); }
  }

  const rowClass = (p: RowClassParams<IdeaRow>) => (p.data?.final_decision === "REJECTED" ? "opacity-60" : "");
  const counts = useMemo(() => Object.fromEntries(QUICK.map((q) => [q.key, base.filter(q.test).length])), [base]);
  const quickShown = QUICK.filter((q) => q.key === "all" || q.key === quick || counts[q.key] > 0 || !["assigned", "assigned_todo", "unassigned", "shortlisted"].includes(q.key));

  return (
    <div className="flex flex-col h-full p-5 gap-3">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-xl font-semibold">Shortlisting</h1>
          <p className="text-sm text-muted">{filtered.length === rows.length ? `${rows.length} ideas` : `${filtered.length} of ${rows.length} ideas`} · sort, filter and open any idea to review. Pick columns with <b>Columns</b> and keep layouts as views.</p>
        </div>
        <div className="flex gap-2 flex-wrap">
          <input className="input w-56" placeholder="Search all columns…" value={search} onChange={(e) => setSearch(e.target.value)} />
          <button className="btn-ghost" onClick={() => api.download("/api/export/ideas.xlsx", "hackathon_review.xlsx")}>Export XLSX</button>
          {canReview(user) && <>
            <button className="btn-ghost" onClick={() => runPipeline("rescore")} title="Re-score all ideas with the active prompt & rubric">Re-score all</button>
            <button className="btn-primary" onClick={() => setPipeline({})} title="Choose which steps to run: full pipeline, or skip straight to scoring on existing data">Run AI pipeline…</button>
          </>}
        </div>
      </div>

      {job && !["done", "cancelled"].includes(job.status) && <JobProgress job={job} />}
      {job?.status === "done" && <div className="text-sm text-emerald-700">✓ {job.kind.replaceAll("_", " ")} finished: {JSON.stringify(job.result?.analytics ?? job.result)}</div>}
      {job?.status === "cancelled" && <div className="text-sm text-slate-600">{job.kind.replaceAll("_", " ")}: {job.message}. Ideas already processed keep their results; run the pipeline again to continue.</div>}
      <ErrorNote error={err} />
      {info && <div className="text-sm text-emerald-700 flex gap-2">{info}<button className="text-muted" onClick={() => setInfo("")}>×</button></div>}
      {notice && <div className="text-sm text-brand-700">✉ {notice} {canReview(user) && <button className="underline" onClick={() => nav("/outbox")}>Open Outbox</button>}</div>}

      <div className="flex items-center justify-between gap-2 flex-wrap">
      <div className="flex gap-1.5 flex-wrap">
        {quickShown.map((q) => (
          <button key={q.key} onClick={() => setQuick(q.key)}
            className={`chip border px-2.5 py-1 ${quick === q.key ? "bg-brand-600 text-white border-brand-600" : "bg-white border-line text-slate-700 hover:bg-slate-50"}`}>
            {q.label} <span className="ml-1 opacity-70">{counts[q.key]}</span>
          </button>
        ))}
      </div>
        {user && crits.length > 0 && (
          <div className="flex items-center gap-2">
            <ViewManager gridApi={gridApi} page="ideas" userId={user.id} presets={viewPresets} defaultPreset="essential" locked={LOCKED} quick={quick} setQuick={setQuick} />
            <ColumnChooser gridApi={gridApi} presets={viewPresets} locked={LOCKED} />
          </div>
        )}
      </div>

      {urlFilters.length > 0 && (
        <div className="flex items-center gap-1.5 flex-wrap text-sm">
          <span className="text-muted">Showing ideas where</span>
          {urlFilters.map((f) => (
            <span key={`${f.kind}.${f.field}`} className="chip bg-brand-50 border border-brand-200 text-brand-800 px-2 py-0.5">
              {describe(f)}<button className="ml-1.5 text-brand-500 hover:text-brand-800" title="Remove this filter" onClick={() => removeFilter(f)}>×</button>
            </span>))}
          <button className="text-xs underline text-muted ml-1" onClick={clearFilters}>clear all</button>
        </div>
      )}

      {selected.length > 0 && (
        <div className="card px-3 py-2 flex items-center gap-2 text-sm flex-wrap">
          <b>{selected.length} selected</b>
          <button className="btn-ghost" onClick={() => nav(`/compare?ids=${selected.slice(0, 4).map((s) => s.id).join(",")}`)} disabled={selected.length < 2}>Compare</button>
          {canReview(user) && <button className="btn-ghost" onClick={() => setBulk({ action: "tag", value: "", reason: "" })}>Tag</button>}
          {canReview(user) && <>
            <button className="btn-ghost" onClick={() => setAssignOpen(true)}>Assign reviewers…</button>
            <button className="btn-ghost" onClick={() => setBulk({ action: "transition", value: "SHORTLISTED", reason: "" })}>Set decision</button>
            <button className="btn-ghost" onClick={() => setPipeline({ ids: selected.map((s) => s.id) })}>Run AI on selected…</button>
            {canDelete && isAdmin(user) && <button className="btn-ghost !text-rose-700" onClick={() => setConfirmDelete(true)}>Delete…</button>}
          </>}
          <button className="btn-ghost" onClick={() => gridApi?.deselectAll()}>Clear</button>
        </div>
      )}

      <div className="flex-1 min-h-[420px]">
        <AgGridReact<IdeaRow>
          theme={theme}
          rowData={filtered}
          columnDefs={columnDefs}
          defaultColDef={defaultColDef}
          quickFilterText={search}
          rowSelection={{ mode: "multiRow", checkboxes: true, headerCheckbox: true, enableClickSelection: false }}
          selectionColumnDef={{ pinned: "left", width: 44 }}
          onSelectionChanged={(e) => setSelected(e.api.getSelectedRows())}
          onRowDoubleClicked={(e) => e.data && nav(`/ideas/${e.data.id}`)}
          onCellClicked={(e) => { if (e.colDef.field === "title" && e.data) nav(`/ideas/${e.data.id}`); }}
          getRowClass={rowClass}
          onGridReady={onReady}
          tooltipShowDelay={300}
          enableCellTextSelection
          animateRows
        />
      </div>

      <PipelineDialog open={!!pipeline} ideaIds={pipeline?.ids} onClose={() => setPipeline(null)} onStarted={(id) => { setPipeline(null); setJobId(id); }} />

      <AssignModal open={assignOpen} ideas={selected} onClose={() => setAssignOpen(false)}
        onDone={(m) => { setInfo(m); setAssignOpen(false); load(); }} />

      <DeleteConfirm open={confirmDelete} title={`Delete ${selected.length} selected idea${selected.length === 1 ? "" : "s"}`}
        count={selected.length} phrase={`DELETE ${selected.length}`} onClose={() => setConfirmDelete(false)}
        onConfirm={async () => {
          const r = await api.post<DeleteResult>("/api/ideas/delete", { ids: selected.map((s) => s.id), confirm: `DELETE ${selected.length}` });
          setInfo(deletedMessage(r)); gridApi?.deselectAll(); load();
          if (r.analytics_job) setJobId(r.analytics_job);
          return r;
        }} />

      <Modal open={!!bulk} onClose={() => setBulk(null)} title={bulk?.action === "tag" ? "Tag selected ideas" : "Set decision for selected ideas"}>
        {bulk && (
          <div className="space-y-3">
            {bulk.action === "tag" ? (
              <div><label className="label">Tag</label><input className="input" value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })} placeholder="e.g. needs-demo, finance, merge-candidate" /></div>
            ) : (
              <>
                <div><label className="label">Decision</label>
                  <select className="input" value={bulk.value} onChange={(e) => setBulk({ ...bulk, value: e.target.value })}>
                    {DECISIONS.map((d) => <option key={d}>{d}</option>)}
                  </select></div>
                <div><label className="label">Reason (recorded in the audit trail)</label><textarea className="input" rows={3} value={bulk.reason} onChange={(e) => setBulk({ ...bulk, reason: e.target.value })} /></div>
              </>
            )}
            <div className="flex justify-end gap-2">
              <button className="btn-ghost" onClick={() => setBulk(null)}>Cancel</button>
              <button className="btn-primary" onClick={applyBulk} disabled={!bulk.value || (bulk.action === "transition" && bulk.value !== "IN_REVIEW" && !bulk.reason.trim())}>Apply to {selected.length}</button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
