import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis } from "recharts";
import { api } from "../api";
import { canReview, isAdmin, useAuth } from "../auth";
import { PALETTE } from "../components/charts";
import { ErrorNote, JobProgress, Modal, RecBadge, Spinner, fmtDate, useJob } from "../components/ui";
import type { PromptGroup } from "../types";

export interface Run {
  id: number; name: string; notes: string; prompt_version: number; prompt_label: string; model: string; scope: number | "all";
  reuse: boolean; status: string; job_id: number | null; scored: number; failed: number; created_by: string; created_at: string;
  finished_at: string | null; applied_at: string | null; applied_by: string;
}
export interface PanelFit { ideas_with_reviews: number; spearman: number | null; mean_abs_gap: number | null; decided: number; tp: number; fp: number; fn: number; tn: number; precision: number | null; recall: number | null; accuracy: number | null }
export interface RunSummary { id: number; external?: boolean; name: string; prompt_label: string; model: string; scored: number; mean: number | null; stdev: number | null; min: number | null; max: number | null; histogram: number[]; recommendations: Record<string, number>; top_n: number; cut_score: number | null; panel: PanelFit }
export interface Pair { a: number; b: number; common: number; spearman: number | null; mean_abs_diff: number | null; mean_diff: number | null; rec_agreement: number | null; top_n: number; top_overlap: number; entered_top: number[]; left_top: number[] }
export interface CmpIdea { id: number; project_id: string; title: string; cluster_label: string; status: string; panel_avg: number | null; decided: number | null; runs: Record<string, { score: number | null; recommendation: string } | null> }
export interface Compare { runs: RunSummary[]; pairs: Pair[]; ideas: CmpIdea[]; quota: number }

export const pct = (v: number | null | undefined) => (v == null ? "–" : `${Math.round(v * 100)}%`);
export const fx = (v: number | null | undefined, d = 2) => (v == null ? "–" : v.toFixed(d));

