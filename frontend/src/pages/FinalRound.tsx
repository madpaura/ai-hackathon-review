import type { ColDef, ColGroupDef, GridApi, ICellRendererParams } from "ag-grid-community";
import { themeQuartz } from "ag-grid-community";
import { AgGridReact } from "ag-grid-react";
import { refColumns, useReferenceFields } from "../components/Reference";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api";
import { canReview, isAdmin, useAuth } from "../auth";
import { CustomEmailDialog } from "../components/CustomEmailDialog";
import { ColumnChooser, ViewManager, type ColumnPreset } from "../components/GridViews";
import { formColumns, useFormFields } from "../components/FormFields";
import { ErrorNote, JobProgress, Modal, ScoreBar, StatusBadge, fmtDate, useJob } from "../components/ui";
import type { Criterion, IdeaRow } from "../types";

const theme = themeQuartz.withParams({ fontSize: 13, rowHeight: 38, accentColor: "#2952d9", borderColor: "#e2e8f0" });

interface OvRow {
  id: number; project_id: string; title: string; status: string; team: string; p2_ai_score: number | null; p2_rank: number | null;
  p2_confidence: number | null; final_score: number | null; final_basis: string; final_rank?: number; final_provisional: boolean;
  p2_panel_avg: number | null; p2_reviews_count: number; p2_panel_stdev: number | null; discuss: string[];
  claims: number; claims_backed: number; flags: number; health_errors: number; steps_ok: number; steps_failed: string[];
}
interface Overview { steps: string[]; rows: OvRow[]; weights: { ai: number; min_reviews: number; gap: number } }
type Row = OvRow & Partial<IdeaRow>;

