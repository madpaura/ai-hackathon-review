import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { canReview, isAdmin, useAuth } from "../auth";
import { ErrorNote, Modal, RecBadge, Spinner, Stat, fmtDate } from "../components/ui";
import { CompareView, fx, pct, type Compare, type Run } from "./Runs";

interface Source {
  id: number; run_id: number; name: string; kind: string; notes: string; filename: string; mapping: Record<string, string>;
  options: Opts; rows: number; matched: number; ideas_matched: number; unmatched: number; has_score: boolean;
  has_recommendation: boolean; criteria: string[]; mean: number | null; created_by: string; created_at: string;
}
interface Field { label: string; group: "match" | "value" | "criteria" }
interface Opts { score_min?: number; score_max?: number; crit_min?: number; crit_max?: number; higher_is_better?: boolean; rec_map?: Record<string, string>; score_from_rank?: boolean }
interface Preview { token: string; filename: string; rows: number; headers: string[]; fields: Record<string, Field>; mapping: Record<string, string | null>; options: Opts; reused_from: string; sample: Record<string, string>[] }
interface Check {
  rows: number; matched: number; unmatched: number; ideas_matched: number; ideas_total: number; methods: Record<string, number>;
  unmatched_rows: { row_no: number; key: string }[]; options: Required<Omit<Opts, "score_from_rank">> & { score_from_rank?: boolean };
  score_stats: { n: number; min: number | null; max: number | null; mean: number | null };
  rec_values: { raw: string; n: number; as: string }[];
  sample: { row_no: number; key: string; idea_id: number | null; match_method: string; raw_score: string; score: number | null; raw_recommendation: string; recommendation: string; criteria: Record<string, number> }[];
  issues: { level: "error" | "warning" | "info"; message: string }[];
}
interface CritRow { key: string; name: string; n: number; spearman: number | null; ours_mean: number; theirs_mean: number; mean_diff: number; mean_abs_diff: number }
interface ExtCompare extends Compare {
  rec_matrix: Record<string, Record<string, number>>; rec_n: number; rec_agreement: number | null; kappa: number | null;
  criteria: CritRow[]; by_theme: { theme: string; n: number; mean_diff: number; mean_abs_diff: number }[]; source_id: number; against: number;
}
interface RowDetail {
  id: number; row_no: number; key: string; idea_id: number | null; project_id: string; title: string; match_method: string; raw_score: string;
  score: number | null; rank: number | null; raw_recommendation: string; recommendation: string; reviewer: string; comment: string;
  criteria: Record<string, number>; raw: Record<string, string>;
}
interface IdeaLite { id: number; project_id: string; title: string }

const RECS = ["SHORTLIST", "CONSIDER", "REJECT"];
const KIND: Record<string, string> = { ai: "Other AI", human: "Human review", other: "Other" };
const rhoWord = (r: number | null | undefined) => r == null ? "not enough data" : r >= 0.7 ? "strong" : r >= 0.4 ? "moderate" : r >= 0.2 ? "weak" : "little or no";