export default function Runs() {
  const { user } = useAuth();
  const admin = canReview(user);  // run, compare and make live
  const canDelete = isAdmin(user);
  const [runs, setRuns] = useState<Run[] | null>(null);
  const [ext, setExt] = useState<{ id: number; name: string; kind: string; filename: string; ideas_matched: number; rows: number; created_by: string; created_at: string }[]>([]);
  const [sp, setSp] = useSearchParams();
  const sel = useMemo(() => (sp.get("ids") ?? "0").split(",").filter(Boolean).map(Number), [sp]);
  const setSel = (ids: number[]) => setSp(ids.length ? { ids: ids.join(",") } : {}, { replace: true });
  const [cmp, setCmp] = useState<Compare | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [newRun, setNewRun] = useState(false);
  const [msg, setMsg] = useState("");
  const active = runs?.find((r) => ["queued", "running", "paused"].includes(r.status));
  const job = useJob(active?.job_id ?? null, () => load());
  const load = useCallback(() => api.get<Run[]>("/api/runs").then(setRuns).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); api.get<typeof ext>("/api/external").then(setExt).catch(() => {}); }, [load]);
  useEffect(() => {
    if (!sel.length) { setCmp(null); return; }
    api.get<Compare>(`/api/runs/compare?ids=${sel.join(",")}`).then(setCmp).catch((e) => setErr(e.message));
  }, [sel.join(","), runs?.map((r) => `${r.id}:${r.status}:${r.applied_at}`).join()]); // eslint-disable-line react-hooks/exhaustive-deps

  async function apply(r: Run) {
    setErr(null); setMsg("");
    try { const o = await api.post<{ applied: number }>(`/api/runs/${r.id}/apply`); setMsg(`“${r.name}” is now live: ${o.applied} ideas re-scored, prompt ${r.prompt_label} active. Ranks and themes are being recomputed.`); load(); }
    catch (e) { setErr((e as Error).message); }
  }
  async function remove(r: Run) {
    setErr(null);
    try { await api.del(`/api/runs/${r.id}`); setSel(sel.filter((x) => x !== r.id)); load(); } catch (e) { setErr((e as Error).message); }
  }
  if (!runs) return <Spinner />;
  const toggle = (id: number) => setSel(sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id].slice(-6));

  return (
    <div className="p-5 space-y-4 max-w-[1500px]">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div><h1 className="text-xl font-semibold">Scoring runs</h1>
          <p className="text-sm text-muted">Re-score ideas with a different prompt version without touching the live scores, then compare runs with each other and with the panel's own decisions. When a run looks better, make it live. Scores imported from other systems (<Link className="underline" to="/external">External reviews</Link>) can be compared here too.</p></div>
        {admin && <button className="btn-primary" disabled={!!active} onClick={() => setNewRun(true)}>+ New run</button>}
      </div>
      {active && <JobProgress job={job} onChange={load} />}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}

      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 pl-3 pr-3 w-20">Compare</th><th>Run</th><th>Prompt</th><th>Model</th><th>Ideas</th><th>Status</th><th>Created</th><th /></tr></thead>
          <tbody>
            <tr className="border-b border-line bg-slate-50/60">
              <td className="pl-3"><input type="checkbox" checked={sel.includes(0)} onChange={() => toggle(0)} /></td>
              <td className="py-2 font-medium">Live scores<div className="text-xs text-muted font-normal">What everyone sees in Shortlisting today</div></td>
              <td colSpan={6} className="text-xs text-muted">Always available as the baseline.</td>
            </tr>
            {runs.map((r) => (
              <tr key={r.id} className="border-b border-line align-top">
                <td className="pl-3 pt-2.5"><input type="checkbox" checked={sel.includes(r.id)} onChange={() => toggle(r.id)} disabled={r.status !== "done" && r.status !== "cancelled"} /></td>
                <td className="py-2 font-medium">{r.name}{r.applied_at && <span className="chip bg-emerald-100 text-emerald-800 ml-1.5">made live</span>}
                  {r.notes && <div className="text-xs text-muted font-normal max-w-md">{r.notes}</div>}</td>
                <td className="font-mono text-xs pt-2.5"><Link className="text-brand-700 hover:underline" to="/prompts">{r.prompt_label}</Link></td>
                <td className="text-xs pt-2.5">{r.model}</td>
                <td className="tabular-nums pt-2.5">{r.scored}{r.failed ? <span className="text-rose-700"> ({r.failed} failed)</span> : ""}{r.scope !== "all" && <span className="text-xs text-muted"> of {r.scope}</span>}</td>
                <td className="text-xs pt-2.5">{r.status}</td>
                <td className="text-xs text-muted pt-2.5">{fmtDate(r.created_at)} · {r.created_by}</td>
                <td className="text-right whitespace-nowrap pr-2 pt-1.5">
                  {admin && r.status === "done" && !r.applied_at && <button className="btn-ghost !text-xs" onClick={() => apply(r)} title="Copy this run's scores to the live ideas and activate its prompt version">Make live</button>}
                  {canDelete && !["running", "queued", "paused"].includes(r.status) && <button className="btn-ghost !text-xs !text-rose-700" onClick={() => remove(r)}>Delete</button>}
                </td>
              </tr>))}
            {ext.map((x) => (
              <tr key={`x${x.id}`} className="border-b border-line align-top bg-amber-50/30">
                <td className="pl-3 pt-2.5"><input type="checkbox" checked={sel.includes(-x.id)} onChange={() => toggle(-x.id)} /></td>
                <td className="py-2 font-medium">{x.name}<span className="chip bg-amber-100 text-amber-800 ml-1.5">external</span>
                  <div className="text-xs text-muted font-normal">{x.filename}</div></td>
                <td className="text-xs pt-2.5 text-muted">imported</td>
                <td className="text-xs pt-2.5">{x.kind === "ai" ? "Other AI" : x.kind === "human" ? "Human review" : "Other"}</td>
                <td className="tabular-nums pt-2.5">{x.ideas_matched}</td>
                <td className="text-xs pt-2.5">done</td>
                <td className="text-xs text-muted pt-2.5">{fmtDate(x.created_at)} · {x.created_by}</td>
                <td className="text-right pr-2 pt-1.5"><Link className="btn-ghost !text-xs" to={`/external?source=${x.id}`}>Details</Link></td>
              </tr>))}
            {runs.length === 0 && <tr><td colSpan={8} className="p-4 text-sm text-muted">No runs yet. {admin ? "Start one with + New run, or from Prompt Studio after editing the scoring prompt." : ""}</td></tr>}
          </tbody>
        </table>
      </div>

      {cmp && <CompareView c={cmp} />}
      {admin && <NewRunModal open={newRun} onClose={() => setNewRun(false)} onStarted={() => { setNewRun(false); load(); }} />}
    </div>
  );
}