export default function FinalRound() {
  const { user } = useAuth();
  const nav = useNavigate();
  const [rows, setRows] = useState<IdeaRow[]>([]);
  const [ov, setOv] = useState<Overview | null>(null);
  const [crits, setCrits] = useState<Criterion[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [runOpen, setRunOpen] = useState(false);
  const { fields: refs } = useReferenceFields();
  const load = useCallback(() => {
    Promise.all([api.get<IdeaRow[]>("/api/ideas?phase=2"), api.get<(Criterion & { active: boolean })[]>("/api/rubric/2"), api.get<Overview>("/api/finals/overview")])
      .then(([r, c, o]) => { setRows(r); setCrits(c.filter((x) => x.active)); setOv(o); }).catch((e) => setErr(e.message));
  }, []);
  useEffect(load, [load]);
  const job = useJob(jobId, load);
  const merged = useMemo<Row[]>(() => (ov?.rows ?? []).map((o) => ({ ...rows.find((r) => r.id === o.id), ...o })), [ov, rows]);
  const discuss = merged.filter((r) => r.discuss.length);

  const cols = useMemo<ColDef<Row>[]>(() => [
    { field: "final_rank", headerName: "#", width: 65, sort: "asc", pinned: "left" },
    { field: "project_id", headerName: "ID", width: 110, pinned: "left" },
    { field: "title", width: 260, pinned: "left", cellClass: "text-brand-700 font-medium cursor-pointer" },
    { field: "final_score", headerName: "Final score", width: 130, cellRenderer: (p: ICellRendererParams<Row>) => <span title={p.data?.final_basis}><ScoreBar value={p.value} width={50} />{p.data?.final_provisional && p.value != null ? <span className="text-[10px] text-amber-700 ml-1">prov.</span> : null}</span> },
    { field: "p2_ai_score", headerName: "AI", width: 115, cellRenderer: (p: ICellRendererParams<Row>) => <ScoreBar value={p.value} width={40} /> },
    { field: "p2_panel_avg", headerName: "Panel", width: 115, cellRenderer: (p: ICellRendererParams<Row>) => <ScoreBar value={p.value} width={40} /> },
    { field: "p2_reviews_count", headerName: "Rev.", width: 70 },
    { field: "p2_confidence", headerName: "AI conf.", width: 90, valueFormatter: (p) => (p.value == null ? "" : `${Math.round(p.value * 100)}%`) },
    { headerName: "Claims backed", width: 115, valueGetter: (p) => (p.data?.claims ? `${p.data.claims_backed}/${p.data.claims}` : "") },
    { field: "flags", headerName: "Flags", width: 75, cellClass: (p) => (p.value ? "text-amber-700 font-semibold" : "") },
    { headerName: "Discuss", width: 200, valueGetter: (p) => p.data?.discuss.join("; "), cellClass: "text-orange-700 text-xs" },
    { field: "status", width: 140, cellRenderer: (p: ICellRendererParams<Row>) => <StatusBadge status={p.value} /> },
    ...crits.map<ColDef<Row>>((c) => ({ colId: `p2_${c.key}`, headerName: c.name, width: 110, headerTooltip: c.description, valueGetter: (p) => (p.data as unknown as Record<string, unknown> | undefined)?.[`p2_${c.key}`] as number | undefined })),
    { headerName: "Steps", width: 90, valueGetter: (p) => `${p.data?.steps_ok ?? 0}/${ov?.steps.length ?? 9}`, cellClass: (p) => (p.data?.steps_failed.length ? "text-rose-700" : "") },
    { field: "health_errors", headerName: "Missing/broken", width: 120, cellClass: (p) => (p.value ? "text-rose-700 font-semibold" : "") },
    { field: "ai_score", headerName: "Phase 1 AI", width: 100 },
    ...refColumns<Row>(refs).map((c) => ({ ...c, hide: c.initialHide })),
  ], [crits, ov, refs]);

  const pending = rows.filter((r) => ["SHORTLISTED", "AWAITING_FINAL"].includes(r.status)).length;
  const [view, setView] = useState<"submissions" | "evaluation" | "discuss" | "settings">(canReview(user) ? "submissions" : "evaluation");
  const running = !!job && !["done", "failed", "cancelled"].includes(job.status);
  return (
    <div className="flex flex-col h-full p-5 gap-3">
      <div className="flex items-end justify-between flex-wrap gap-2">
        <div><h1 className="text-xl font-semibold">Final Round</h1>
          <p className="text-sm text-muted">{rows.length} shortlisted ideas · {pending} awaiting final submission · {ov?.rows.length ?? 0} submitted. Each submission's code, deck and demo video are curated into a cited evaluation file; the final score combines the AI ({Math.round((ov?.weights.ai ?? 0.4) * 100)}%) and the panel ({100 - Math.round((ov?.weights.ai ?? 0.4) * 100)}%).</p></div>
        {canReview(user) && <button className="btn-primary" disabled={running} onClick={() => setRunOpen(true)}>Run evaluation…</button>}
      </div>
      <div className="border-b border-line flex gap-1">
        {canReview(user) && <button className={`tab ${view === "submissions" ? "tab-active" : ""}`} onClick={() => setView("submissions")}>Submissions & links</button>}
        <button className={`tab ${view === "evaluation" ? "tab-active" : ""}`} onClick={() => setView("evaluation")}>Ranking</button>
        <button className={`tab ${view === "discuss" ? "tab-active" : ""}`} onClick={() => setView("discuss")}>To discuss {discuss.length ? `(${discuss.length})` : ""}</button>
        {isAdmin(user) && <button className={`tab ${view === "settings" ? "tab-active" : ""}`} onClick={() => setView("settings")}>Scoring & media settings</button>}
      </div>
      {job && job.status !== "done" && <JobProgress job={job} />}
      <ErrorNote error={err} />
      {view === "submissions" && canReview(user) ? <Submissions onChange={load} ideas={rows} />
        : view === "discuss" ? <DiscussList rows={discuss} />
        : view === "settings" ? <FinalSettings onSaved={load} />
        : <div className="flex-1 min-h-[400px]">
          <AgGridReact<Row> theme={theme} rowData={merged} columnDefs={cols} defaultColDef={{ sortable: true, filter: true, resizable: true }}
            onRowClicked={(e) => e.data && nav(`/ideas/${e.data.id}`)} />
        </div>}
      {runOpen && <RunDialog onClose={() => setRunOpen(false)} onStarted={(id) => { setRunOpen(false); setJobId(id); }} />}
    </div>
  );
}

function DiscussList({ rows }: { rows: Row[] }) {
  if (!rows.length) return <div className="card p-5 text-sm text-muted">Nothing to discuss: no big AI-vs-panel gaps, reviewer disagreements, low-confidence AI scores or integrity flags.</div>;
  return (
    <div className="card overflow-auto">
      <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 pl-3">Submission</th><th>Why</th><th>AI</th><th>Panel</th><th>Spread</th><th>Final</th></tr></thead>
        <tbody>{rows.map((r) => (
          <tr key={r.id} className="border-b border-line align-top">
            <td className="py-2 pl-3"><Link className="text-brand-700 hover:underline" to={`/ideas/${r.id}`}>{r.project_id} · {r.title}</Link></td>
            <td className="text-orange-700">{r.discuss.join("; ")}</td>
            <td className="tabular-nums">{r.p2_ai_score ?? "–"}</td><td className="tabular-nums">{r.p2_panel_avg ?? "–"} <span className="text-xs text-muted">({r.p2_reviews_count})</span></td>
            <td className="tabular-nums">{r.p2_panel_stdev ?? "–"}</td><td className="tabular-nums">{r.final_score ?? "–"}</td>
          </tr>))}</tbody></table>
    </div>
  );
}

interface Opts {
  steps: { key: string; label: string; models: string }[]; presets: { key: string; label: string; steps: string[] }[];
  status: { submissions: number; done: Record<string, number>; failed: Record<string, number> };
  settings: Record<string, unknown>; stt_engine_effective: string; ffmpeg: boolean;
}

function RunDialog({ onClose, onStarted }: { onClose: () => void; onStarted: (jobId: number) => void }) {
  const [o, setO] = useState<Opts | null>(null);
  const [steps, setSteps] = useState<string[]>([]);
  const [force, setForce] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<Opts>("/api/finals/options").then((r) => { setO(r); setSteps(r.presets[0].steps); }).catch((e) => setErr(e.message)); }, []);
  const preset = o?.presets.find((p) => p.steps.join() === steps.join())?.key ?? "custom";
  async function start() {
    try { const r = await api.post<{ job_id: number }>("/api/pipeline/phase2", { steps, force }); onStarted(r.job_id); } catch (e) { setErr((e as Error).message); }
  }
  return (
    <Modal open title="Run the final-round evaluation" onClose={onClose}>
      {!o ? <ErrorNote error={err} /> : <div className="space-y-3">
        <p className="text-sm text-muted">{o.status.submissions} submissions. Steps whose inputs did not change are reused, so re-running is cheap.</p>
        <select className="input" value={preset} onChange={(e) => { const p = o.presets.find((x) => x.key === e.target.value); if (p) setSteps(p.steps); }}>
          {o.presets.map((p) => <option key={p.key} value={p.key}>{p.label}</option>)}<option value="custom" disabled>Custom selection</option></select>
        <div className="space-y-1">{o.steps.map((s, k) => (
          <label key={s.key} className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={steps.includes(s.key)} onChange={(e) => setSteps(o.steps.map((x) => x.key).filter((x) => x === s.key ? e.target.checked : steps.includes(x)))} />
            <span className="w-5 text-muted">{k + 1}</span><span className="flex-1">{s.label}</span>
            {s.models && <span className="text-[11px] text-muted">{s.models}</span>}
            <span className="text-[11px] text-muted w-20 text-right">{o.status.done[s.key] ?? 0} done{o.status.failed[s.key] ? <span className="text-rose-700"> · {o.status.failed[s.key]} failed</span> : ""}</span>
          </label>))}</div>
        <div className="text-xs text-muted">Speech-to-text: <b>{o.stt_engine_effective}</b>{!o.ffmpeg && <span className="text-rose-700"> · ffmpeg is not installed: videos cannot be analysed</span>}. Change in Scoring & media settings.</div>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} /> Redo the chosen steps even if nothing changed</label>
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button><button className="btn-primary" disabled={!steps.length} onClick={start}>Start</button></div>
      </div>}
    </Modal>
  );
}