export default function External() {
  const { user } = useAuth();
  const ops = canReview(user);
  const admin = isAdmin(user);
  const [sources, setSources] = useState<Source[] | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [sp, setSp] = useSearchParams();
  const sid = Number(sp.get("source")) || 0;
  const against = Number(sp.get("against") ?? 0) || 0;
  const [importing, setImporting] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [confirmDel, setConfirmDel] = useState<number | null>(null);

  const load = useCallback(() => api.get<Source[]>("/api/external").then((s) => {
    setSources(s);
    setSp((cur): Record<string, string> | URLSearchParams => {
      const id = Number(cur.get("source"));
      if (s.length && !s.some((x) => x.id === id)) return { source: String(s[0].id) };
      if (!s.length && cur.get("source")) return {};
      return cur;
    }, { replace: true });
  }).catch((e) => setErr(e.message)), [setSp]);
  useEffect(() => { load(); api.get<Run[]>("/api/runs").then(setRuns).catch(() => {}); }, [load]);

  async function remove(s: Source) {
    setErr(null);
    try { await api.del(`/api/external/${s.id}`); setConfirmDel(null); load(); } catch (e) { setErr((e as Error).message); }
  }
  if (!sources) return <Spinner />;
  const cur = sources.find((s) => s.id === sid);

  return (
    <div className="p-5 space-y-4 max-w-[1500px]">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div><h1 className="text-xl font-semibold">External reviews</h1>
          <p className="text-sm text-muted max-w-4xl">Import scores for the same projects from another review system (another AI tool, an earlier panel, a vendor), map its columns to the portal's fields, and see where it agrees or disagrees with this portal's AI and with your panel. Imported scores never change the live scores.</p></div>
        {ops && <button className="btn-primary" onClick={() => setImporting(true)}>+ Import scores</button>}
      </div>
      <ErrorNote error={err} />

      {sources.length === 0 ? (
        <div className="card p-6 text-sm text-muted space-y-2">
          <p>No external scores yet.</p>
          <p>You need a spreadsheet (.xlsx or .csv) with one row per project (or per reviewer per project) containing:</p>
          <ul className="list-disc ml-6"><li>something that identifies the project: Project ID (best), idea title, submitter email, employee ID or the problem statement;</li>
            <li>at least one value: an overall score (any scale), a rank, a recommendation/decision, or scores per criterion.</li></ul>
          {ops && <button className="btn-primary mt-2" onClick={() => setImporting(true)}>+ Import scores</button>}
        </div>
      ) : (
        <div className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 pl-3">Source</th><th>Type</th><th>Rows</th><th>Ideas matched</th><th>Has</th><th>Imported</th><th /></tr></thead>
            <tbody>{sources.map((s) => (
              <tr key={s.id} className={`border-b border-line align-top cursor-pointer ${s.id === sid ? "bg-brand-50/60" : "hover:bg-slate-50"}`} onClick={() => setSp({ source: String(s.id) })}>
                <td className="py-2 pl-3 font-medium">{s.name}<div className="text-xs text-muted font-normal">{s.filename}</div>
                  {s.notes && <div className="text-xs text-muted font-normal max-w-md">{s.notes}</div>}</td>
                <td className="text-xs pt-2.5">{KIND[s.kind] ?? s.kind}</td>
                <td className="tabular-nums pt-2.5">{s.rows}</td>
                <td className="tabular-nums pt-2.5">{s.ideas_matched}{s.unmatched > 0 && <span className="text-amber-700 text-xs"> · {s.unmatched} rows unmatched</span>}</td>
                <td className="text-xs pt-2.5">{[s.has_score && "score", s.has_recommendation && "recommendation", s.criteria.length && `${s.criteria.length} criteria`].filter(Boolean).join(", ")}</td>
                <td className="text-xs text-muted pt-2.5">{fmtDate(s.created_at)} · {s.created_by}</td>
                <td className="text-right pr-2 pt-1.5 whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
                  {admin && (confirmDel === s.id
                    ? <><button className="btn-ghost !text-xs" onClick={() => setConfirmDel(null)}>Keep</button><button className="btn-danger !text-xs !py-1" onClick={() => remove(s)}>Delete {s.rows} rows</button></>
                    : <button className="btn-ghost !text-xs !text-rose-700" onClick={() => setConfirmDel(s.id)}>Delete</button>)}
                </td>
              </tr>))}</tbody>
          </table>
        </div>
      )}

      {cur && <SourceView key={cur.id} s={cur} against={against} runs={runs} sources={sources} ops={ops}
        setAgainst={(a) => setSp({ source: String(cur.id), ...(a ? { against: String(a) } : {}) })} onChanged={load} />}
      {ops && <ImportModal open={importing} onClose={() => setImporting(false)} onDone={(s) => { setImporting(false); load().then(() => setSp({ source: String(s.id) })); }} />}
    </div>
  );
}

