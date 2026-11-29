import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api";
import { ErrorNote, Spinner, Stat, StatusBadge } from "../components/ui";

interface Dash {
  total: number; status: Record<string, number>; clusters: Record<string, number>;
  score_histogram: { bucket: string; count: number }[]; score_mean: number | null; shortlist_quota: number; cut_score: number | null;
  shortlisted: number; min_reviews: number; under_reviewed: number; duplicates: number; outliers: number; docs_failed: number; pipeline_errors: number;
  reviewers: { user: string; name: string; submitted: number; total: number; mean?: number; stdev?: number; bias?: number }[];
  biggest_disagreements: { id: number; title: string; ai_score: number; panel_avg: number; gap: number }[];
  llm_usage: { provider: string; model: string; calls: number; input_tokens: number; output_tokens: number; failures: number }[];
}

const FUNNEL = ["INGESTED", "PROCESSING", "AI_SCREENED", "IN_REVIEW", "SHORTLISTED", "ON_HOLD", "REJECTED", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED"];

export default function Dashboard() {
  const [d, setD] = useState<Dash | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<Dash>("/api/dashboard").then(setD).catch((e) => setErr(e.message)); }, []);
  if (err) return <div className="p-6"><ErrorNote error={err} /></div>;
  if (!d) return <Spinner />;
  if (d.total === 0) return (
    <div className="p-8"><div className="card p-8 text-center max-w-xl mx-auto">
      <h2 className="text-lg font-semibold">No ideas yet</h2>
      <p className="text-sm text-muted mt-1 mb-4">Import the idea spreadsheet to get started. The AI pipeline runs automatically after import.</p>
      <Link className="btn-primary" to="/import">Import ideas</Link></div></div>
  );
  const cutBucket = d.cut_score != null ? `${Math.floor(d.cut_score / 10) * 10}-${Math.floor(d.cut_score / 10) * 10 + 9}` : null;
  const clusterData = Object.entries(d.clusters).map(([k, v]) => ({ k, v }));
  return (
    <div className="p-5 space-y-4 max-w-[1400px]">
      <h1 className="text-xl font-semibold">Dashboard</h1>
      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-8 gap-3">
        <Stat label="Ideas" value={d.total} />
        <Stat label="Shortlisted" value={`${d.shortlisted}/${d.shortlist_quota}`} hint="vs quota" tone={d.shortlisted > d.shortlist_quota ? "text-orange-600" : ""} />
        <Stat label="Mean AI score" value={d.score_mean ?? "–"} />
        <Stat label="Under-reviewed" value={d.under_reviewed} hint={`< ${d.min_reviews} reviews`} tone={d.under_reviewed ? "text-orange-600" : ""} />
        <Stat label="Possible duplicates" value={d.duplicates} />
        <Stat label="Outliers" value={d.outliers} />
        <Stat label="Docs failed" value={d.docs_failed} tone={d.docs_failed ? "text-rose-600" : ""} />
        <Stat label="Pipeline errors" value={d.pipeline_errors} tone={d.pipeline_errors ? "text-rose-600" : ""} />
      </div>
      <div className="grid lg:grid-cols-2 gap-4">
        <div className="card p-4">
          <div className="flex justify-between"><div className="label">AI score distribution</div>{d.cut_score != null && <span className="text-xs text-muted">Quota cut line ≈ {d.cut_score}</span>}</div>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={d.score_histogram}><CartesianGrid strokeDasharray="3 3" vertical={false} /><XAxis dataKey="bucket" tick={{ fontSize: 11 }} /><YAxis allowDecimals={false} tick={{ fontSize: 11 }} width={28} /><Tooltip />
              {cutBucket && <ReferenceLine x={cutBucket} stroke="#e11d48" strokeDasharray="4 4" />}
              <Bar dataKey="count" radius={[4, 4, 0, 0]}>{d.score_histogram.map((b) => <Cell key={b.bucket} fill={parseInt(b.bucket) >= 70 ? "#059669" : parseInt(b.bucket) >= 50 ? "#3b6cf6" : "#94a3b8"} />)}</Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="card p-4">
          <div className="label">Ideas per cluster</div>
          <ResponsiveContainer width="100%" height={Math.max(220, clusterData.length * 22)}>
            <BarChart data={clusterData} layout="vertical" margin={{ left: 10 }}><XAxis type="number" allowDecimals={false} tick={{ fontSize: 11 }} /><YAxis type="category" dataKey="k" width={170} tick={{ fontSize: 11 }} interval={0} /><Tooltip /><Bar dataKey="v" fill="#3b6cf6" radius={[0, 4, 4, 0]} /></BarChart>
          </ResponsiveContainer>
        </div>
      </div>
      <div className="grid lg:grid-cols-3 gap-4">
        <div className="card p-4">
          <div className="label">Pipeline status</div>
          {FUNNEL.filter((s) => d.status[s]).map((s) => <div key={s} className="flex justify-between py-1 text-sm"><StatusBadge status={s} /><b className="tabular-nums">{d.status[s]}</b></div>)}
        </div>
        <div className="card p-4">
          <div className="label">Reviewer progress & calibration</div>
          <table className="w-full text-sm"><thead><tr className="text-xs text-muted text-left"><th>Reviewer</th><th>Done</th><th title="Mean overall score given">Mean</th><th title="Average difference vs other reviewers on the same ideas">Bias</th></tr></thead>
            <tbody>{d.reviewers.map((r) => <tr key={r.user} className="border-t border-line"><td className="py-1.5">{r.name || r.user}</td><td className="tabular-nums">{r.submitted}/{r.total}</td><td className="tabular-nums">{r.mean ?? "–"}</td>
              <td className={`tabular-nums ${Math.abs(r.bias ?? 0) >= 10 ? "text-orange-700 font-semibold" : ""}`}>{r.bias != null ? (r.bias > 0 ? `+${r.bias}` : r.bias) : "–"}</td></tr>)}</tbody></table>
          <p className="text-xs text-muted mt-2">Bias of ±10 or more marks a lenient or harsh reviewer. Turn on normalisation in Admin → Settings.</p>
        </div>
        <div className="card p-4">
          <div className="label">Biggest AI vs panel disagreements</div>
          {d.biggest_disagreements.length === 0 ? <p className="text-sm text-muted">No submitted reviews yet.</p> :
            d.biggest_disagreements.map((x) => <Link key={x.id} to={`/ideas/${x.id}`} className="flex justify-between py-1 text-sm hover:bg-slate-50"><span className="truncate pr-2 text-brand-700">{x.title}</span><span className={`tabular-nums ${x.gap > 0 ? "text-emerald-700" : "text-rose-700"}`}>{x.gap > 0 ? "+" : ""}{x.gap}</span></Link>)}
        </div>
      </div>
      <div className="card p-4">
        <div className="label">LLM usage</div>
        <table className="w-full text-sm"><thead><tr className="text-xs text-muted text-left"><th>Provider</th><th>Model</th><th>Calls</th><th>Input tokens</th><th>Output tokens</th><th>Failures</th></tr></thead>
          <tbody>{d.llm_usage.map((u) => <tr key={u.provider + u.model} className="border-t border-line"><td className="py-1.5">{u.provider}</td><td>{u.model}</td><td>{u.calls}</td><td className="tabular-nums">{u.input_tokens.toLocaleString()}</td><td className="tabular-nums">{u.output_tokens.toLocaleString()}</td><td>{u.failures}</td></tr>)}</tbody></table>
      </div>
    </div>
  );
}
