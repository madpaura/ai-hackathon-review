import type { ColDef, ICellRendererParams } from "ag-grid-community";
import { themeQuartz } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { canReview, useAuth } from "../auth";
import { ErrorNote, JobProgress, ScoreBar, StatusBadge, fmtDate, useJob } from "../components/ui";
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
  const [view, setView] = useState<"submissions" | "evaluation">(canReview(user) ? "submissions" : "evaluation");
  return (
    <div className="flex flex-col h-full p-5 gap-3">
      <div className="flex items-end justify-between flex-wrap gap-2">
        <div><h1 className="text-xl font-semibold">Final Round</h1>
          <p className="text-sm text-muted">{rows.length} shortlisted ideas · {pending} awaiting final submission. Teams upload through their private submission link; the evaluator then scores what they submitted.</p></div>
        {canReview(user) && view === "evaluation" && <button className="btn-primary" onClick={async () => { try { const r = await api.post<{ job_id: number }>("/api/pipeline/phase2", {}); setJobId(r.job_id); } catch (e) { setErr((e as Error).message); } }}>Evaluate all submissions</button>}
      </div>
      {canReview(user) && <div className="border-b border-line flex gap-1">
        <button className={`tab ${view === "submissions" ? "tab-active" : ""}`} onClick={() => setView("submissions")}>Submissions & links</button>
        <button className={`tab ${view === "evaluation" ? "tab-active" : ""}`} onClick={() => setView("evaluation")}>Evaluation</button>
      </div>}
      {job && job.status !== "done" && <JobProgress job={job} />}
      <ErrorNote error={err} />
      {view === "submissions" && canReview(user) ? <Submissions onChange={load} /> : <div className="flex-1 min-h-[400px]">
        <AgGridReact<IdeaRow> theme={theme} rowData={rows} columnDefs={cols} defaultColDef={{ sortable: true, filter: true, resizable: true }}
          onRowClicked={(e) => e.data && nav(`/ideas/${e.data.id}`)} />
      </div>}
    </div>
  );
}

interface LinkRow {
  idea_id: number; project_id: string; title: string; status: string; submitter: string; email: string; has_link: boolean;
  active: boolean; can_upload: boolean; reason: string; last_access_at: string | null; access_count: number;
  submitted_at: string | null; artifacts: Record<string, boolean>;
}