function FinalSettings({ onSaved }: { onSaved: () => void }) {
  const [o, setO] = useState<Opts | null>(null);
  const [v, setV] = useState<Record<string, unknown>>({});
  const [conns, setConns] = useState<{ id: number; name: string; kind: string }[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.get<Opts>("/api/finals/options").then((r) => { setO(r); setV(r.settings); }).catch((e) => setErr(e.message));
    api.get<{ id: number; name: string; kind: string }[]>("/api/llm/connections").then(setConns).catch(() => {});
  }, []);
  if (!o) return <ErrorNote error={err} />;
  const set = (k: string, val: unknown) => setV({ ...v, [k]: val });
  const num = (k: string) => (v[k] == null || v[k] === "" ? "" : String(v[k]));
  async function save() {
    setErr(null); setMsg("");
    const body: Record<string, unknown> = {};
    for (const [k, val] of Object.entries(v)) body[k] = ["stt_engine", "stt_model", "eval_mode", "hackathon_start", "hackathon_end"].includes(k) ? val : val === "" || val == null ? null : Number(val);
    try { await api.put("/api/settings", body); setMsg("Saved."); onSaved(); } catch (e) { setErr((e as Error).message); }
  }
  const w = Number(v.final_ai_weight ?? 0.4);
  return (
    <div className="grid lg:grid-cols-2 gap-4 max-w-[1200px]">
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Final score</div>
        <label className="block text-sm">AI weight: <b>{Math.round(w * 100)}%</b> AI · <b>{100 - Math.round(w * 100)}%</b> panel
          <input type="range" min={0} max={1} step={0.05} value={w} onChange={(e) => set("final_ai_weight", Number(e.target.value))} className="w-full" /></label>
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label>Reviews needed before a score is final<input className="input" type="number" min={0} value={num("final_min_reviews")} onChange={(e) => set("final_min_reviews", e.target.value)} /></label>
          <label>Points of disagreement that need discussion<input className="input" type="number" min={1} value={num("disagreement_gap")} onChange={(e) => set("disagreement_gap", e.target.value)} /></label>
        </div>
        <p className="text-xs text-muted">The panel average uses reviewer normalisation when it is turned on (Admin → Settings), so strict and lenient reviewers count the same.</p>
        <div className="font-semibold pt-2">AI scoring</div>
        <label className="block text-sm">Mode<select className="input" value={String(v.eval_mode ?? "per_criterion")} onChange={(e) => set("eval_mode", e.target.value)}>
          <option value="per_criterion">One call per criterion, every score cites evidence (recommended)</option>
          <option value="single">One call for all criteria (cheaper, no citations)</option></select></label>
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label>Code read per team (characters)<input className="input" type="number" value={num("code_read_budget")} onChange={(e) => set("code_read_budget", e.target.value)} /></label>
          <label>Module summaries per team<input className="input" type="number" value={num("code_max_modules")} onChange={(e) => set("code_max_modules", e.target.value)} /></label>
          <label>Hackathon start (commits before are flagged)<input className="input" type="date" value={String(v.hackathon_start ?? "")} onChange={(e) => set("hackathon_start", e.target.value)} /></label>
          <label>Hackathon end<input className="input" type="date" value={String(v.hackathon_end ?? "")} onChange={(e) => set("hackathon_end", e.target.value)} /></label>
        </div>
      </div>
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Demo videos</div>
        <label className="block text-sm">Speech-to-text<select className="input" value={String(v.stt_engine ?? "auto")} onChange={(e) => set("stt_engine", e.target.value)}>
          <option value="auto">Automatic (connection below if set, else local faster-whisper, else off)</option>
          <option value="openai">Whisper-compatible server (OpenAI API format)</option>
          <option value="faster-whisper">Local faster-whisper on this server</option>
          <option value="off">Off: only transcripts the teams upload</option></select></label>
        <div className="grid grid-cols-2 gap-3 text-sm">
          <label>Speech-to-text connection<select className="input" value={String(v.stt_connection_id ?? "")} onChange={(e) => set("stt_connection_id", e.target.value || null)}>
            <option value="">(none)</option>{conns.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.kind})</option>)}</select></label>
          <label>Model<input className="input" value={String(v.stt_model ?? "")} placeholder="whisper-1 / large-v3 / small" onChange={(e) => set("stt_model", e.target.value)} /></label>
          <label>Key frames per video<input className="input" type="number" value={num("video_max_frames")} onChange={(e) => set("video_max_frames", e.target.value)} /></label>
          <label>Scene-change sensitivity (0.1–0.6)<input className="input" type="number" step={0.05} value={num("video_scene_threshold")} onChange={(e) => set("video_scene_threshold", e.target.value)} /></label>
        </div>
        <p className="text-xs text-muted">Now using: <b>{o.stt_engine_effective}</b>. Key frames are described by the <Link className="underline" to="/admin">vision model</Link> (Admin → AI models), e.g. a VL model on your GPU server. {o.ffmpeg ? "ffmpeg is installed." : <span className="text-rose-700">ffmpeg is not installed on this server.</span>} The connection is any OpenAI-compatible endpoint with /audio/transcriptions (OpenAI, faster-whisper-server, speaches, vLLM).</p>
      </div>
      <div className="lg:col-span-2 flex items-center gap-3"><button className="btn-primary" onClick={save}>Save settings</button>{msg && <span className="text-sm text-emerald-700">{msg}</span>}<ErrorNote error={err} /></div>
    </div>
  );
}

