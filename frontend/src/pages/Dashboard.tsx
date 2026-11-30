import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { ErrorNote, Spinner, Stat, StatusBadge } from "../components/ui";
import { eq, ideasLink, range } from "../filters";
import { ChartCard, useDrill, useInsights } from "./Insights";

interface Dash {
  total: number; status: Record<string, number>; clusters: Record<string, number>;
  score_histogram: { bucket: string; count: number; lo: number; hi: number }[]; score_mean: number | null; shortlist_quota: number; cut_score: number | null;
  shortlisted: number; min_reviews: number; under_reviewed: number; duplicates: number; outliers: number; docs_failed: number; pipeline_errors: number;
  reviewers: { user: string; name: string; submitted: number; total: number; assigned?: number; assigned_done?: number; mean?: number; stdev?: number; bias?: number }[];
  biggest_disagreements: { id: number; title: string; ai_score: number; panel_avg: number; gap: number }[];
  llm_usage: { provider: string; model: string; calls: number; input_tokens: number; output_tokens: number; failures: number }[];
}

const FUNNEL = ["INGESTED", "PROCESSING", "AI_SCREENED", "IN_REVIEW", "SHORTLISTED", "ON_HOLD", "REJECTED", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED"];

export default function Dashboard() {
  const [d, setD] = useState<Dash | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const nav = useNavigate();
  const barHit = useRef(false);
  const insights = useInsights();
  const drill = useDrill();
  useEffect(() => { api.get<Dash>("/api/dashboard").then(setD).catch((e) => setErr(e.message)); }, []);
  if (err) return <div className="p-6"><ErrorNote error={err} /></div>;
  if (!d) return <Spinner />;
  if (d.total === 0) return (
    <div className="p-8"><div className="card p-8 text-center max-w-xl mx-auto">
      <h2 className="text-lg font-semibold">No ideas yet</h2>
      <p className="text-sm text-muted mt-1 mb-4">Import the idea spreadsheet to get started. The AI pipeline runs automatically after import.</p>
      <Link className="btn-primary" to="/import">Import ideas</Link></div></div>
  );
  const cutBucket = d.cut_score != null ? d.score_histogram.find((b) => d.cut_score! >= b.lo && d.cut_score! < b.hi)?.bucket ?? null : null;
  const pinned = (insights.charts || []).filter((c) => c.state.pinned);
  const clusterData = Object.entries(d.clusters).map(([k, v]) => ({ k, v }));
  return (
    <div className="p-5 space-y-4 max-w-[1400px]">
      <h1 className="text-xl font-semibold">Dashboard</h1>
      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-8 gap-3">
        <Stat label="Ideas" value={d.total} onClick={() => nav("/ideas")} />
        <Stat label="Shortlisted" value={`${d.shortlisted}/${d.shortlist_quota}`} hint="vs quota" tone={d.shortlisted > d.shortlist_quota ? "text-orange-600" : ""} onClick={() => nav(ideasLink([], "shortlisted"))} />
        <Stat label="Mean AI score" value={d.score_mean ?? "–"} onClick={d.score_mean != null ? () => nav(ideasLink([range("ai_score", d.score_mean, null)])) : undefined} hint={d.score_mean != null ? "click: ideas above the mean" : undefined} />
        <Stat label="Under-reviewed" value={d.under_reviewed} hint={`< ${d.min_reviews} reviews`} tone={d.under_reviewed ? "text-orange-600" : ""} onClick={() => nav(ideasLink([range("reviews_count", null, d.min_reviews)], "undecided"))} />
        <Stat label="Possible duplicates" value={d.duplicates} onClick={() => nav(ideasLink([], "dupes"))} />
        <Stat label="Outliers" value={d.outliers} onClick={() => nav(ideasLink([], "outliers"))} />
        <Stat label="Docs failed" value={d.docs_failed} tone={d.docs_failed ? "text-rose-600" : ""} onClick={() => nav(ideasLink([], "docs"))} />
        <Stat label="Pipeline errors" value={d.pipeline_errors} tone={d.pipeline_errors ? "text-rose-600" : ""} onClick={() => nav(ideasLink([], "docs"))} />
      </div>
      <div className="grid lg:grid-cols-2 gap-4">
        <div className="card p-4">
          <div className="flex justify-between"><div className="label">AI score distribution <span className="normal-case font-normal">· click a bar</span></div>{d.cut_score != null && <span className="text-xs text-muted">Quota cut line ≈ {d.cut_score}</span>}</div>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={d.score_histogram} style={{ cursor: "pointer" }} onClick={(st) => { if (barHit.current) { barHit.current = false; return; } const b = d.score_histogram[Number(st?.activeTooltipIndex)]; if (b) nav(ideasLink([range("ai_score", b.lo, b.hi)])); }}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="bucket" tick={{ fontSize: 11 }} /><YAxis allowDecimals={false} tick={{ fontSize: 11 }} width={28} /><Tooltip />
              {cutBucket && <ReferenceLine x={cutBucket} stroke="#e11d48" strokeDasharray="4 4" />}
              <Bar dataKey="count" radius={[4, 4, 0, 0]} cursor="pointer" onClick={(x: { payload?: { lo: number; hi: number } }) => { if (x?.payload) { barHit.current = true; nav(ideasLink([range("ai_score", x.payload.lo, x.payload.hi)])); } }}>{d.score_histogram.map((b) => <Cell key={b.bucket} fill={b.lo >= 70 ? "#059669" : b.lo >= 50 ? "#3b6cf6" : "#94a3b8"} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="card p-4">
          <div className="label">Ideas per theme <span className="normal-case font-normal">· click a bar</span></div>
          <ResponsiveContainer width="100%" height={Math.max(220, clusterData.length * 22)}>
            <BarChart data={clusterData} layout="vertical" margin={{ left: 10 }} style={{ cursor: "pointer" }} onClick={(st) => { if (barHit.current) { barHit.current = false; return; } const c = clusterData[Number(st?.activeTooltipIndex)]; if (c) nav(ideasLink([eq("cluster_label", c.k === "Unclustered" ? "" : c.k)])); }}><XAxis type="number" allowDecimals={false} tick={{ fontSize: 11 }} /><YAxis type="category" dataKey="k" width={250} tick={{ fontSize: 11 }} interval={0} /><Tooltip /><Bar dataKey="v" name="Ideas" fill="#3b6cf6" radius={[0, 4, 4, 0]} cursor="pointer" onClick={(x: { payload?: { k: string } }) => { if (x?.payload) { barHit.current = true; nav(ideasLink([eq("cluster_label", x.payload.k === "Unclustered" ? "" : x.payload.k)])); } }} /></BarChart>
          </ResponsiveContainer>
        </div>
      </div>
      <div className="grid lg:grid-cols-3 gap-4">
        <div className="card p-4">
          <div className="label">Pipeline status</div>
          {FUNNEL.filter((s) => d.status[s]).map((s) => <Link key={s} to={ideasLink([eq("status", s)])} className="flex justify-between py-1 text-sm rounded hover:bg-slate-50 px-1 -mx-1"><StatusBadge status={s} /><b className="tabular-nums">{d.status[s]}</b></Link>)}
        </div>
        <div className="card p-4">
          <div className="label">Reviewer progress & calibration</div>
          <table className="w-full text-sm"><thead><tr className="text-xs text-muted text-left"><th>Reviewer</th><th title="Assigned ideas reviewed / assigned">Assigned</th><th title="All submitted reviews">Reviewed</th><th title="Mean overall score given">Mean</th><th title="Average difference vs other reviewers on the same ideas">Bias</th></tr></thead>
            <tbody>{d.reviewers.map((r) => <tr key={r.user} className="border-t border-line"><td className="py-1.5">{r.name || r.user}</td>
              <td className="tabular-nums">{r.assigned ? <Link className="text-brand-700 hover:underline" to={ideasLink([eq("assigned_users", r.user)])} title="Open this reviewer's assigned ideas">{r.assigned_done}/{r.assigned}</Link> : <span className="text-muted">–</span>}</td>
              <td className="tabular-nums">{r.submitted}</td><td className="tabular-nums">{r.mean ?? "–"}</td>
              <td className={`tabular-nums ${Math.abs(r.bias ?? 0) >= 10 ? "text-orange-700 font-semibold" : ""}`}>{r.bias != null ? (r.bias > 0 ? `+${r.bias}` : r.bias) : "–"}</td></tr>)}</tbody></table>
          <p className="text-xs text-muted mt-2">Bias of ±10 or more marks a lenient or harsh reviewer. Turn on normalisation in Admin → Settings.</p>
        </div>
        <div className="card p-4">
          <div className="label">Biggest AI vs panel disagreements</div>
          {d.biggest_disagreements.length === 0 ? <p className="text-sm text-muted">No submitted reviews yet.</p> :
            d.biggest_disagreements.map((x) => <Link key={x.id} to={`/ideas/${x.id}`} className="flex justify-between py-1 text-sm hover:bg-slate-50"><span className="truncate pr-2 text-brand-700">{x.title}</span><span className={`tabular-nums ${x.gap > 0 ? "text-emerald-700" : "text-rose-700"}`}>{x.gap > 0 ? "+" : ""}{x.gap}</span></Link>)}
        </div>
      </div>
      {pinned.length > 0 && insights.rows && <>
        <div className="flex justify-between items-end"><div className="label !mb-0">Your charts</div><Link className="text-xs text-brand-700 hover:underline" to="/insights">Edit in Insights →</Link></div>
        <div className="grid xl:grid-cols-2 gap-4">
          {pinned.map((c) => <ChartCard key={c.id} spec={c.state} rows={insights.rows!} fields={insights.fields} quota={insights.quota} {...drill} height={240} />)}
        </div>
      </>}
      {pinned.length === 0 && <p className="text-xs text-muted">Want a chart here? Build one in <Link className="text-brand-700 underline" to="/insights">Insights</Link> and pin it.</p>}
      <div className="card p-4">
        <div className="label">LLM usage</div>
        <table className="w-full text-sm"><thead><tr className="text-xs text-muted text-left"><th>Provider</th><th>Model</th><th>Calls</th><th>Input tokens</th><th>Output tokens</th><th>Failures</th></tr></thead>
          <tbody>{d.llm_usage.map((u) => <tr key={u.provider + u.model} className="border-t border-line"><td className="py-1.5">{u.provider}</td><td>{u.model}</td><td>{u.calls}</td><td className="tabular-nums">{u.input_tokens.toLocaleString()}</td><td className="tabular-nums">{u.output_tokens.toLocaleString()}</td><td>{u.failures}</td></tr>)}</tbody></table>
      </div>
    </div>
  );
}
