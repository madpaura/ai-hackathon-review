import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { isAdmin, useAuth } from "../auth";
import { DeleteConfirm, deletedMessage, type DeleteResult } from "../components/DeleteConfirm";
import { KIND_LABELS, ReferenceFieldsCard } from "../components/Reference";
import { ErrorNote, JobProgress, fmtDate, useJob } from "../components/ui";

interface Batch { id: number; filename: string; rows: number; created: number; updated: number; issues: number; by: string; at: string; ideas_now: number }

interface RefCol { header: string; filled: number; sample: string[]; keep: boolean; field_key: string | null; label: string; kind: string; hide_blind: boolean; admin_only: boolean; show_ai: boolean }
interface RefResult { filled: number; unchanged: number; kept: number; replaced: number; conflicts: { project_id: string; field: string; kept: string; in_file: string }[] }
interface Preview { token: string; filename: string; rows: number; existing_rows: number; headers: string[]; mapping: Record<string, string | null>; fields: Record<string, string>; unmapped_headers: string[]; reference: RefCol[]; sample: Record<string, string>[]; issues: { level: string; row: number | null; message: string }[]; required: string[] }

export default function ImportPage() {
  const { user } = useAuth();
  const [p, setP] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string | null>>({});
  const [refCols, setRefCols] = useState<RefCol[]>([]);
  const [replaceRefs, setReplaceRefs] = useState(false);
  const [after, setAfter] = useState<"full" | "fields" | "none">("full");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<{ rows: number; created: number; updated: number; job_id: number | null; reference?: RefResult } | null>(null);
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
    try { const r = await api.post<Preview>("/api/imports/preview", fd); setP(r); setMapping(r.mapping); setRefCols(r.reference || []); setReplaceRefs(false); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function commit() {
    if (!p) return;
    setBusy(true); setErr(null);
    try { setResult(await api.post("/api/imports/commit", { token: p.token, filename: p.filename, mapping, auto_process: after !== "none", pipeline_steps: after === "fields" ? ["score", "themes", "similarity"] : null,
      reference_columns: refCols.filter((c) => !Object.values(mapping).includes(c.header)), replace_reference: replaceRefs })); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const errors = p?.issues.filter((i) => i.level === "error") ?? [];
  const hasSubmission = !!p && p.required.some((k) => mapping[k]);
  const updatesOnly = !!p && p.existing_rows === p.rows && !hasSubmission;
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
            <div className="text-sm">{errors.length ? <span className="text-rose-700">{errors.length} errors</span> : <span className="text-emerald-700">Ready</span>} · {p.issues.filter((i) => i.level === "warning").length} warnings</div></div>
          <div className="grid md:grid-cols-2 gap-x-6 gap-y-2">
            {Object.entries(p.fields).map(([f, label]) => (
              <div key={f} className="flex items-center gap-2 text-sm"><span className="w-56 shrink-0">{label}{p.required.includes(f) && <span className="text-rose-600" title="Required for new ideas"> *</span>}</span>
                <select className={`input ${mapping[f] ? "" : "border-amber-300 bg-amber-50"}`} value={mapping[f] ?? ""} onChange={(e) => setMapping({ ...mapping, [f]: e.target.value || null })}>
                  <option value="">(not mapped)</option>{p.headers.map((h) => <option key={h} value={h}>{h}</option>)}</select></div>
            ))}
          </div>
          {p.existing_rows === p.rows && !hasSubmission && (() => {
            const over = Object.entries(mapping).filter(([f, h]) => h && f !== "project_id");
            return over.length > 0 && <div className="text-sm border border-amber-300 bg-amber-50 rounded-lg p-2 flex flex-wrap items-center gap-2">
              <span>This file updates existing ideas. These columns would <b>overwrite the teams' submitted fields</b>: {over.map(([f, h]) => `${h} → ${p.fields[f]}`).join(", ")}.</span>
              <button className="btn-ghost !py-1" onClick={() => setMapping(Object.fromEntries(Object.entries(mapping).map(([f, h]) => [f, f === "project_id" ? h : null])))}>Keep them as reference columns instead</button></div>;
          })()}
          {p.existing_rows > 0 && <p className="text-xs text-muted">{p.existing_rows} of {p.rows} rows update ideas already in the system{p.existing_rows === p.rows && !hasSubmission ? "; their submissions stay unchanged and only the extra columns below are added" : ""}.</p>}
          <RefColumns cols={refCols.filter((c) => !Object.values(mapping).includes(c.header))} onChange={(c) => setRefCols(refCols.map((x) => (x.header === c.header ? c : x)))}
            replace={replaceRefs} setReplace={isAdmin(user) ? setReplaceRefs : null} />
          {p.issues.length > 0 && <div className="max-h-40 overflow-auto text-sm border border-line rounded-lg p-2">{p.issues.map((i, k) => <div key={k} className={i.level === "error" ? "text-rose-700" : i.level === "info" ? "text-slate-600" : "text-amber-700"}>{i.row ? `Row ${i.row}: ` : ""}{i.message}</div>)}</div>}
          <div className="overflow-x-auto"><table className="text-xs"><thead><tr>{p.headers.map((h) => <th key={h} className="text-left px-2 py-1 border-b border-line whitespace-nowrap">{h}</th>)}</tr></thead>
            <tbody>{p.sample.map((r, i) => <tr key={i}>{p.headers.map((h) => <td key={h} className="px-2 py-1 border-b border-line max-w-[220px] truncate">{r[h]}</td>)}</tr>)}</tbody></table></div>
          <div className="flex justify-between items-center">
            <label className="text-sm flex items-center gap-2">After import:
              {updatesOnly ? <span className="text-muted">nothing to re-run (if you tick Show to AI, re-score from Shortlisting)</span> : <select className="input !w-auto" value={after} onChange={(e) => setAfter(e.target.value as typeof after)}>
                <option value="full">Run the full AI pipeline (documents, wikis, scores, themes)</option>
                <option value="fields">Score from the form fields only (skip documents and wikis)</option>
                <option value="none">Don't run AI now (run it later from Shortlisting → Run AI pipeline…)</option>
              </select>}</label>
            <button className="btn-primary" disabled={busy || errors.length > 0} onClick={commit}>{updatesOnly ? `Add columns to ${p.rows} ideas` : `Import ${p.rows} ideas`}</button>
          </div>
        </div>
      )}
      {result && (
        <div className="space-y-3">
          <div className="card p-4 text-sm space-y-2"><div>Imported <b>{result.rows}</b> rows: <b>{result.created}</b> new, <b>{result.updated}</b> updated. <Link className="text-brand-700 underline ml-2" to="/ideas">Open shortlisting →</Link></div>
            {result.reference && (result.reference.filled + result.reference.kept + result.reference.replaced + result.reference.unchanged > 0) && <div>
              Reference data: <b>{result.reference.filled}</b> values added{result.reference.replaced > 0 && <>, <b>{result.reference.replaced}</b> replaced (logged in Audit)</>}, {result.reference.unchanged} already the same
              {result.reference.kept > 0 && <>, <b className="text-amber-700">{result.reference.kept}</b> kept because the file had a different value</>}.
              {result.reference.conflicts.length > 0 && <details className="mt-1"><summary className="cursor-pointer text-xs text-muted">Show the values that were kept</summary>
                <table className="text-xs mt-1"><thead><tr className="text-left text-muted"><th className="pr-3">Idea</th><th className="pr-3">Field</th><th className="pr-3">Kept</th><th>In this file</th></tr></thead>
                  <tbody>{result.reference.conflicts.map((c, k) => <tr key={k}><td className="pr-3 font-mono">{c.project_id}</td><td className="pr-3">{c.field}</td><td className="pr-3">{c.kept}</td><td className="text-muted">{c.in_file}</td></tr>)}</tbody></table>
                <p className="text-xs text-muted mt-1">An admin can import the file again with “Replace existing reference values” to take the file's values.</p></details>}
            </div>}</div>
          {job && <JobProgress job={job} />}
        </div>
      )}

      <ReferenceFieldsCard refreshKey={result} />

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

function RefColumns({ cols, onChange, replace, setReplace }: { cols: RefCol[]; onChange: (c: RefCol) => void; replace: boolean; setReplace: ((v: boolean) => void) | null }) {
  if (!cols.length) return null;
  return (
    <div className="border border-line rounded-lg p-3 space-y-2">
      <div><div className="font-medium text-sm">Additional columns</div>
        <p className="text-xs text-muted">Columns not mapped above. Kept columns become <b>reference fields</b>: stored exactly as in the file, shown in Shortlisting, the idea page, Final round and exports, and never changed by reviews or AI steps. A later import only fills empty values.</p></div>
      <div className="overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-1.5">Keep</th><th>Column in file</th><th>Example</th><th>Name in portal</th><th>Type</th>
          <th title="Shown as ••• to non-admins when blind review is on">Hide in blind</th><th title="Added to the AI's shortlist scoring input. Off by default so another evaluation does not sway the AI.">Show to AI</th></tr></thead>
        <tbody>{cols.map((c) => (
          <tr key={c.header} className={`border-b border-line ${c.keep ? "" : "opacity-50"}`}>
            <td className="py-1.5"><input type="checkbox" checked={c.keep} onChange={(e) => onChange({ ...c, keep: e.target.checked })} /></td>
            <td className="pr-2 font-medium">{c.header}<div className="text-[11px] text-muted font-normal">{c.filled} filled</div></td>
            <td className="pr-2 text-xs text-muted max-w-[220px] truncate" title={c.sample.join(" | ")}>{c.sample[0] || "–"}</td>
            {c.field_key ? <td colSpan={4} className="text-xs text-muted">Adds to the existing field <b className="text-slate-700">{c.label}</b> ({KIND_LABELS[c.kind] || c.kind}). Change its settings under Reference fields below.</td> : <>
              <td className="pr-2"><input className="input !py-1" value={c.label} onChange={(e) => onChange({ ...c, label: e.target.value })} /></td>
              <td className="pr-2"><select className="input !w-auto !py-1" value={c.kind} onChange={(e) => onChange({ ...c, kind: e.target.value })}>{Object.entries(KIND_LABELS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></td>
              <td className="text-center"><input type="checkbox" checked={c.hide_blind} onChange={(e) => onChange({ ...c, hide_blind: e.target.checked })} /></td>
              <td className="text-center"><input type="checkbox" checked={c.show_ai} onChange={(e) => onChange({ ...c, show_ai: e.target.checked })} /></td></>}
          </tr>))}</tbody></table></div>
      <p className="text-xs text-muted">Columns not kept are still saved with each idea's import record.</p>
      {setReplace && cols.some((c) => c.keep && c.field_key) && <label className="text-sm flex items-start gap-2 text-amber-800">
        <input type="checkbox" className="mt-1" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
        <span>Replace existing reference values where this file has a different value (admins only). Every replaced value is recorded in Audit. Empty cells never clear a value.</span></label>}
    </div>
  );
}