interface LinkRow {
  idea_id: number; project_id: string; title: string; status: string; submitter: string; email: string; has_link: boolean;
  active: boolean; can_upload: boolean; reason: string; last_access_at: string | null; access_count: number;
  submitted_at: string | null; artifacts: Record<string, boolean>; locked: boolean; alerts: string[];
  edit_enabled: boolean; can_edit: boolean; edit_reason: string; edited_at: string | null;
  [ideaField: string]: unknown;  // the idea's own fields (team name, problem statement, form answers, reference data)
}

const subsTheme = themeQuartz.withParams({ fontSize: 13, headerFontSize: 12, rowHeight: 44, headerHeight: 36, accentColor: "#2952d9", borderColor: "#e2e8f0" });
const PORTAL_REASON: Record<string, string> = { open: "uploads open", portal_closed: "portal closed", link_inactive: "link not activated", deadline_passed: "deadline passed", no_link: "no link yet", closed_decided: "decided", submitted_locked: "submitted · locked" };
const UPD_REASON: Record<string, string> = { open: "can update", not_enabled: "", closed: "updates closed", deadline_passed: "deadline passed", no_fields: "no fields chosen", closed_decided: "decided" };
const linkState = (r: LinkRow) => (r.active ? "active" : r.has_link ? "inactive" : "not created");
const updState = (r: LinkRow) => (r.edit_enabled ? (r.can_edit ? "allowed" : UPD_REASON[r.edit_reason] || r.edit_reason) : "");
const SUB_QUICK: { key: string; label: string; test: (r: LinkRow) => boolean }[] = [
  { key: "all", label: "All", test: () => true },
  { key: "active", label: "Link active", test: (r) => r.active },
  { key: "inactive", label: "Not activated", test: (r) => !r.active },
  { key: "visited", label: "Visited", test: (r) => r.access_count > 0 },
  { key: "not_visited", label: "Not visited", test: (r) => r.access_count === 0 },
  { key: "submitted", label: "Submitted", test: (r) => !!r.submitted_at },
  { key: "not_submitted", label: "Not submitted", test: (r) => !r.submitted_at },
  { key: "locked", label: "Locked", test: (r) => r.locked },
  { key: "upd_allowed", label: "Updates allowed", test: (r) => r.edit_enabled },
  { key: "updated", label: "Updated idea", test: (r) => !!r.edited_at },
  { key: "flagged", label: "⚠ To check", test: (r) => r.alerts.length > 0 },
];
const SUB_LOCKED = ["project_id", "title"];
const SUB_DEFAULT = ["submitter", "status", "link", "updates", "edited_at", "access_count", "source", "doc", "video", "submitted_at", "actions"];

