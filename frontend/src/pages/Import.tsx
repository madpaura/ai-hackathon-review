import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { isAdmin, useAuth } from "../auth";
import { DeleteConfirm, deletedMessage, type DeleteResult } from "../components/DeleteConfirm";
import { ErrorNote, JobProgress, fmtDate, useJob } from "../components/ui";

interface Batch { id: number; filename: string; rows: number; created: number; updated: number; issues: number; by: string; at: string; ideas_now: number }

interface Preview { token: string; filename: string; rows: number; headers: string[]; mapping: Record<string, string | null>; fields: Record<string, string>; unmapped_headers: string[]; sample: Record<string, string>[]; issues: { level: string; row: number | null; message: string }[] }

export default function ImportPage() {
  const { user } = useAuth();
  const [p, setP] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [after, setAfter] = useState<"full" | "fields" | "none">("full");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<{ rows: number; created: number; updated: number; job_id: number | null } | null>(null);
  const job = useJob(result?.job_id ?? null);
  const [batches, setBatches] = useState<Batch[]>([]);
  const [status, setStatus] = useState<{ delete_allowed: boolean; ideas: number } | null>(null);
  const [del, setDel] = useState<{ kind: "batch"; b: Batch } | { kind: "all" } | null>(null);
  const [info, setInfo] = useState("");
  const loadHistory = useCallback(() => {
    api.get<Batch[]>("/api/imports").then(setBatches).catch(() => {});
    api.get<{ delete_allowed: boolean; ideas: number }>("/api/data/status").then(setStatus).catch(() => {});
  }, []);
  useEffect(() => { loadHistory(); }, [loadHistory, result]);

  async function upload(f: File) {
    setBusy(true); setErr(null); setResult(null);
    const fd = new FormData(); fd.append("file", f);
    try { const r = await api.post<Preview>("/api/imports/preview", fd); setP(r); setMapping(r.mapping); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function commit() {
    if (!p) return;
    setBusy(true); setErr(null);
    try { setResult(await api.post("/api/imports/commit", { token: p.token, filename: p.filename, mapping, auto_process: after !== "none", pipeline_steps: after === "fields" ? ["score", "themes", "similarity"] : null })); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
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
            <label className="text-sm flex items-center gap-2">After import:
              <select className="input !w-auto" value={after} onChange={(e) => setAfter(e.target.value as typeof after)}>
                <option value="full">Run the full AI pipeline (documents, wikis, scores, themes)</option>
                <option value="fields">Score from the form fields only (skip documents and wikis)</option>
                <option value="none">Don't run AI now (run it later from Shortlisting → Run AI pipeline…)</option>
              </select></label>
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

      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-center"><div className="font-semibold">Previous imports</div>
          {status && <span className="text-xs text-muted">{status.ideas} ideas in the system</span>}</div>
        {batches.length === 0 ? <p className="text-sm text-muted">No imports yet.</p> : (
          <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2">File</th><th>When</th><th>By</th><th>Rows</th><th>New / updated</th><th>Ideas now</th><th /></tr></thead>
            <tbody>{batches.map((b) => (
              <tr key={b.id} className="border-b border-line">
                <td className="py-2 font-medium">{b.filename}</td><td className="text-xs">{fmtDate(b.at)}</td><td className="text-xs">{b.by}</td>
                <td className="tabular-nums">{b.rows}</td><td className="tabular-nums">{b.created} / {b.updated}</td>
                <td className="tabular-nums" title="Ideas whose latest import was this file">{b.ideas_now}</td>
                <td className="text-right">{status?.delete_allowed && <button className="btn-ghost !text-rose-700" onClick={() => setDel({ kind: "batch", b })}>Delete {b.ideas_now} idea{b.ideas_now === 1 ? "" : "s"}…</button>}</td>
              </tr>))}</tbody></table>
        )}
        {info && <div className="text-sm text-emerald-700">{info}</div>}
      </div>

      {status && isAdmin(user) && (
        <div className={`card p-4 space-y-2 ${status.delete_allowed ? "border-rose-200" : ""}`}>
          <div className="font-semibold text-rose-700">Danger zone: start a fresh iteration</div>
          {status.delete_allowed ? <>
            <p className="text-sm text-muted">Delete every idea and the import history, then import again. Users, prompts, rubric, AI connections, settings and saved views are kept. A database backup is taken first.</p>
            <button className="btn-danger" disabled={!status.ideas} onClick={() => setDel({ kind: "all" })}>Delete all {status.ideas} ideas…</button>
          </> : <p className="text-sm text-muted">Removing imported ideas is turned off on this server. For development, add <code>HRS_ALLOW_IDEA_DELETE=true</code> to <code>.env</code> and restart. Keep it off where real submissions live.</p>}
        </div>
      )}

      <DeleteConfirm open={!!del} onClose={() => setDel(null)}
        title={del?.kind === "all" ? "Delete ALL ideas" : `Delete ideas from ${del?.kind === "batch" ? del.b.filename : ""}`}
        count={del?.kind === "all" ? status?.ideas ?? 0 : del?.kind === "batch" ? del.b.ideas_now : 0}
        phrase={del?.kind === "all" ? "DELETE ALL IDEAS" : `DELETE ${del?.kind === "batch" ? del.b.ideas_now : 0}`}
        onConfirm={async () => {
          const r = del?.kind === "all"
            ? await api.post<DeleteResult>("/api/ideas/delete-all", { confirm: "DELETE ALL IDEAS" })
            : await api.post<DeleteResult>(`/api/imports/${del?.kind === "batch" ? del.b.id : 0}/delete`, { confirm: `DELETE ${del?.kind === "batch" ? del.b.ideas_now : 0}` });
          setInfo(deletedMessage(r)); setResult(null); setP(null); loadHistory();
          return r;
        }} />
    </div>
  );
}
