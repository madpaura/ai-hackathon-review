import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { ErrorNote, JobProgress, useJob } from "../components/ui";

interface Preview { token: string; filename: string; rows: number; headers: string[]; mapping: Record<string, string | null>; fields: Record<string, string>; unmapped_headers: string[]; sample: Record<string, string>[]; issues: { level: string; row: number | null; message: string }[] }

export default function ImportPage() {
  const [p, setP] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [auto, setAuto] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<{ rows: number; created: number; updated: number; job_id: number | null } | null>(null);
  const job = useJob(result?.job_id ?? null);

  async function upload(f: File) {
    setBusy(true); setErr(null); setResult(null);
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api.post<Preview>("/api/imports/preview", fd); setP(r); setMapping(r.mapping); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function commit() {
    if (!p) return;
    setBusy(true); setErr(null);
    try { setResult(await api.post("/api/imports/commit", { token: p.token, filename: p.filename, mapping, auto_process: auto })); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const errors = p?.issues.filter((i) => i.level === "error") ?? [];
  return (
    <div className="p-5 space-y-4 max-w-[1200px]">
      <div><h1 className="text-xl font-semibold">Import ideas</h1>
        <p className="text-sm text-muted">Upload the idea spreadsheet (.xlsx or .csv). Columns are matched automatically; check the mapping, then import. Re-importing updates existing ideas by <b>Project ID</b> and keeps their reviews. The <b>Attachments</b> column may hold file names, paths under the configured attachment folders, or URLs, separated by <code>;</code> or new lines.</p></div>
      <label className="card block p-6 text-center border-2 border-dashed cursor-pointer hover:bg-slate-50">
        <div className="font-medium">{busy && !p ? "Reading…" : "Choose spreadsheet"}</div><div className="text-xs text-muted">.xlsx · .csv</div>
        <input type="file" accept=".xlsx,.xls,.csv" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
      </label>
      <ErrorNote error={err} />
      {p && !result && (
        <div className="card p-4 space-y-4">
          <div className="flex justify-between"><div className="font-semibold">{p.filename} · {p.rows} rows</div>
            <div className="text-sm">{errors.length ? <span className="text-rose-700">{errors.length} errors</span> : <span className="text-emerald-700">Ready</span>} · {p.issues.length - errors.length} warnings</div></div>
          <div className="grid md:grid-cols-2 gap-x-6 gap-y-2">
            {Object.entries(p.fields).map(([f, label]) => (
              <div key={f} className="flex items-center gap-2 text-sm"><span className="w-56 shrink-0">{label}</span>
                <select className={`input ${mapping[f] ? "" : "border-amber-300 bg-amber-50"}`} value={mapping[f] ?? ""} onChange={(e) => setMapping({ ...mapping, [f]: e.target.value || null })}>
                  <option value="">(not mapped)</option>{p.headers.map((h) => <option key={h} value={h}>{h}</option>)}</select></div>
            ))}
          </div>
          {p.unmapped_headers.length > 0 && <p className="text-xs text-muted">Unmapped columns are kept with each idea: {p.unmapped_headers.join(", ")}</p>}
          {p.issues.length > 0 && <div className="max-h-40 overflow-auto text-sm border border-line rounded-lg p-2">{p.issues.map((i, k) => <div key={k} className={i.level === "error" ? "text-rose-700" : "text-amber-700"}>{i.row ? `Row ${i.row}: ` : ""}{i.message}</div>)}</div>}
          <div className="overflow-x-auto"><table className="text-xs"><thead><tr>{p.headers.map((h) => <th key={h} className="text-left px-2 py-1 border-b border-line whitespace-nowrap">{h}</th>)}</tr></thead>
            <tbody>{p.sample.map((r, i) => <tr key={i}>{p.headers.map((h) => <td key={h} className="px-2 py-1 border-b border-line max-w-[220px] truncate">{r[h]}</td>)}</tr>)}</tbody></table></div>
          <div className="flex justify-between items-center">
            <label className="text-sm flex items-center gap-2"><input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} /> Run the AI pipeline right after import (fetch, extract, wiki, score, cluster)</label>
            <button className="btn-primary" disabled={busy || errors.length > 0} onClick={commit}>Import {p.rows} ideas</button>
          </div>
        </div>
      )}
      {result && (
        <div className="space-y-3">
          <div className="card p-4 text-sm">Imported <b>{result.rows}</b> rows: <b>{result.created}</b> new, <b>{result.updated}</b> updated. <Link className="text-brand-700 underline ml-2" to="/ideas">Open shortlisting →</Link></div>
          {job && <JobProgress job={job} />}
        </div>
      )}
    </div>
  );
}