// ---------------- comparison ----------------
function SourceView({ s, against, setAgainst, runs, sources, ops, onChanged }: {
  s: Source; against: number; setAgainst: (a: number) => void; runs: Run[]; sources: Source[]; ops: boolean; onChanged: () => void;
}) {
  const [c, setC] = useState<ExtCompare | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    setC(null); setErr(null);
    api.get<ExtCompare>(`/api/external/${s.id}/compare?against=${against}`).then(setC).catch((e) => setErr(e.message));
  }, [s.id, against, tick]);
  const changed = () => { setTick((t) => t + 1); onChanged(); };

  const ours = c?.runs[0];
  const theirs = c?.runs[1];
  const pair = c?.pairs[0];
  const label = ours?.name ?? "our scores";
  const summary = useMemo(() => {
    if (!c || !pair || !pair.common) return "";
    const parts = [`Across ${pair.common} ideas, ${s.name} and ${label} show ${rhoWord(pair.spearman)} agreement on the order of ideas${pair.spearman != null ? ` (ρ ${fx(pair.spearman)})` : ""}.`];
    if (pair.mean_diff != null && Math.abs(pair.mean_diff) >= 3) parts.push(`${s.name} scores ${Math.abs(pair.mean_diff)} points ${pair.mean_diff > 0 ? "higher" : "lower"} on average.`);
    if (c.rec_agreement != null) parts.push(`They give the same recommendation ${pct(c.rec_agreement)} of the time.`);
    parts.push(`${pair.top_overlap} of the top ${pair.top_n} ideas are the same in both.`);
    return parts.join(" ");
  }, [c, pair, s.name, label]);

  function downloadCsv() {
    if (!c || !ours || !theirs) return;
    const esc = (v: unknown) => { const t = v == null ? "" : String(v); return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t; };
    const head = ["Project ID", "Title", "Theme", "Status", "Panel avg", `${ours.name} score`, `${ours.name} rec`, `${theirs.name} score`, `${theirs.name} rec`, "Difference"];
    const lines = c.ideas.map((i) => {
      const a = i.runs[String(ours.id)], b = i.runs[String(theirs.id)];
      const d = a?.score != null && b?.score != null ? (b.score - a.score).toFixed(1) : "";
      return [i.project_id, i.title, i.cluster_label, i.status, i.panel_avg, a?.score, a?.recommendation, b?.score, b?.recommendation, d].map(esc).join(",");
    });
    const blob = new Blob([[head.map(esc).join(","), ...lines].join("\n")], { type: "text/csv" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = `${s.name.replace(/\W+/g, "-")}-vs-${ours.name.replace(/\W+/g, "-")}.csv`; a.click(); URL.revokeObjectURL(a.href);
  }

  return (
    <div className="space-y-4">
      <div className="card p-4 flex items-center gap-3 flex-wrap">
        <div className="font-semibold">Compare <span className="text-brand-700">{s.name}</span> with</div>
        <select className="input !w-auto" value={against} onChange={(e) => setAgainst(Number(e.target.value))}>
          <option value={0}>Live AI scores (what Shortlisting shows)</option>
          {runs.filter((r) => r.status === "done").map((r) => <option key={r.id} value={r.id}>Scoring run: {r.name}</option>)}
          {sources.filter((x) => x.id !== s.id).map((x) => <option key={x.id} value={-x.id}>External: {x.name}</option>)}
        </select>
        <div className="ml-auto flex gap-2">
          <Link className="btn-ghost !text-xs" to={`/runs?ids=${against},${-s.id}`}>Open in Scoring runs</Link>
          <button className="btn-ghost !text-xs" disabled={!c} onClick={downloadCsv}>Download CSV</button>
        </div>
      </div>
      <ErrorNote error={err} />
      {!c ? (!err && <Spinner />) : !pair || !pair.common ? (
        <div className="card p-5 text-sm text-muted">No ideas have scores in both. {s.matched === 0 ? "None of this source's rows matched an idea; fix the matches below." : "Pick something else to compare with, or score the ideas first."}</div>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
            <Stat label="Ideas compared" value={pair.common} hint={`${s.ideas_matched} matched in this source`} />
            <Stat label="Rank agreement ρ" value={fx(pair.spearman)} hint={rhoWord(pair.spearman)} tone={pair.spearman != null && pair.spearman >= 0.7 ? "text-emerald-700" : pair.spearman != null && pair.spearman < 0.4 ? "text-rose-700" : undefined} />
            <Stat label="Average difference" value={pair.mean_diff == null ? "–" : `${pair.mean_diff > 0 ? "+" : ""}${pair.mean_diff}`} hint={`${s.name} minus ${label}`} />
            <Stat label="Average gap" value={pair.mean_abs_diff ?? "–"} hint="points on 0–100, either direction" />
            <Stat label="Same recommendation" value={pct(c.rec_agreement)} hint={c.rec_n ? `κ ${fx(c.kappa)} over ${c.rec_n} ideas` : "no recommendations to compare"} />
            <Stat label={`Top ${pair.top_n} overlap`} value={`${pair.top_overlap}/${pair.top_n}`} hint={c.quota ? "shortlist quota" : "top 20%"} />
          </div>
          {summary && <div className="card p-4 text-sm">{summary}</div>}

          <div className="grid xl:grid-cols-3 gap-4">
            {c.rec_n > 0 && <div className="card p-4">
              <div className="label">Recommendations side by side</div>
              <table className="text-sm w-full mt-1"><thead><tr className="text-xs text-muted"><th className="text-left py-1">{label} ↓ / {s.name} →</th>{RECS.map((r) => <th key={r} className="px-1"><RecBadge rec={r} /></th>)}</tr></thead>
                <tbody>{RECS.map((a) => (
                  <tr key={a} className="border-t border-line"><td className="py-1.5"><RecBadge rec={a} /></td>
                    {RECS.map((b) => { const n = c.rec_matrix[a]?.[b] ?? 0; return <td key={b} className={`text-center tabular-nums ${a === b ? "bg-emerald-50 font-semibold" : n ? "bg-amber-50" : "text-muted"}`}>{n}</td>; })}</tr>))}</tbody></table>
              <p className="text-xs text-muted mt-2">Green diagonal: both agree. κ (Cohen's kappa) corrects for agreement by chance: above 0.6 is substantial, below 0.2 is slight.</p>
            </div>}
            {c.criteria.length > 0 && <div className={`card p-4 overflow-x-auto ${c.rec_n ? "xl:col-span-2" : "xl:col-span-3"}`}>
              <div className="label">Criterion by criterion <span className="normal-case font-normal">(1–10)</span></div>
              <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-1">Criterion</th><th>Ideas</th><th>ρ</th><th>{label}</th><th>{s.name}</th><th>Difference</th><th>Average gap</th></tr></thead>
                <tbody>{c.criteria.map((r) => (
                  <tr key={r.key} className="border-b border-line"><td className="py-1.5">{r.name}</td><td className="tabular-nums">{r.n}</td>
                    <td className={`tabular-nums ${r.spearman != null && r.spearman < 0.3 ? "text-rose-700" : ""}`}>{fx(r.spearman)}</td>
                    <td className="tabular-nums">{r.ours_mean}</td><td className="tabular-nums">{r.theirs_mean}</td>
                    <td className={`tabular-nums ${Math.abs(r.mean_diff) >= 1.5 ? "text-orange-700 font-semibold" : ""}`}>{r.mean_diff > 0 ? "+" : ""}{r.mean_diff}</td>
                    <td className="tabular-nums">{r.mean_abs_diff}</td></tr>))}</tbody></table>
              <p className="text-xs text-muted mt-2">Low ρ on a criterion means the two systems read that criterion differently; worth checking its description in the rubric or the prompt.</p>
            </div>}
            {c.by_theme.length > 1 && <div className={`card p-4 overflow-x-auto ${c.criteria.length ? "xl:col-span-3" : c.rec_n ? "xl:col-span-2" : "xl:col-span-3"}`}>
              <div className="label">Where they differ most, by theme</div>
              <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-1">Theme</th><th>Ideas</th><th>Average difference</th><th>Average gap</th></tr></thead>
                <tbody>{c.by_theme.slice(0, 12).map((t) => (
                  <tr key={t.theme} className="border-b border-line"><td className="py-1.5">{t.theme}</td><td className="tabular-nums">{t.n}</td>
                    <td className={`tabular-nums ${Math.abs(t.mean_diff) >= 10 ? "text-orange-700 font-semibold" : ""}`}>{t.mean_diff > 0 ? "+" : ""}{t.mean_diff}</td><td className="tabular-nums">{t.mean_abs_diff}</td></tr>))}</tbody></table>
              <p className="text-xs text-muted mt-2">Positive: {s.name} scores this theme higher than {label}.</p>
            </div>}
          </div>
          <CompareView c={c} />
        </>
      )}
      <RowsCard s={s} ops={ops} onChanged={changed} />
    </div>
  );
}

// ---------------- rows & matching ----------------
function RowsCard({ s, ops, onChanged }: { s: Source; ops: boolean; onChanged: () => void }) {
  const [rows, setRows] = useState<RowDetail[] | null>(null);
  const [ideas, setIdeas] = useState<IdeaLite[]>([]);
  const [show, setShow] = useState<"unmatched" | "all">(s.unmatched ? "unmatched" : "all");
  const [open, setOpen] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => api.get<{ rows_detail: RowDetail[] }>(`/api/external/${s.id}`).then((d) => setRows(d.rows_detail)).catch((e) => setErr(e.message)), [s.id]);
  useEffect(() => { load(); if (ops) api.get<IdeaLite[]>("/api/ideas").then(setIdeas).catch(() => {}); }, [load, ops]);

  async function setMatch(r: RowDetail, idea_id: number | null) {
    setErr(null);
    try { await api.post(`/api/external/${s.id}/rows/${r.id}/match`, { idea_id }); await load(); onChanged(); } catch (e) { setErr((e as Error).message); }
  }
  async function rematch() {
    setErr(null); setMsg("");
    try { const o = await api.post<{ newly_matched: number }>(`/api/external/${s.id}/rematch`); setMsg(o.newly_matched ? `${o.newly_matched} more rows matched.` : "No new matches found."); await load(); onChanged(); }
    catch (e) { setErr((e as Error).message); }
  }
  const shown = (rows ?? []).filter((r) => (show === "all" || !r.idea_id) &&
    (!q || `${r.key} ${r.project_id} ${r.title} ${r.reviewer}`.toLowerCase().includes(q.toLowerCase())));
  const unmatched = (rows ?? []).filter((r) => !r.idea_id).length;

  return (
    <div className="card p-4 space-y-2">
      <div className="flex items-center gap-3 flex-wrap">
        <div className="font-semibold">Imported rows</div>
        <span className="text-xs text-muted">{rows?.length ?? "…"} rows · {unmatched ? <span className="text-amber-700">{unmatched} not matched to an idea</span> : "all matched"}</span>
        <div className="ml-auto flex items-center gap-2 text-sm">
          <input className="input !w-56 !py-1" placeholder="Search rows" value={q} onChange={(e) => setQ(e.target.value)} />
          <select className="input !w-auto !py-1" value={show} onChange={(e) => setShow(e.target.value as typeof show)}><option value="unmatched">Unmatched only</option><option value="all">All rows</option></select>
          {ops && unmatched > 0 && <button className="btn-ghost !text-xs" onClick={rematch} title="Try matching again, e.g. after importing more ideas">Match again</button>}
        </div>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      {!rows ? <Spinner /> : shown.length === 0 ? <p className="text-sm text-muted">{show === "unmatched" ? "Every row is matched to an idea." : "No rows."}</p> : (
        <div className="overflow-x-auto max-h-[520px] overflow-y-auto">
          <table className="w-full text-sm"><thead className="sticky top-0 bg-white"><tr className="text-left text-xs text-muted border-b border-line">
            <th className="py-1.5">Row</th><th>In the file</th><th>Matched idea</th><th>How</th><th>Score</th><th>Recommendation</th><th>Reviewer</th><th /></tr></thead>
            <tbody>{shown.slice(0, 500).map((r) => (
              <Fragment key={r.id}>
                <tr className="border-b border-line align-top">
                  <td className="py-1.5 tabular-nums text-xs text-muted">{r.row_no}</td>
                  <td className="max-w-[240px] truncate" title={r.key}>{r.key}</td>
                  <td className="max-w-[300px]">{r.idea_id ? <Link className="text-brand-700 hover:underline truncate block" to={`/ideas/${r.idea_id}`}>{r.project_id} · {r.title}</Link>
                    : ops ? <select className="input !py-0.5 !text-xs border-amber-300 bg-amber-50" value="" onChange={(e) => e.target.value && setMatch(r, Number(e.target.value))}>
                      <option value="">Pick the idea…</option>{ideas.map((i) => <option key={i.id} value={i.id}>{i.project_id} · {i.title.slice(0, 80)}</option>)}</select>
                      : <span className="text-amber-700 text-xs">not matched</span>}</td>
                  <td className="text-xs text-muted">{r.match_method}</td>
                  <td className="tabular-nums whitespace-nowrap">{r.score ?? "–"}{r.raw_score && <span className="text-xs text-muted"> ({r.raw_score})</span>}</td>
                  <td className="text-xs">{r.recommendation ? <RecBadge rec={r.recommendation} /> : null} <span className="text-muted">{r.raw_recommendation !== r.recommendation ? r.raw_recommendation : ""}</span></td>
                  <td className="text-xs max-w-[140px] truncate">{r.reviewer}</td>
                  <td className="text-right whitespace-nowrap">
                    <button className="btn-ghost !text-xs" onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? "Hide" : "Details"}</button>
                    {ops && r.idea_id && <button className="btn-ghost !text-xs" onClick={() => setMatch(r, null)} title="Wrong idea? Unmatch it and pick the right one">Unmatch</button>}
                  </td>
                </tr>
                {open === r.id && <tr className="border-b border-line bg-slate-50/60"><td /><td colSpan={7} className="py-2 text-xs space-y-1">
                  {r.comment && <div><span className="text-muted">Comment:</span> {r.comment}</div>}
                  {Object.keys(r.criteria).length > 0 && <div><span className="text-muted">Criteria (1–10):</span> {Object.entries(r.criteria).map(([k, v]) => `${k} ${v}`).join(" · ")}</div>}
                  {Object.keys(r.raw).length > 0 && <div className="grid md:grid-cols-2 gap-x-6">{Object.entries(r.raw).map(([k, v]) => <div key={k} className="truncate" title={v}><span className="text-muted">{k}:</span> {v}</div>)}</div>}
                </td></tr>}
              </Fragment>))}</tbody></table>
          {shown.length > 500 && <p className="text-xs text-muted mt-1">Showing 500 of {shown.length}; search to narrow down.</p>}
        </div>
      )}
    </div>
  );
}