function Submissions({ onChange }: { onChange: () => void }) {
  const [data, setData] = useState<{ portal_open: boolean; deadline: string; deadline_passed: boolean; links: LinkRow[] } | null>(null);
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [copied, setCopied] = useState<number | null>(null);
  const load = useCallback(() => api.get<NonNullable<typeof data>>("/api/final-round/links").then(setData).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  if (!data) return null;
  const ids = [...sel];
  const toggle = (id: number) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  async function act(path: string, body: object, done: (r: Record<string, number>) => string) {
    setErr(null); setMsg("");
    try { const r = await api.post<Record<string, number>>(path, body); setMsg(done(r)); load(); onChange(); } catch (e) { setErr((e as Error).message); }
  }
  async function copy(r: LinkRow) {
    const { url } = await api.get<{ url: string }>(`/api/final-round/links/${r.idea_id}`);
    const full = url.startsWith("/") ? window.location.origin + import.meta.env.BASE_URL.replace(/\/$/, "") + url : url;
    try { await navigator.clipboard.writeText(full); setCopied(r.idea_id); setTimeout(() => setCopied(null), 1500); }
    catch { setMsg(`Link for ${r.project_id}: ${full}`); }
    load();
  }
  const counts = { active: data.links.filter((l) => l.active).length, submitted: data.links.filter((l) => l.submitted_at).length, visited: data.links.filter((l) => l.access_count > 0).length };
  const reason: Record<string, string> = { open: "uploads open", portal_closed: "portal closed", link_inactive: "link not activated", deadline_passed: "deadline passed", no_link: "no link yet", closed_decided: "decided" };
  return (
    <div className="space-y-3 overflow-auto">
      <div className={`rounded-lg border px-3 py-2 text-sm flex flex-wrap gap-3 items-center ${data.portal_open ? "border-emerald-200 bg-emerald-50" : "border-amber-200 bg-amber-50"}`}>
        <b>Portal {data.portal_open ? "open" : "closed"}</b>
        {data.deadline && <span>Deadline {fmtDate(data.deadline)}{data.deadline_passed ? " (passed)" : ""}</span>}
        <span>{counts.active}/{data.links.length} links active · {counts.visited} visited · {counts.submitted} submitted</span>
        <a className="underline text-brand-700 ml-auto" href={`${import.meta.env.BASE_URL.replace(/\/$/, "")}/admin?tab=final-round`}>Rules, deadline &amp; portal settings →</a>
      </div>
      <div className="flex flex-wrap gap-2 items-center">
        <span className="text-sm text-muted">{sel.size} selected</span>
        <button className="btn-success" disabled={!sel.size} onClick={() => act("/api/final-round/links/activate", { ids, active: true }, (r) => `Activated ${r.updated} link(s).`)}>Activate links</button>
        <button className="btn-ghost" disabled={!sel.size} onClick={() => act("/api/final-round/links/activate", { ids, active: false }, (r) => `Deactivated ${r.updated} link(s).`)}>Deactivate</button>
        <button className="btn-ghost" disabled={!sel.size} title="Queue a 'your submission link' email for each selected team (review in Email Outbox)"
          onClick={() => act("/api/final-round/invite", { ids }, (r) => `${r.queued} email(s) ${r.auto_send_job ? "being sent" : "queued in the Email Outbox"}${r.need_address ? `; ${r.need_address} need an address` : ""}.`)}>✉ Email submission links</button>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700 break-all">{msg}</div>}
      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted border-b border-line">
            <th className="p-3 w-8"><input type="checkbox" checked={data.links.length > 0 && sel.size === data.links.length} onChange={(e) => setSel(e.target.checked ? new Set(data.links.map((l) => l.idea_id)) : new Set())} /></th>
            <th>Idea</th><th>Status</th><th>Link</th><th>Visits</th><th>Source</th><th>Doc</th><th>Video</th><th>Submitted</th><th /></tr></thead>
          <tbody>{data.links.map((r) => (
            <tr key={r.idea_id} className="border-b border-line">
              <td className="p-3"><input type="checkbox" checked={sel.has(r.idea_id)} onChange={() => toggle(r.idea_id)} /></td>
              <td className="py-2 pr-3"><Link className="text-brand-700 font-medium" to={`/ideas/${r.idea_id}`}>{r.title}</Link><div className="text-xs text-muted">{r.project_id} · {r.submitter}{r.email ? ` · ${r.email}` : ""}</div></td>
              <td><StatusBadge status={r.status} /></td>
              <td className="text-xs"><span className={`chip ${r.active ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{r.active ? "active" : r.has_link ? "inactive" : "not created"}</span><div className="text-muted mt-0.5">{reason[r.reason] || r.reason}</div></td>
              <td className="text-xs tabular-nums">{r.access_count}{r.last_access_at && <div className="text-muted">{fmtDate(r.last_access_at)}</div>}</td>
              {["source", "doc", "video"].map((k) => <td key={k} className="text-center">{r.artifacts[k] ? <span className="text-emerald-700">✓</span> : <span className="text-slate-300">—</span>}</td>)}
              <td className="text-xs">{r.submitted_at ? fmtDate(r.submitted_at) : <span className="text-muted">—</span>}</td>
              <td className="whitespace-nowrap pr-3 text-right">
                <Link className="btn-ghost" to={`/final/preview/${r.idea_id}`} target="_blank" rel="noreferrer" title="See the team's page exactly as they will (read-only; doesn't count as a visit)">Preview</Link>
                <button className="btn-ghost ml-1" onClick={() => copy(r)}>{copied === r.idea_id ? "Copied ✓" : "Copy link"}</button>
                <button className="btn-ghost ml-1" title="Create a new link. The old one stops working immediately."
                  onClick={() => act(`/api/final-round/links/${r.idea_id}/regenerate`, {}, () => `New link created for ${r.project_id}. The old link no longer works. Use Copy link or Email submission links to share it.`)}>↻</button>
              </td>
            </tr>))}
            {data.links.length === 0 && <tr><td colSpan={10} className="p-6 text-center text-muted">No shortlisted ideas yet.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
