import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { ErrorNote, JobProgress, Modal, fmtDate, useJob } from "../components/ui";

interface Backup {
  name: string; size: number; created_at: string; kind: string; label: string; note?: string; created_by: string; include_files: boolean;
  counts: Record<string, number>; same_key: boolean | null; valid: boolean; error: string;
}
interface Listing {
  supported: boolean; reason: string; backups: Backup[]; schedule: { hours: number; keep: number; include_files: boolean };
  scheduler_enabled: boolean; free_bytes: number; folder: string; data_bytes: number;
}
interface RestoreResult { restored: string; counts: Record<string, number>; files: boolean; safety_backup: string; same_key: boolean; paths_rewritten: number; backup_created_at: string }

const mb = (b: number) => (b >= 1e9 ? `${(b / 1e9).toFixed(2)} GB` : `${(b / 1e6).toFixed(1)} MB`);
const KIND: Record<string, { label: string; tone: string }> = {
  manual: { label: "manual", tone: "bg-brand-50 text-brand-700" },
  auto: { label: "automatic", tone: "bg-slate-100 text-slate-700" },
  "before-restore": { label: "safety: before restore", tone: "bg-amber-50 text-amber-800" },
};
const kindOf = (k: string) => KIND[k] ?? { label: k.startsWith("before-") ? `safety: ${k.replace("-", " ")}` : k, tone: "bg-amber-50 text-amber-800" };

