import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { PolarAngleAxis, PolarGrid, PolarRadiusAxis, Radar, RadarChart, ResponsiveContainer, Legend, Tooltip } from "recharts";
import { api } from "../api";
import { RefValue } from "../components/Reference";
import { RecBadge, ScoreBar, StatusBadge } from "../components/ui";
import type { CritScore, IdeaRow } from "../types";

type CIdea = IdeaRow & { ai_scores: Record<string, CritScore>; ai_strengths: string[]; ai_weaknesses: string[] };
const COLORS = ["#2952d9", "#059669", "#d97706", "#db2777"];

export default function Compare() {
  const [sp, setSp] = useSearchParams();
  const [all, setAll] = useState<IdeaRow[]>([]);
  const [data, setData] = useState<{ ideas: CIdea[]; criteria: { key: string; name: string }[]; reference?: { key: string; label: string; kind: string }[] } | null>(null);
  const ids = (sp.get("ids") || "").split(",").filter(Boolean);
  useEffect(() => { api.get<IdeaRow[]>("/api/ideas").then(setAll).catch(() => {}); }, []);
  useEffect(() => { if (ids.length) api.get<typeof data>(`/api/compare?ids=${ids.join(",")}`).then(setData); else setData(null); }, [sp]); // eslint-disable-line
  const setIds = (n: string[]) => setSp(n.length ? { ids: n.join(",") } : {});
  const radar = data?.criteria.map((c) => ({ c: c.name.split(" ")[0], ...Object.fromEntries(data.ideas.map((i) => [i.project_id, i.ai_scores?.[c.key]?.score ?? 0])) }));
  return (
    <div className="p-5 space-y-4 max-w-[1400px]">
      <h1 className="text-xl font-semibold">Compare ideas</h1>
      <div className="flex gap-2 flex-wrap items-center">
        {ids.map((id) => { const r = all.find((x) => String(x.id) === id); return <span key={id} className="chip bg-brand-50 text-brand-700 px-2.5 py-1">{r?.project_id || id} <button className="ml-1" onClick={() => setIds(ids.filter((x) => x !== id))}>×</button></span>; })}
        {ids.length < 4 && <select className="input w-80" value="" onChange={(e) => setIds([...ids, e.target.value])}>
          <option value="">+ Add idea (up to 4)…</option>
          {all.filter((r) => !ids.includes(String(r.id))).map((r) => <option key={r.id} value={r.id}>{r.project_id} · {r.title}</option>)}
        </select>}
      </div>
      {data && data.ideas.length > 0 && (
        <>
          <div className="card p-4"><ResponsiveContainer width="100%" height={300}>
            <RadarChart data={radar} outerRadius="75%"><PolarGrid /><PolarAngleAxis dataKey="c" tick={{ fontSize: 11 }} /><PolarRadiusAxis domain={[0, 10]} tick={false} axisLine={false} />
              {data.ideas.map((i, k) => <Radar key={i.id} name={i.project_id} dataKey={i.project_id} stroke={COLORS[k]} fill={COLORS[k]} fillOpacity={0.12} />)}<Legend /><Tooltip /></RadarChart>
          </ResponsiveContainer></div>
          <div className="card overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr className="border-b border-line"><th className="text-left p-3 w-48 text-xs text-muted">Criterion</th>
                {data.ideas.map((i, k) => <th key={i.id} className="text-left p-3 align-top"><span className="inline-block h-2 w-2 rounded-full mr-1.5" style={{ background: COLORS[k] }} /><Link className="text-brand-700" to={`/ideas/${i.id}`}>{i.title}</Link><div className="text-xs text-muted font-mono font-normal">{i.project_id}</div></th>)}</tr></thead>
              <tbody>
                <Row label="Status">{data.ideas.map((i) => <StatusBadge key={i.id} status={i.status} />)}</Row>
                <Row label="AI score">{data.ideas.map((i) => <ScoreBar key={i.id} value={i.ai_score} />)}</Row>
                <Row label="Panel avg">{data.ideas.map((i) => <ScoreBar key={i.id} value={i.panel_avg} />)}</Row>
                <Row label="Rank / cluster">{data.ideas.map((i) => <span key={i.id}>#{i.rank_overall} · {i.cluster_label}</span>)}</Row>
                <Row label="AI recommendation">{data.ideas.map((i) => <RecBadge key={i.id} rec={i.ai_recommendation} />)}</Row>
                {data.criteria.map((c) => {
                  const vals = data.ideas.map((i) => i.ai_scores?.[c.key]?.score ?? 0); const best = Math.max(...vals);
                  return <Row key={c.key} label={c.name}>{data.ideas.map((i, k) => <span key={i.id} className={vals[k] === best ? "font-bold text-emerald-700" : ""} title={i.ai_scores?.[c.key]?.rationale}>{vals[k] || "–"}</span>)}</Row>;
                })}
                {(data.reference || []).map((f) => <Row key={f.key} label={`${f.label} (reference)`}>{data.ideas.map((i) => { const v = (i as unknown as Record<string, unknown>)[`ref_${f.key}`]; return <span key={i.id}>{v == null || v === "" ? "–" : <RefValue kind={f.kind} value={String(v)} />}</span>; })}</Row>)}
                <Row label="Summary">{data.ideas.map((i) => <span key={i.id} className="text-slate-600">{i.ai_summary}</span>)}</Row>
                <Row label="Strengths">{data.ideas.map((i) => <ul key={i.id} className="list-disc pl-4">{i.ai_strengths?.map((s, n) => <li key={n}>{s}</li>)}</ul>)}</Row>
                <Row label="Weaknesses">{data.ideas.map((i) => <ul key={i.id} className="list-disc pl-4">{i.ai_weaknesses?.map((s, n) => <li key={n}>{s}</li>)}</ul>)}</Row>
              </tbody>
            </table>
          </div>
        </>
      )}
      {!ids.length && <p className="text-sm text-muted">Select ideas above, or pick rows in the Shortlisting grid and click <b>Compare</b>.</p>}
    </div>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode[] }) {
  return <tr className="border-b border-line align-top"><td className="p-3 text-xs font-semibold text-muted">{label}</td>{children.map((c, i) => <td key={i} className="p-3">{c}</td>)}</tr>;
}