export function CompareView({ c }: { c: Compare }) {
  const [sortBy, setSortBy] = useState<"move" | "title">("move");
  const [onlyMoved, setOnlyMoved] = useState(false);
  const name = (id: number) => c.runs.find((r) => r.id === id)?.name ?? `Run ${id}`;
  const base = c.runs[0];
  const ideas = useMemo(() => {
    const ids = c.runs.map((r) => String(r.id));
    const withMove = c.ideas.map((i) => {
      const vals = ids.map((k) => i.runs[k]?.score).filter((v): v is number => v != null);
      return { ...i, move: vals.length > 1 ? Math.max(...vals) - Math.min(...vals) : 0, recFlip: new Set(ids.map((k) => i.runs[k]?.recommendation).filter(Boolean)).size > 1 };
    });
    const list = onlyMoved ? withMove.filter((i) => i.move >= 10 || i.recFlip) : withMove;
    return list.sort((a, b) => (sortBy === "move" ? b.move - a.move : a.title.localeCompare(b.title)));
  }, [c, sortBy, onlyMoved]);
  const pair = (a: number, b: number) => c.pairs.find((p) => (p.a === a && p.b === b) || (p.a === b && p.b === a));
  const titleOf = (id: number) => c.ideas.find((i) => i.id === id)?.title ?? `#${id}`;
  const histData = Array.from({ length: base.histogram.length }, (_, k) => ({ x: k * 5, ...Object.fromEntries(c.runs.map((r) => [r.name, r.histogram[k]])) }));
  const second = c.runs[1];

  return (
    <div className="space-y-4">
      <div className="card p-4 overflow-x-auto">
        <div className="font-semibold mb-1">How each run scores, and how well it agrees with the panel</div>
        <p className="text-xs text-muted mb-3">“Agreement with panel” uses ideas the panel has already reviewed or decided. The AI shortlist for each run is its top {c.quota || "20%"} ideas{c.quota ? " (the shortlist quota)" : ""}. Higher precision means fewer ideas the panel rejected; higher recall means fewer missed ideas the panel shortlisted.</p>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted border-b border-line">
            <th className="py-1.5">Run</th><th>Ideas</th><th>Mean ± sd</th><th>Range</th><th>Cut score</th><th>SHORTLIST / CONSIDER / REJECT</th>
            <th title="Rank correlation between the AI score and the panel average (1 = same order)">ρ vs panel avg</th><th title="Average distance between AI score and panel average">|AI − panel|</th>
            <th title="Of the run's top ideas that the panel has decided, the share the panel shortlisted">Precision</th><th title="Of the ideas the panel shortlisted, the share inside the run's top ideas">Recall</th><th>Accuracy</th></tr></thead>
          <tbody>{c.runs.map((r) => {
            const best = (k: "spearman" | "precision" | "recall" | "accuracy") => {
              const vals = c.runs.map((x) => x.panel[k]).filter((v): v is number => v != null);
              return vals.length > 1 && r.panel[k] === Math.max(...vals) ? "font-semibold text-emerald-700" : "";
            };
            return (
              <tr key={r.id} className="border-b border-line">
                <td className="py-2 font-medium">{r.name}<div className="text-xs text-muted font-normal font-mono">{r.prompt_label}</div></td>
                <td className="tabular-nums">{r.scored}</td>
                <td className="tabular-nums">{r.mean ?? "–"} ± {r.stdev ?? "–"}</td>
                <td className="tabular-nums">{r.min ?? "–"}–{r.max ?? "–"}</td>
                <td className="tabular-nums">{r.cut_score ?? "–"}</td>
                <td className="tabular-nums">{r.recommendations.SHORTLIST} / {r.recommendations.CONSIDER} / {r.recommendations.REJECT}</td>
                <td className={`tabular-nums ${best("spearman")}`}>{fx(r.panel.spearman)}<span className="text-xs text-muted"> n={r.panel.ideas_with_reviews}</span></td>
                <td className="tabular-nums">{r.panel.mean_abs_gap ?? "–"}</td>
                <td className={`tabular-nums ${best("precision")}`}>{pct(r.panel.precision)}</td>
                <td className={`tabular-nums ${best("recall")}`}>{pct(r.panel.recall)}</td>
                <td className={`tabular-nums ${best("accuracy")}`}>{pct(r.panel.accuracy)}<span className="text-xs text-muted"> n={r.panel.decided}</span></td>
              </tr>);
          })}</tbody>
        </table>
        {c.runs.every((r) => !r.panel.ideas_with_reviews && !r.panel.decided) &&
          <p className="text-xs text-amber-700 mt-2">The panel hasn't reviewed or decided any of these ideas yet, so agreement can't be measured. Review a sample of ideas (or record decisions) first; this is what tells you which prompt is more accurate.</p>}
      </div>

      {c.pairs.length > 0 && <div className="card p-4 overflow-x-auto">
        <div className="font-semibold mb-2">Run vs run</div>
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line">
          <th className="py-1.5">Pair</th><th>Common ideas</th><th title="Rank correlation (1 = identical order)">ρ</th><th>Mean change</th><th>Mean |change|</th><th>Same recommendation</th><th>Top-N overlap</th><th>Entered / left the top</th></tr></thead>
          <tbody>{c.pairs.map((p) => (
            <tr key={`${p.a}-${p.b}`} className="border-b border-line align-top">
              <td className="py-2">{name(p.a)} → <b>{name(p.b)}</b></td><td className="tabular-nums">{p.common}</td><td className="tabular-nums">{fx(p.spearman)}</td>
              <td className={`tabular-nums ${(p.mean_diff ?? 0) > 0 ? "text-emerald-700" : (p.mean_diff ?? 0) < 0 ? "text-rose-700" : ""}`}>{p.mean_diff != null && p.mean_diff > 0 ? "+" : ""}{p.mean_diff ?? "–"}</td>
              <td className="tabular-nums">{p.mean_abs_diff ?? "–"}</td><td className="tabular-nums">{pct(p.rec_agreement)}</td>
              <td className="tabular-nums">{p.top_overlap}/{p.top_n}</td>
              <td className="text-xs">{p.entered_top.length > 0 && <div className="text-emerald-700">+ {p.entered_top.slice(0, 6).map(titleOf).join("; ")}{p.entered_top.length > 6 ? ` … (${p.entered_top.length})` : ""}</div>}
                {p.left_top.length > 0 && <div className="text-rose-700">− {p.left_top.slice(0, 6).map(titleOf).join("; ")}{p.left_top.length > 6 ? ` … (${p.left_top.length})` : ""}</div>}</td>
            </tr>))}</tbody></table>
      </div>}

      <div className="grid xl:grid-cols-2 gap-4">
        <div className="card p-4">
          <div className="label">Score distribution per run</div>
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={histData} margin={{ top: 8, right: 16, bottom: 18, left: 4 }}>
              <CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="x" type="number" domain={[0, 100]} tick={{ fontSize: 11 }} label={{ value: "AI score (bins of 5)", position: "insideBottom", offset: -10, fontSize: 11 }} />
              <YAxis allowDecimals={false} tick={{ fontSize: 11 }} width={30} /><Tooltip labelFormatter={(x) => `${x}–${Number(x) + 5}`} /><Legend verticalAlign="top" wrapperStyle={{ fontSize: 11, paddingBottom: 4 }} />
              {c.runs.map((r, k) => <Line key={r.id} dataKey={r.name} stroke={PALETTE[k]} strokeWidth={2} dot={false} type="monotone" isAnimationActive={false} />)}
            </LineChart>
          </ResponsiveContainer>
        </div>
        {second && <div className="card p-4">
          <div className="label">{base.name} vs {second.name} <span className="normal-case font-normal">· dots off the diagonal moved; click to open</span></div>
          <PairScatter c={c} a={base.id} b={second.id} rho={pair(base.id, second.id)?.spearman ?? null} />
        </div>}
      </div>

      <div className="card p-4 overflow-x-auto">
        <div className="flex justify-between items-center mb-2 gap-2 flex-wrap">
          <div className="font-semibold">Idea by idea</div>
          <div className="flex gap-3 text-sm items-center">
            <label className="flex gap-1.5 items-center"><input type="checkbox" checked={onlyMoved} onChange={(e) => setOnlyMoved(e.target.checked)} /> Only moved ≥10 points or changed recommendation</label>
            <select className="input !w-auto" value={sortBy} onChange={(e) => setSortBy(e.target.value as "move" | "title")}><option value="move">Biggest change first</option><option value="title">By title</option></select>
          </div>
        </div>
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line">
          <th className="py-1.5">Idea</th><th>Theme</th><th>Panel</th>{c.runs.map((r) => <th key={r.id}>{r.name}</th>)}<th>Spread</th></tr></thead>
          <tbody>{ideas.slice(0, 300).map((i) => (
            <tr key={i.id} className="border-b border-line">
              <td className="py-1.5 max-w-[360px]"><Link className="text-brand-700 hover:underline truncate block" to={`/ideas/${i.id}`}>{i.title}</Link><span className="text-xs text-muted font-mono">{i.project_id}</span></td>
              <td className="text-xs max-w-[180px] truncate">{i.cluster_label}</td>
              <td className="tabular-nums text-xs">{i.panel_avg ?? ""}{i.decided != null && <span className={`ml-1 chip ${i.decided ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-800"}`}>{i.decided ? "short" : "rej"}</span>}</td>
              {c.runs.map((r) => { const v = i.runs[String(r.id)]; return <td key={r.id} className="tabular-nums whitespace-nowrap">{v ? <>{v.score ?? "–"} <RecBadge rec={v.recommendation} /></> : <span className="text-muted">–</span>}</td>; })}
              <td className={`tabular-nums ${i.move >= 15 ? "text-orange-700 font-semibold" : ""}`}>{i.move ? i.move.toFixed(1) : ""}</td>
            </tr>))}</tbody></table>
        {ideas.length > 300 && <p className="text-xs text-muted mt-2">Showing 300 of {ideas.length}.</p>}
      </div>
    </div>
  );
}