export default function Backups() {
  const [d, setD] = useState<Listing | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [files, setFiles] = useState(true);
  const [label, setLabel] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [sched, setSched] = useState<Listing["schedule"] | null>(null);
  const [restore, setRestore] = useState<Backup | null>(null);
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const load = useCallback(() => api.get<Listing>("/api/backups").then((r) => { setD(r); setSched((s) => s ?? r.schedule); }).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  const job = useJob(jobId, (j) => { load(); if (j.status === "done") setMsg(`Backup ${String(j.result?.backup ?? "")} created.`); });

  async function create() {
    setErr(null); setMsg("");
    try { setJobId((await api.post<{ job_id: number }>("/api/backups", { include_files: files, label })).job_id); setLabel(""); } catch (e) { setErr((e as Error).message); }
  }
  async function saveSchedule() {
    if (!sched) return;
    setErr(null); setMsg("");
    try { setSched(await api.put<Listing["schedule"]>("/api/backups/schedule", sched)); setMsg("Automatic backup schedule saved."); } catch (e) { setErr((e as Error).message); }
  }
  async function download(b: Backup) {
    setErr(null);
    try {
      const { url } = await api.post<{ url: string }>(`/api/backups/${encodeURIComponent(b.name)}/ticket`);
      const a = document.createElement("a");
      a.href = import.meta.env.BASE_URL.replace(/\/$/, "") + url; a.download = b.name; a.click();
    } catch (e) { setErr((e as Error).message); }
  }
  async function remove(b: Backup) {
    setErr(null);
    try { await api.del(`/api/backups/${encodeURIComponent(b.name)}`); load(); } catch (e) { setErr((e as Error).message); }
  }
  async function upload(f: File) {
    setErr(null); setMsg(""); setUploading(true);
    try { const fd = new FormData(); fd.append("file", f); const r = await api.post<Backup>("/api/backups/upload", fd); setMsg(`Uploaded ${r.name}. Restore it from the list below.`); load(); }
    catch (e) { setErr((e as Error).message); } finally { setUploading(false); if (fileRef.current) fileRef.current.value = ""; }
  }

  if (!d) return <ErrorNote error={err} />;
  if (!d.supported) return <div className="card p-4 text-sm">{d.reason}</div>;
  const running = job && !["done", "failed", "cancelled"].includes(job.status);
  return (
    <div className="space-y-4">
      <div className="grid lg:grid-cols-2 gap-4">
        <div className="card p-4 space-y-3">
          <div className="font-semibold">Create a backup now</div>
          <label className="flex items-start gap-2 text-sm"><input type="radio" className="mt-1" checked={files} onChange={() => setFiles(true)} />
            <span>Database and files<span className="block text-xs text-muted">Ideas, reviews, decisions, settings, plus attachments, images and final-round uploads ({mb(d.data_bytes)} of files).</span></span></label>
          <label className="flex items-start gap-2 text-sm"><input type="radio" className="mt-1" checked={!files} onChange={() => setFiles(false)} />
            <span>Database only<span className="block text-xs text-muted">Small and quick. Attachments can be fetched again from their sources; uploads cannot.</span></span></label>
          <div className="flex gap-2"><input className="input" placeholder="Label (optional), e.g. before final round" value={label} maxLength={60} onChange={(e) => setLabel(e.target.value)} />
            <button className="btn-primary whitespace-nowrap" disabled={!!running} onClick={create}>Back up now</button></div>
          {job && job.status !== "done" && <JobProgress job={job} />}
        </div>
        <div className="card p-4 space-y-3">
          <div className="font-semibold">Automatic backups</div>
          {sched && <>
            <div className="grid grid-cols-2 gap-3">
              <div><label className="label">Every (hours, 0 = off)</label><input className="input" type="number" min={0} step={1} value={sched.hours} onChange={(e) => setSched({ ...sched, hours: Number(e.target.value) })} /></div>
              <div><label className="label">Keep the last</label><input className="input" type="number" min={1} value={sched.keep} onChange={(e) => setSched({ ...sched, keep: Math.max(1, Number(e.target.value)) })} /></div>
            </div>
            <label className="flex gap-2 text-sm"><input type="checkbox" checked={sched.include_files} onChange={(e) => setSched({ ...sched, include_files: e.target.checked })} /> Include files (not just the database)</label>
            <div className="flex justify-between items-center gap-2">
              <span className="text-xs text-muted">{d.scheduler_enabled ? "Checked every few minutes; older automatic backups are removed." : "The scheduler is switched off on this server (HRS_BACKUP_SCHEDULER=false)."}</span>
              <button className="btn-ghost" onClick={saveSchedule}>Save schedule</button></div>
          </>}
          <p className="text-xs text-muted border-t border-line pt-2">Stored in <code>{d.folder}</code> · {mb(d.free_bytes)} free. Keep copies somewhere else too: download them, or back up this folder with your server backups.</p>
        </div>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}

      <div className="card overflow-x-auto">
        <div className="flex justify-between items-center px-4 py-3 border-b border-line">
          <div className="font-semibold">Backups</div>
          <div className="flex items-center gap-2">
            <input ref={fileRef} type="file" accept=".gz,.tar.gz,.db" className="hidden" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
            <button className="btn-ghost" disabled={uploading} onClick={() => fileRef.current?.click()} title="Add a backup downloaded from this or another server">{uploading ? "Uploading…" : "Upload a backup…"}</button>
          </div>
        </div>
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 pl-4">Created</th><th>Type</th><th>Contains</th><th>Ideas · reviews · users</th><th>Size</th><th /></tr></thead>
          <tbody>
            {d.backups.map((b) => (
              <tr key={b.name} className="border-b border-line align-top">
                <td className="py-2 pl-4">{fmtDate(b.created_at)}<div className="text-[11px] text-muted font-mono break-all">{b.name}</div>
                  {b.label && <div className="text-xs">“{b.label}”</div>}{b.note && <div className="text-xs text-muted">{b.note}</div>}</td>
                <td className="pt-2"><span className={`chip ${kindOf(b.kind).tone}`}>{kindOf(b.kind).label}</span>{b.created_by && b.created_by !== "system" && <div className="text-[11px] text-muted mt-0.5">{b.created_by}</div>}</td>
                <td className="pt-2 pr-3 text-xs">{b.valid ? (b.include_files ? "database + files" : "database") : <span className="text-rose-700">unreadable: {b.error}</span>}
                  {b.same_key === false && <div className="text-amber-700" title="Saved SMTP passwords, API keys and team link tokens are encrypted with HRS_SECRET_KEY">made with a different secret key</div>}</td>
                <td className="pt-2 pr-3 tabular-nums text-xs">{b.counts.ideas ?? "–"} · {b.counts.reviews ?? "–"} · {b.counts.users ?? "–"}</td>
                <td className="pt-2 tabular-nums text-xs">{mb(b.size)}</td>
                <td className="text-right whitespace-nowrap pr-3 pt-1">
                  <button className="btn-ghost !text-xs" onClick={() => download(b)}>Download</button>
                  {b.valid && <button className="btn-ghost !text-xs !text-amber-800" onClick={() => setRestore(b)}>Restore…</button>}
                  <button className="btn-ghost !text-xs !text-rose-700" onClick={() => remove(b)}>Delete</button>
                </td>
              </tr>))}
            {d.backups.length === 0 && <tr><td colSpan={6} className="p-4 text-sm text-muted">No backups yet.</td></tr>}
          </tbody>
        </table>
      </div>
      <RestoreModal b={restore} onClose={() => setRestore(null)} onDone={(r) => {
        setRestore(null);
        setMsg(`Restored ${r.restored} (${r.counts.ideas ?? 0} ideas${r.files ? ", with files" : ""}). The state just before restoring was saved as ${r.safety_backup}.`
          + (r.paths_rewritten ? ` ${r.paths_rewritten} file paths were re-pointed to this server's data folder.` : "")
          + (r.same_key ? "" : " This backup was made with a different HRS_SECRET_KEY: re-enter the SMTP password and AI API keys, and regenerate team submission links."));
        load();
      }} />
    </div>
  );
}