// ---------------- import wizard ----------------
function ImportModal({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (s: Source) => void }) {
  const [p, setP] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [opts, setOpts] = useState<Opts>({});
  const [chk, setChk] = useState<Check | null>(null);
  const [name, setName] = useState("");
  const [kind, setKind] = useState("ai");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (open) { setP(null); setChk(null); setErr(null); setName(""); setNotes(""); setKind("ai"); setOpts({}); } }, [open]);

  async function upload(f: File) {
    setBusy(true); setErr(null);
    const fd = new FormData(); fd.append("file", f);
    try {
      const r = await api.post<Preview>("/api/external/preview", fd);
      setP(r); setMapping(r.mapping); setOpts(r.options || {});
      setName(r.reused_from || f.name.replace(/\.[^.]+$/, ""));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const key = JSON.stringify([mapping, opts]);
  useEffect(() => {
    if (!p) return;
    setChecking(true);
    const t = setTimeout(() => {
      api.post<Check>("/api/external/check", { token: p.token, mapping, options: opts }).then((c) => { setChk(c); setErr(null); })
        .catch((e) => setErr(e.message)).finally(() => setChecking(false));
    }, 350);
    return () => clearTimeout(t);
  }, [p, key]); // eslint-disable-line react-hooks/exhaustive-deps

  async function commit() {
    if (!p) return;
    setBusy(true); setErr(null);
    try { onDone(await api.post<Source>("/api/external/commit", { token: p.token, filename: p.filename, mapping, options: opts, name, kind, notes })); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const eff = chk?.options;
  const setOpt = (k: keyof Opts, v: unknown) => setOpts({ ...opts, [k]: v });
  const errors = chk?.issues.filter((i) => i.level === "error") ?? [];
  const groups: [string, string, string][] = [
    ["match", "1. Which columns identify the project?", "Map as many as you have. Rows are matched by Project ID first, then email or employee ID, then title (exact or very similar), then problem statement."],
    ["value", "2. Which columns hold the review?", "Any scale works: you set the range below and everything is converted to 0–100. A rank alone is turned into a score (rank 1 = 100)."],
    ["criteria", "3. Scores per criterion (optional)", "Map the other system's criteria that correspond to your rubric. They are converted to 1–10 so they line up with the portal's criterion scores."],
  ];
  const mappedCrit = Object.entries(mapping).some(([k, v]) => k.startsWith("crit:") && v);

  return (
    <Modal open={open} onClose={onClose} title="Import scores from another system" wide>
      {!p ? (
        <div className="space-y-3">
          <label className="card block p-8 text-center border-2 border-dashed cursor-pointer hover:bg-slate-50">
            <div className="font-medium">{busy ? "Reading…" : "Choose spreadsheet"}</div><div className="text-xs text-muted">.xlsx · .csv · one row per project, or one per reviewer per project</div>
            <input type="file" accept=".xlsx,.xls,.csv" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
          </label>
          <ErrorNote error={err} />
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex justify-between text-sm flex-wrap gap-2"><div><b>{p.filename}</b> · {p.rows} rows · {p.headers.length} columns</div>
            {p.reused_from && <div className="text-emerald-700 text-xs">Same columns as “{p.reused_from}”: its mapping and settings were reused.</div>}</div>

          {groups.map(([g, title, help]) => (
            <div key={g}>
              <div className="font-medium text-sm">{title}</div>
              <p className="text-xs text-muted mb-1.5">{help}</p>
              <div className="grid md:grid-cols-2 gap-x-6 gap-y-1.5">
                {Object.entries(p.fields).filter(([, f]) => f.group === g).map(([f, meta]) => {
                  const col = mapping[f];
                  const ex = col ? p.sample.map((r) => r[col]).find((v) => v !== "" && v != null) : "";
                  return (
                    <div key={f} className="flex items-center gap-2 text-sm">
                      <span className="w-48 shrink-0 truncate" title={meta.label}>{meta.label}</span>
                      <select className={`input !py-1 ${col ? "" : "text-muted"}`} value={col ?? ""} onChange={(e) => setMapping({ ...mapping, [f]: e.target.value || null })}>
                        <option value="">(not in this file)</option>{p.headers.map((h) => <option key={h} value={h}>{h}</option>)}</select>
                      <span className="w-28 shrink-0 text-xs text-muted truncate" title={String(ex ?? "")}>{ex ? `e.g. ${ex}` : ""}</span>
                    </div>);
                })}
              </div>
            </div>))}

          {eff && <div className="grid md:grid-cols-2 gap-4">
            <div className="space-y-2">
              <div className="font-medium text-sm">4. Scales</div>
              {mapping.score && <div className="flex items-center gap-2 text-sm flex-wrap">Overall score runs from
                <input className="input !w-20 !py-0.5" type="number" value={eff.score_min} onChange={(e) => setOpt("score_min", Number(e.target.value))} /> to
                <input className="input !w-20 !py-0.5" type="number" value={eff.score_max} onChange={(e) => setOpt("score_max", Number(e.target.value))} />
                {chk && chk.score_stats.n > 0 && <span className="text-xs text-muted">→ 0–100 here: {chk.score_stats.min}–{chk.score_stats.max}, mean {chk.score_stats.mean}</span>}</div>}
              {mappedCrit && <div className="flex items-center gap-2 text-sm flex-wrap">Criterion scores run from
                <input className="input !w-20 !py-0.5" type="number" value={eff.crit_min} onChange={(e) => setOpt("crit_min", Number(e.target.value))} /> to
                <input className="input !w-20 !py-0.5" type="number" value={eff.crit_max} onChange={(e) => setOpt("crit_max", Number(e.target.value))} /></div>}
              {(mapping.score || mappedCrit) && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!eff.higher_is_better} onChange={(e) => setOpt("higher_is_better", !e.target.checked)} /> Lower is better in this file (e.g. 1 = best)</label>}
              {eff.score_from_rank && <p className="text-xs text-muted">No overall score: the rank is turned into a score (best rank = 100, worst = 0).</p>}
              {!mapping.score && !eff.score_from_rank && <p className="text-xs text-muted">No overall score mapped.</p>}
            </div>
            {chk && chk.rec_values.length > 0 && <div>
              <div className="font-medium text-sm">5. What the recommendation values mean</div>
              <div className="max-h-44 overflow-auto mt-1 space-y-1">{chk.rec_values.map((v) => (
                <div key={v.raw} className="flex items-center gap-2 text-sm"><span className="w-48 truncate" title={v.raw}>“{v.raw}” <span className="text-xs text-muted">×{v.n}</span></span>
                  <select className={`input !w-auto !py-0.5 ${v.as ? "" : "border-amber-300 bg-amber-50"}`} value={v.as} onChange={(e) => setOpt("rec_map", { ...(eff.rec_map || {}), [v.raw]: e.target.value })}>
                    <option value="">(ignore)</option>{RECS.map((r) => <option key={r} value={r}>{r}</option>)}</select></div>))}</div>
            </div>}
          </div>}

          {chk && <div className="border border-line rounded-lg p-3 space-y-2 text-sm">
            <div className="flex items-center gap-3 flex-wrap">
              <span className="font-medium">Check{checking ? "ing…" : ""}</span>
              <span><b>{chk.matched}</b> of {chk.rows} rows match <b>{chk.ideas_matched}</b> ideas{chk.ideas_total ? ` (of ${chk.ideas_total} in the portal)` : ""}</span>
              {Object.entries(chk.methods).map(([m, n]) => <span key={m} className="chip bg-slate-100 text-slate-700">{m}: {n}</span>)}
            </div>
            {chk.issues.map((i, k) => <div key={k} className={i.level === "error" ? "text-rose-700" : i.level === "warning" ? "text-amber-700" : "text-muted"}>{i.message}</div>)}
            {chk.unmatched > 0 && <div className="text-xs text-amber-700">Not matched ({chk.unmatched}): {chk.unmatched_rows.slice(0, 12).map((u) => `row ${u.row_no} “${u.key.slice(0, 40)}”`).join("; ")}{chk.unmatched > 12 ? " …" : ""}. You can import anyway and match these by hand afterwards.</div>}
            <div className="overflow-x-auto"><table className="text-xs w-full"><thead><tr className="text-left text-muted border-b border-line"><th className="py-1">Row</th><th>Identifies as</th><th>Matched</th><th>Score → 0–100</th><th>Recommendation</th><th>Criteria (1–10)</th></tr></thead>
              <tbody>{chk.sample.map((r) => (
                <tr key={r.row_no} className="border-b border-line"><td className="py-1 tabular-nums">{r.row_no}</td><td className="max-w-[200px] truncate">{r.key}</td>
                  <td className={r.idea_id ? "text-emerald-700" : "text-amber-700"}>{r.idea_id ? r.match_method : "no match"}</td>
                  <td className="tabular-nums">{r.raw_score ? `${r.raw_score} → ${r.score ?? "?"}` : r.score ?? ""}</td>
                  <td>{r.raw_recommendation ? `${r.raw_recommendation} → ${r.recommendation || "(ignored)"}` : ""}</td>
                  <td>{Object.entries(r.criteria).map(([k, v]) => `${k} ${v}`).join(", ")}</td></tr>))}</tbody></table></div>
          </div>}

          <div className="grid md:grid-cols-3 gap-3">
            <div><label className="label">Name</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Vendor AI screening, March" /></div>
            <div><label className="label">What produced these scores</label><select className="input" value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="ai">Another AI system</option><option value="human">Human reviewers</option><option value="other">Other</option></select></div>
            <div><label className="label">Notes</label><input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="optional" /></div>
          </div>
          <ErrorNote error={err} />
          <div className="flex justify-between items-center">
            <button className="btn-ghost" onClick={() => setP(null)}>← Choose another file</button>
            <div className="flex gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button>
              <button className="btn-primary" disabled={busy || checking || !chk || errors.length > 0} onClick={commit}>{busy ? "Importing…" : `Import ${p.rows} rows`}</button></div>
          </div>
        </div>
      )}
    </Modal>
  );
}