function PairScatter({ c, a, b, rho }: { c: Compare; a: number; b: number; rho: number | null }) {
  const pts = c.ideas.map((i) => ({ id: i.id, title: i.title, x: i.runs[String(a)]?.score, y: i.runs[String(b)]?.score }))
    .filter((p): p is { id: number; title: string; x: number; y: number } => p.x != null && p.y != null);
  return (
    <>
      <ResponsiveContainer width="100%" height={260}>
        <ScatterChart margin={{ top: 8, right: 16, bottom: 18, left: 4 }}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis type="number" dataKey="x" domain={[0, 100]} tick={{ fontSize: 11 }} label={{ value: c.runs.find((r) => r.id === a)?.name, position: "insideBottom", offset: -10, fontSize: 11 }} />
          <YAxis type="number" dataKey="y" domain={[0, 100]} tick={{ fontSize: 11 }} width={30} />
          <ZAxis range={[30, 30]} />
          <Tooltip content={({ payload }) => { const p = payload?.[0]?.payload as { title: string; x: number; y: number } | undefined; return p ? <div className="card px-2 py-1 text-xs shadow"><b>{p.title}</b><div>{p.x} → {p.y}</div></div> : null; }} />
          <ReferenceLine segment={[{ x: 0, y: 0 }, { x: 100, y: 100 }]} stroke="#94a3b8" strokeDasharray="4 4" />
          <Scatter data={pts} fill="#3b6cf6" cursor="pointer" isAnimationActive={false} onClick={(d: { payload?: { id: number } }) => d.payload && window.open(`${import.meta.env.BASE_URL}ideas/${d.payload.id}`, "_blank")} />
        </ScatterChart>
      </ResponsiveContainer>
      <p className="text-xs text-muted">Rank correlation ρ = {fx(rho)} over {pts.length} ideas.</p>
    </>
  );
}