function RestoreModal({ b, onClose, onDone }: { b: Backup | null; onClose: () => void; onDone: (r: RestoreResult) => void }) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setTyped(""); setErr(null); }, [b]);
  if (!b) return null;
  async function go() {
    setBusy(true); setErr(null);
    try { onDone(await api.post<RestoreResult>(`/api/backups/${encodeURIComponent(b!.name)}/restore`, { confirm: typed })); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <Modal open onClose={onClose} title="Restore this backup?">
      <div className="space-y-3 text-sm">
        <div className="rounded-lg border border-line p-3 bg-slate-50">
          <div className="font-medium">{fmtDate(b.created_at)} · {b.include_files ? "database + files" : "database only"}</div>
          <div className="text-xs text-muted font-mono break-all">{b.name}</div>
          <div className="text-xs mt-1">{b.counts.ideas ?? 0} ideas, {b.counts.reviews ?? 0} reviews, {b.counts.users ?? 0} users</div>
        </div>
        <ul className="list-disc pl-5 space-y-1 text-slate-700">
          <li><b>Everything changes back</b> to how it was then: ideas, AI results, reviews, decisions, emails, users and passwords, settings{b.include_files ? ", and all attachments and uploads" : ""}. Work done since is replaced.</li>
          <li>The current state is <b>saved first</b> as a safety backup, so you can undo this by restoring that one.</li>
          {!b.include_files && <li>Files are left as they are (this backup has the database only).</li>}
          {b.same_key === false && <li className="text-amber-800">Made with a different secret key: you will need to re-enter the SMTP password and AI API keys afterwards.</li>}
          <li>Everyone may need to sign in again. Running AI jobs block a restore (see <Link className="underline" to="/jobs" onClick={onClose}>Jobs</Link>).</li>
        </ul>
        <div><label className="label">Type RESTORE to confirm</label><input className="input font-mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus /></div>
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button>
          <button className="btn-danger" disabled={typed !== "RESTORE" || busy} onClick={go}>{busy ? "Restoring…" : "Restore"}</button></div>
      </div>
    </Modal>
  );
}