function Submissions({ onChange, ideas }: { onChange: () => void; ideas: IdeaRow[] }) {
  const [data, setData] = useState<{ updates?: { open: boolean; deadline: string; deadline_passed: boolean; fields: number }; portal_open: boolean; deadline: string; deadline_passed: boolean; require_email_code: boolean;
    lock_after_submit: boolean; proxy_hint: string; links: LinkRow[] } | null>(null);
  const [activityFor, setActivityFor] = useState<LinkRow | null>(null);
  const [sel, setSel] = useState<number[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [copied, setCopied] = useState<number | null>(null);
  const [mailOpen, setMailOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [quick, setQuick] = useState("all");
  const [gridApi, setGridApi] = useState<GridApi<LinkRow> | null>(null);
  const { user } = useAuth();
  const load = useCallback(() => api.get<NonNullable<typeof data>>("/api/final-round/links").then(setData).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  const { active: formFields } = useFormFields();
  const { fields: refs } = useReferenceFields();
  // each link row also carries its idea's fields, so they can be shown, searched, sorted and filtered
  const links = useMemo<LinkRow[]>(() => {
    const byId = new Map(ideas.map((i) => [i.id, i]));
    return (data?.links ?? []).map((l) => ({ ...byId.get(l.idea_id), ...l }));
  }, [data, ideas]);
  const presets = useMemo<ColumnPreset[]>(() => {
    const problem = formFields.filter((f) => f.role === "problem").map((f) => f.data_key);
    const listed = formFields.filter((f) => f.show_in_list).map((f) => f.data_key);
    return [
      { key: "default", label: "Default", hint: "Link, updates, visits, files and submission", cols: SUB_DEFAULT },
      { key: "idea", label: "With idea details", hint: "Default plus team name, problem statement and the fields shown in Shortlisting",
        cols: [...SUB_DEFAULT, "team_name", ...problem, ...listed, ...refs.filter((f) => f.show_in_list).map((f) => `ref_${f.key}`)] },
      { key: "idea_only", label: "Idea fields only", hint: "Team and every answer on the entry form",
        cols: ["submitter", "team_name", "team_members", "repo_url", "video_url", ...formFields.filter((f) => f.scope !== "update").map((f) => f.data_key), "actions"] },
      ...(formFields.some((f) => f.scope === "update") ? [{ key: "answers", label: "Answers", hint: "Updates, plus the teams' answers to your update questions",
        cols: ["submitter", "updates", "edited_at", ...formFields.filter((f) => f.scope === "update").map((f) => f.data_key), "actions"] }] : []),
      { key: "all", label: "All columns", hint: "Show everything", cols: "all" },
    ];
  }, [formFields, refs]);
  const shown = useMemo(() => links.filter((SUB_QUICK.find((q) => q.key === quick) ?? SUB_QUICK[0]).test), [links, quick]);
  const counts = useMemo(() => Object.fromEntries(SUB_QUICK.map((q) => [q.key, links.filter(q.test).length])), [links]);

  const act = useCallback(async (path: string, body: object, done: (r: Record<string, number>) => string) => {
    setErr(null); setMsg("");
    try { const r = await api.post<Record<string, number>>(path, body); setMsg(done(r)); load(); onChange(); } catch (e) { setErr((e as Error).message); }
  }, [load, onChange]);
  const copy = useCallback(async (r: LinkRow) => {
    const { url } = await api.get<{ url: string }>(`/api/final-round/links/${r.idea_id}`);
    const full = url.startsWith("/") ? window.location.origin + import.meta.env.BASE_URL.replace(/\/$/, "") + url : url;
    try { await navigator.clipboard.writeText(full); setCopied(r.idea_id); setTimeout(() => setCopied(null), 1500); }
    catch { setMsg(`Link for ${r.project_id}: ${full}`); }
    load();
  }, [load]);
  const regenerate = useCallback((r: LinkRow) => act(`/api/final-round/links/${r.idea_id}/regenerate`, {},
    () => `New link created for ${r.project_id}. The old link no longer works. Use Copy link or Email submission links to share it.`), [act]);

  const yesNo = (k: string) => ({ colId: k, headerName: k === "doc" ? "Doc" : k === "source" ? "Source" : "Video", initialWidth: 85,
    valueGetter: (p: { data?: LinkRow }) => (p.data?.artifacts[k] ? "yes" : "no"),
    cellRenderer: (p: ICellRendererParams<LinkRow>) => (p.value === "yes" ? <span className="text-emerald-700">✓</span> : <span className="text-slate-300">—</span>),
    cellClass: "text-center" }) as ColDef<LinkRow>;
  const dateCol = (field: string, headerName: string, extra: Partial<ColDef<LinkRow>> = {}): ColDef<LinkRow> => ({
    field, headerName, initialWidth: 160, filter: "agDateColumnFilter",
    filterValueGetter: (p) => { const v = p.data?.[field] as string | null; return v ? new Date(v.endsWith("Z") || v.includes("+") ? v : v + "Z") : null; },
    valueFormatter: (p) => fmtDate(p.value) || "—", ...extra });

  const urlCol = (field: string, headerName: string): ColDef<LinkRow> => ({ field, headerName, initialWidth: 120, initialHide: true, tooltipField: field,
    cellRenderer: (p: ICellRendererParams<LinkRow>) => (typeof p.value === "string" && /^https?:\/\//.test(p.value)
      ? <a className="text-brand-700 underline" href={p.value} target="_blank" rel="noreferrer">open</a> : (p.value as string) || "") });
  const cols = useMemo<(ColDef<LinkRow> | ColGroupDef<LinkRow>)[]>(() => [{ headerName: "Link & submission", children: [
    { field: "project_id", headerName: "ID", initialWidth: 110, initialPinned: "left", initialSort: "asc" },
    { field: "title", headerName: "Idea", initialWidth: 280, initialPinned: "left", tooltipField: "title",
      cellRenderer: (p: ICellRendererParams<LinkRow>) => <Link className="text-brand-700 font-medium" to={`/ideas/${p.data?.idea_id}`}>{p.value}</Link> },
    { field: "submitter", headerName: "Submitter", initialWidth: 150 },
    { field: "email", headerName: "Email", initialWidth: 200, initialHide: true },
    { field: "status", initialWidth: 160, cellRenderer: (p: ICellRendererParams<LinkRow>) => <StatusBadge status={p.value} /> },
    { colId: "link", headerName: "Link", initialWidth: 230, valueGetter: (p) => (p.data ? `${linkState(p.data)}${p.data.locked ? " · locked" : ""} · ${PORTAL_REASON[p.data.reason] || p.data.reason}` : ""),
      cellRenderer: (p: ICellRendererParams<LinkRow>) => { const r = p.data!; return (
        <span className="flex items-center gap-1 text-xs">
          <span className={`chip ${r.active ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{linkState(r)}</span>
          {r.locked && <span className="chip bg-slate-100 text-slate-700" title="Submitted and locked">🔒</span>}
          <span className="text-muted truncate">{PORTAL_REASON[r.reason] || r.reason}</span>
        </span>); } },
    { colId: "alerts", headerName: "Alerts", initialWidth: 180, valueGetter: (p) => p.data?.alerts.join("; ") || "",
      cellRenderer: (p: ICellRendererParams<LinkRow>) => p.data?.alerts.length ? <button className="text-amber-700 text-xs hover:underline truncate" title={p.data.alerts.join("\n")}
        onClick={() => setActivityFor(p.data!)}>⚠ {p.data.alerts[0]}{p.data.alerts.length > 1 ? ` +${p.data.alerts.length - 1}` : ""}</button> : null },
    { colId: "updates", headerName: "Updates", initialWidth: 140, valueGetter: (p) => (p.data ? updState(p.data) : ""),
      cellRenderer: (p: ICellRendererParams<LinkRow>) => p.value ? <span className={`chip text-xs ${p.data?.can_edit ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{p.value}</span> : <span className="text-muted">—</span> },
    dateCol("edited_at", "Last update", { cellRenderer: (p: ICellRendererParams<LinkRow>) => p.value
      ? <button className="text-brand-700 hover:underline text-xs" title="See what changed" onClick={() => setActivityFor(p.data!)}>{fmtDate(p.value)}</button> : <span className="text-muted">—</span> }),
    { field: "access_count", headerName: "Visits", initialWidth: 90, filter: "agNumberColumnFilter", cellClass: "tabular-nums" },
    dateCol("last_access_at", "Last visit"),
    yesNo("source"), yesNo("doc"), yesNo("video"),
    dateCol("submitted_at", "Submitted"),
  ] }, { headerName: "Idea fields", children: [
    { field: "team_name", headerName: "Team name", initialWidth: 150, initialHide: true, tooltipField: "team_name" },
    { field: "team_members", headerName: "Members", initialWidth: 200, initialHide: true, tooltipField: "team_members" },
    urlCol("repo_url", "Repository"), urlCol("video_url", "Video link"),
    ...formColumns<LinkRow>(formFields.filter((f) => f.scope !== "update")).map((c) => ({ ...c, initialHide: true })),
  ] },
  ...(formFields.some((f) => f.scope === "update") ? [{ headerName: "Answers to update questions", children:
    formColumns<LinkRow>(formFields.filter((f) => f.scope === "update")).map((c) => ({ ...c, initialHide: true })) }] : []),
  ...(refs.length ? [{ headerName: "Reference data (imported)", children: refColumns<LinkRow>(refs).map((c) => ({ ...c, initialHide: true })) }] : []),
    { colId: "actions", headerName: "", initialWidth: 330, initialPinned: "right", sortable: false, filter: false, resizable: false,
      cellRenderer: (p: ICellRendererParams<LinkRow>) => { const r = p.data!; return (
        <span className="whitespace-nowrap">
          <Link className="btn-ghost" to={`/final/preview/${r.idea_id}`} target="_blank" rel="noreferrer" title="See the team's page exactly as they will (read-only; doesn't count as a visit)">Preview</Link>
          <button className="btn-ghost ml-1" disabled={!r.has_link} title="Who opened the link, from where, and what they did" onClick={() => setActivityFor(r)}>Activity</button>
          <button className="btn-ghost ml-1" onClick={() => copy(r)}>{copied === r.idea_id ? "Copied ✓" : "Copy link"}</button>
          <button className="btn-ghost ml-1" title="Create a new link. The old one stops working immediately." onClick={() => regenerate(r)}>↻</button>
        </span>); } },
  ], [copied, copy, regenerate, formFields, refs]); // eslint-disable-line react-hooks/exhaustive-deps
  const defaultColDef = useMemo<ColDef>(() => ({ sortable: true, filter: true, resizable: true }), []);

  if (!data) return null;
  const ids = sel;
  const upd = data.updates;
  return (
    <div className="flex flex-col flex-1 min-h-0 gap-3">
      <div className={`rounded-lg border px-3 py-2 text-sm flex flex-wrap gap-3 items-center ${data.portal_open ? "border-emerald-200 bg-emerald-50" : "border-amber-200 bg-amber-50"}`}>
        <b>Portal {data.portal_open ? "open" : "closed"}</b>
        {data.deadline && <span>Deadline {fmtDate(data.deadline)}{data.deadline_passed ? " (passed)" : ""}</span>}
        <span>{counts.active}/{links.length} links active · {counts.visited} visited · {counts.submitted} submitted</span>
        {data.require_email_code && <span className="chip bg-brand-50 text-brand-700" title="Changes need a 6-digit code emailed to the idea's address">email code on</span>}
        {data.lock_after_submit && <span className="chip bg-slate-100 text-slate-700" title="Submitting locks a team's entry until you unlock it">lock on submit</span>}
        {counts.flagged > 0 && <button className="chip bg-amber-100 text-amber-800" onClick={() => setQuick("flagged")}>⚠ {counts.flagged} link(s) to check</button>}
        <a className="underline text-brand-700 ml-auto" href={`${import.meta.env.BASE_URL.replace(/\/$/, "")}/admin?tab=final-round`}>Rules, deadline &amp; portal settings →</a>
      </div>
      {upd && <div className={`rounded-lg border px-3 py-2 text-sm flex flex-wrap gap-3 items-center ${upd.open ? "border-emerald-200 bg-emerald-50" : "border-line bg-slate-50"}`}>
        <b>Idea updates {upd.open ? "open" : "closed"}</b>
        {upd.deadline && <span>Until {fmtDate(upd.deadline)}{upd.deadline_passed ? " (passed)" : ""}</span>}
        <span>{counts.upd_allowed} allowed · {counts.updated} updated · {upd.fields} field(s) editable</span>
        <a className="underline text-brand-700 ml-auto" href={`${import.meta.env.BASE_URL.replace(/\/$/, "")}/admin?tab=final-round`}>Fields, deadline &amp; open/close →</a>
      </div>}
      {data.proxy_hint && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">{data.proxy_hint}</div>}
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <div className="flex gap-1.5 flex-wrap">
          {SUB_QUICK.filter((q) => q.key === "all" || q.key === quick || counts[q.key] > 0).map((q) => (
            <button key={q.key} onClick={() => setQuick(q.key)}
              className={`chip border px-2.5 py-1 ${quick === q.key ? "bg-brand-600 text-white border-brand-600" : "bg-white border-line text-slate-700 hover:bg-slate-50"}`}>
              {q.label} <span className="ml-1 opacity-70">{counts[q.key]}</span>
            </button>))}
        </div>
        <div className="flex items-center gap-2">
          <input className="input w-56" placeholder="Search all columns…" value={search} onChange={(e) => setSearch(e.target.value)} />
          {user && <ViewManager gridApi={gridApi} page="final_submissions" userId={user.id} presets={presets} defaultPreset="default" locked={SUB_LOCKED} quick={quick} setQuick={setQuick} />}
          <ColumnChooser gridApi={gridApi} presets={presets} locked={SUB_LOCKED} />
        </div>
      </div>
      <div className="flex flex-wrap gap-2 items-center">
        <span className="text-sm text-muted">{sel.length} selected</span>
        <button className="btn-success" disabled={!sel.length} onClick={() => act("/api/final-round/links/activate", { ids, active: true }, (r) => `Activated ${r.updated} link(s).`)}>Activate links</button>
        <button className="btn-ghost" disabled={!sel.length} onClick={() => act("/api/final-round/links/activate", { ids, active: false }, (r) => `Deactivated ${r.updated} link(s).`)}>Deactivate</button>
        <button className="btn-ghost" disabled={!sel.length} title="Let teams that submitted (and were locked) change their entry again"
          onClick={() => act("/api/final-round/links/unlock", { ids }, (r) => `Unlocked ${r.updated} entr${r.updated === 1 ? "y" : "ies"} for changes.`)}>🔓 Unlock</button>
        <button className="btn-ghost" disabled={!sel.length} title="Queue a 'your submission link' email for each selected team (review in Email Outbox)"
          onClick={() => act("/api/final-round/invite", { ids }, (r) => `${r.queued} email(s) ${r.auto_send_job ? "being sent" : "queued in the Email Outbox"}${r.need_address ? `; ${r.need_address} need an address` : ""}.`)}>✉ Email submission links</button>
        <span className="w-px h-5 bg-line mx-1" />
        <button className="btn-ghost" disabled={!sel.length} title="Let the selected teams correct the chosen fields of their idea through their link"
          onClick={() => act("/api/final-round/updates/enable", { ids, active: true }, (r) => `Idea updates allowed for ${r.updated} team(s).`)}>✎ Allow idea updates</button>
        <button className="btn-ghost" disabled={!sel.length} onClick={() => act("/api/final-round/updates/enable", { ids, active: false }, (r) => `Idea updates stopped for ${r.updated} team(s).`)}>Stop updates</button>
        <button className="btn-ghost" disabled={!sel.length} title="Queue a 'review and update your idea' email for each selected team that may update (review in Email Outbox)"
          onClick={() => act("/api/final-round/updates/invite", { ids }, (r) => `${r.queued} update email(s) ${r.auto_send_job ? "being sent" : "queued in the Email Outbox"}${r.need_address ? `; ${r.need_address} need an address` : ""}${r.skipped ? `; ${r.skipped} skipped (updates not allowed for them)` : ""}.`)}>✉ Email update links</button>
        {isAdmin(user) && <button className="btn-ghost" title="Send an email you wrote (Admin > Email templates > Custom emails) to selected or all final participants"
          onClick={() => setMailOpen(true)}>✉ Custom email…</button>}
        {sel.length > 0 && <button className="btn-ghost" onClick={() => gridApi?.deselectAll()}>Clear</button>}
      </div>
      {mailOpen && <CustomEmailDialog selected={ids} onClose={() => setMailOpen(false)}
        onDone={(m) => { setMailOpen(false); setErr(null); setMsg(m); }} />}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700 break-all">{msg}</div>}
      <div className="flex-1 min-h-[420px]">
        <AgGridReact<LinkRow> theme={subsTheme} rowData={shown} columnDefs={cols} defaultColDef={defaultColDef}
          getRowId={(p) => String(p.data.idea_id)} quickFilterText={search}
          rowSelection={{ mode: "multiRow", checkboxes: true, headerCheckbox: true, enableClickSelection: false, selectAll: "filtered" }}
          selectionColumnDef={{ pinned: "left", width: 44 }}
          onSelectionChanged={(e) => setSel(e.api.getSelectedRows().map((r) => r.idea_id))}
          onGridReady={(e) => setGridApi(e.api)} tooltipShowDelay={300} enableCellTextSelection
          overlayNoRowsTemplate={links.length ? "No ideas match these filters." : "No shortlisted ideas yet."} />
      </div>
      {activityFor && <ActivityDialog row={activityFor} onClose={() => setActivityFor(null)}
        onAction={(m) => { setActivityFor(null); setErr(null); setMsg(m); load(); onChange(); }} />}
    </div>
  );
}

interface Activity {
  project_id: string; title: string; active: boolean; locked: boolean; submitted_at: string | null; alerts: string[];
  addresses: { ip: string; count: number; last: string }[];
  values_shown?: boolean;
  events: { at: string; ip: string; user_agent: string; action: string; detail: string; changes?: { field: string; old?: string; new?: string }[] | null }[];
}
const ACTION_LABEL: Record<string, string> = {
  view: "Opened the page", upload: "Uploaded", remove: "Removed a file", details: "Saved details", submit: "Submitted",
  code_sent: "Asked for an email code", code_ok: "Entered the right code", code_wrong: "Entered a wrong code", code_failed: "Code email failed",
  rate_limited: "Slowed down: too many requests", unlocked: "Unlocked", regenerated: "Link replaced",
  idea_update: "Updated idea details", updates_on: "Idea updates allowed", updates_off: "Idea updates stopped",
};

/** What one save of idea details changed: before → after for admins, the field names for reviewers. */
function ChangeList({ changes }: { changes: { field: string; old?: string; new?: string }[] }) {
  const val = (v: string | undefined, cls: string) => v?.trim()
    ? <span className={`whitespace-pre-wrap break-words ${cls}`}>{v.length > 1500 ? v.slice(0, 1500) + "…" : v}</span>
    : <span className="italic text-muted">(empty)</span>;
  return (
    <ul className="mt-1 space-y-1">{changes.map((c, i) => (
      <li key={i} className="rounded border border-line bg-slate-50 px-2 py-1">
        <div className="font-medium text-slate-700">{c.field}</div>
        {c.new !== undefined && <div className="grid grid-cols-[auto_1fr] gap-x-2 mt-0.5">
          <span className="text-muted">Before</span>{val(c.old, "text-slate-500 line-through decoration-slate-300")}
          <span className="text-muted">After</span>{val(c.new, "text-slate-900")}
        </div>}
      </li>))}</ul>
  );
}
const WARN = new Set(["code_wrong", "rate_limited", "code_failed"]);

/** Short browser description from a user agent, e.g. "Chrome · Windows". */
function browserOf(ua: string) {
  if (!ua) return "";
  const b = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari"
    : /curl|python|wget|httpx|axios|go-http|java/i.test(ua) ? `Script (${ua.split(/[ /]/)[0]})` : ua.slice(0, 30);
  const os = /Windows/.test(ua) ? "Windows" : /Mac OS/.test(ua) ? "macOS" : /Android/.test(ua) ? "Android" : /iPhone|iPad/.test(ua) ? "iOS" : /Linux/.test(ua) ? "Linux" : "";
  return os ? `${b} · ${os}` : b;
}

function ActivityDialog({ row, onClose, onAction }: { row: LinkRow; onClose: () => void; onAction: (msg: string) => void }) {
  const [a, setA] = useState<Activity | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<Activity>(`/api/final-round/links/${row.idea_id}/activity`).then(setA).catch((e) => setErr(e.message)); }, [row.idea_id]);
  async function act(path: string, body: object, msg: string) {
    try { await api.post(path, body); onAction(msg); } catch (e) { setErr((e as Error).message); }
  }
  return (
    <Modal open wide title={`Link activity: ${row.project_id} · ${row.title}`} onClose={onClose}>
      {!a ? <ErrorNote error={err} /> : <div className="space-y-3">
        {a.alerts.length > 0 && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">⚠ In the last 24 hours: {a.alerts.join("; ")}.
          If this isn't the team, replace the link (the old one stops working at once) and send the new one.</div>}
        <div className="flex flex-wrap gap-2 items-center text-sm">
          <span className={`chip ${a.active ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{a.active ? "active" : "inactive"}</span>
          {a.locked && <span className="chip bg-slate-100 text-slate-700">🔒 submitted · locked</span>}
          <span className="ml-auto" />
          {a.locked && <button className="btn-ghost" onClick={() => act("/api/final-round/links/unlock", { ids: [row.idea_id] }, `Unlocked ${row.project_id} for changes.`)}>🔓 Unlock</button>}
          <button className="btn-ghost" onClick={() => act("/api/final-round/links/activate", { ids: [row.idea_id], active: !a.active }, `${a.active ? "Deactivated" : "Activated"} the link for ${row.project_id}.`)}>{a.active ? "Deactivate" : "Activate"}</button>
          <button className="btn-ghost" title="Create a new link. The old one, and every browser confirmed with an email code, stop working at once."
            onClick={() => act(`/api/final-round/links/${row.idea_id}/regenerate`, {}, `New link created for ${row.project_id}. The old link no longer works. Use Copy link or Email submission links to share it.`)}>↻ Replace link</button>
        </div>
        {a.addresses.length > 0 && <div className="text-xs"><span className="text-muted">Addresses: </span>
          {a.addresses.map((x) => <span key={x.ip} className="chip bg-slate-100 text-slate-700 mr-1 font-mono" title={`last ${fmtDate(x.last)}`}>{x.ip} ×{x.count}</span>)}</div>}
        <div className="border border-line rounded-lg max-h-[50vh] overflow-auto">
          <table className="w-full text-xs"><thead className="sticky top-0 bg-white"><tr className="text-left text-muted border-b border-line"><th className="p-2">When</th><th>What</th><th>Address</th><th>Browser</th></tr></thead>
            <tbody>{a.events.map((e, i) => (
              <tr key={i} className={`border-b border-line align-top ${WARN.has(e.action) ? "bg-amber-50" : ""}`}>
                <td className="p-2 whitespace-nowrap">{fmtDate(e.at)}</td>
                <td className="py-2 pr-2">{ACTION_LABEL[e.action] || e.action}
                  {e.changes?.length ? <ChangeList changes={e.changes} /> : e.detail && <span className="text-muted">: {e.detail}</span>}</td>
                <td className="font-mono pr-2">{e.ip}</td><td className="pr-2" title={e.user_agent}>{browserOf(e.user_agent)}</td>
              </tr>))}
              {!a.events.length && <tr><td colSpan={4} className="p-4 text-center text-muted">Nothing yet: the team hasn't opened the link.</td></tr>}</tbody></table>
        </div>
        <p className="text-xs text-muted">Page visits are recorded once per address and browser every 10 minutes. The newest 300 entries are shown.
          {a.values_shown === false && " Only admins see the values before and after an idea update."}</p>
        <ErrorNote error={err} />
      </div>}
    </Modal>
  );
}