export function NewRunModal({ open, onClose, onStarted, version }: { open: boolean; onClose: () => void; onStarted: (r: Run) => void; version?: number }) {
  const [groups, setGroups] = useState<PromptGroup[]>([]);
  const [v, setV] = useState<number | undefined>(version);
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [scope, setScope] = useState<"all" | "sample">("all");
  const [sample, setSample] = useState(30);
  const [reuse, setReuse] = useState(true);
  const [ideaIds, setIdeaIds] = useState<number[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setErr(null);
    api.get<PromptGroup[]>("/api/prompts").then((g) => { setGroups(g); const sp = g.find((x) => x.key === "score_phase1"); if (!version) setV(sp?.versions.find((x) => x.active)?.version); });
    api.get<{ id: number; ai_score: number | null; reviews_count: number | null; final_decision: string }[]>("/api/ideas").then((rows) => {
      // Sample: every idea the panel has reviewed or decided (that is what accuracy is measured on), topped up across the score range.
      const judged = rows.filter((r) => (r.reviews_count ?? 0) > 0 || r.final_decision);
      const rest = rows.filter((r) => !judged.includes(r)).sort((x, y) => (y.ai_score ?? 0) - (x.ai_score ?? 0));
      const step = Math.max(1, Math.floor(rest.length / Math.max(1, sample - judged.length)));
      setIdeaIds([...judged.map((r) => r.id), ...rest.filter((_, k) => k % step === 0).map((r) => r.id)]);
    });
  }, [open, version, sample]);
  useEffect(() => { if (version) setV(version); }, [version]);
  const versions = groups.find((g) => g.key === "score_phase1")?.versions ?? [];
  const chosen = versions.find((x) => x.version === v);
  const ids = scope === "all" ? null : ideaIds;

  async function start() {
    if (!v) return;
    setBusy(true); setErr(null);
    try { onStarted(await api.post<Run>("/api/runs", { name: name || `v${v}${chosen?.notes ? `: ${chosen.notes}` : ""}`.slice(0, 120), notes, prompt_version: v, idea_ids: ids, reuse })); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <Modal open={open} onClose={onClose} title="New scoring run">
      <div className="space-y-3">
        <div><label className="label">Scoring prompt version</label>
          <select className="input" value={v ?? ""} onChange={(e) => setV(Number(e.target.value))}>
            {versions.map((x) => <option key={x.version} value={x.version}>v{x.version}{x.active ? " (active)" : ""}{x.notes ? ` · ${x.notes}` : ""}</option>)}</select>
          <p className="text-xs text-muted mt-0.5">Edit and save versions in <Link className="underline" to="/prompts" onClick={onClose}>Prompt Studio</Link>. Runs use the current rubric and the scoring model from Admin → AI models; the idea wikis are reused, so only scoring calls are made.</p></div>
        <div><label className="label">Name</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder={`v${v ?? ""}${chosen?.notes ? `: ${chosen.notes}` : ""}`} /></div>
        <div><label className="label">What changed / what you expect</label><textarea className="input" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="e.g. penalise unquantified impact harder; expect fewer SHORTLIST" /></div>
        <div><label className="label">Ideas</label>
          <label className="flex gap-2 text-sm"><input type="radio" checked={scope === "all"} onChange={() => setScope("all")} /> All ideas</label>
          <label className="flex gap-2 text-sm items-center"><input type="radio" checked={scope === "sample"} onChange={() => setScope("sample")} /> A sample of about
            <input className="input !w-20 !py-0.5" type="number" min={5} value={sample} onChange={(e) => setSample(Math.max(5, Number(e.target.value)))} onFocus={() => setScope("sample")} /> ideas (cheaper)</label>
          {scope === "sample" && <p className="text-xs text-muted ml-6">Includes every idea the panel has already reviewed or decided (that is what accuracy is measured against), topped up across the score range: {ideaIds.length} ideas.</p>}</div>
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={reuse} onChange={(e) => setReuse(e.target.checked)} /> Reuse earlier results when prompt, rubric and idea are unchanged</label>
        <p className="text-xs text-muted -mt-2 ml-6">Untick to score everything fresh, e.g. to see how much scores vary between identical runs.</p>
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button><button className="btn-primary" disabled={busy || !v} onClick={start}>{busy ? "Starting…" : "Start run"}</button></div>
      </div>
    </Modal>
  );
}
