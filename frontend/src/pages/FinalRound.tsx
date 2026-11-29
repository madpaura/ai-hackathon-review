import type { ColDef, ICellRendererParams } from "ag-grid-community";
import { themeQuartz } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { isAdmin, useAuth } from "../auth";
import { ErrorNote, JobProgress, ScoreBar, StatusBadge, useJob } from "../components/ui";
import type { Criterion, IdeaRow } from "../types";

const theme = themeQuartz.withParams({ fontSize: 13, rowHeight: 38, accentColor: "#2952d9", borderColor: "#e2e8f0" });

export default function FinalRound() {
  const { user } = useAuth();
  const nav = useNavigate();
  const [rows, setRows] = useState<IdeaRow[]>([]);
  const [crits, setCrits] = useState<Criterion[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const load = useCallback(() => {
    Promise.all([api.get<IdeaRow[]>("/api/ideas?phase=2"), api.get<(Criterion & { active: boolean })[]>("/api/rubric/2")])
      .then(([r, c]) => { setRows(r); setCrits(c.filter((x) => x.active)); }).catch((e) => setErr(e.message));
  }, []);
  useEffect(load, [load]);
  const job = useJob(jobId, load);

  const cols = useMemo<ColDef<IdeaRow>[]>(() => [
    { field: "p2_rank", headerName: "#", width: 70, sort: "asc", pinned: "left" },
    { field: "project_id", headerName: "ID", width: 110, pinned: "left" },
    { field: "title", width: 280, pinned: "left", cellClass: "text-brand-700 font-medium cursor-pointer" },
    { field: "status", width: 150, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <StatusBadge status={p.value} /> },
    { field: "p2_ai_score", headerName: "Final AI score", width: 140, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <ScoreBar value={p.value} /> },
    { field: "p2_panel_avg", headerName: "Panel avg", width: 130, cellRenderer: (p: ICellRendererParams<IdeaRow>) => <ScoreBar value={p.value} width={50} /> },
    { field: "p2_reviews_count", headerName: "# Rev.", width: 80 },
    { field: "p2_my_submitted", headerName: "I reviewed", width: 100, valueFormatter: (p) => (p.value ? "✓" : "") },
    ...crits.map<ColDef<IdeaRow>>((c) => ({ field: `p2_${c.key}`, headerName: c.name, width: 115, headerTooltip: c.description })),
    { field: "ai_score", headerName: "Phase 1 AI", width: 100 },
    { field: "final_verdict", headerName: "Verdict", width: 130 },
    { field: "repo_url", headerName: "Repo", width: 200 },
    { field: "video_url", headerName: "Video", width: 200 },
    { field: "cluster_label", headerName: "Cluster", width: 160 },
  ], [crits]);

  const pending = rows.filter((r) => ["SHORTLISTED", "AWAITING_FINAL"].includes(r.status)).length;
  return (
    <div className="flex flex-col h-full p-5 gap-3">
      <div className="flex items-end justify-between flex-wrap gap-2">
        <div><h1 className="text-xl font-semibold">Final Round</h1>
          <p className="text-sm text-muted">{rows.length} shortlisted ideas · {pending} awaiting final submission. Open an idea's <b>Final Round</b> tab to add the demo video, deck and code, then review.</p></div>
        {isAdmin(user) && <button className="btn-primary" onClick={async () => { try { const r = await api.post<{ job_id: number }>("/api/pipeline/phase2", {}); setJobId(r.job_id); } catch (e) { setErr((e as Error).message); } }}>Evaluate all submissions</button>}
      </div>
      {job && job.status !== "done" && <JobProgress job={job} />}
      <ErrorNote error={err} />
      <div className="flex-1 min-h-[400px]">
        <AgGridReact<IdeaRow> theme={theme} rowData={rows} columnDefs={cols} defaultColDef={{ sortable: true, filter: true, resizable: true }}
          onRowClicked={(e) => e.data && nav(`/ideas/${e.data.id}`)} />
      </div>
    </div>
  );
}
