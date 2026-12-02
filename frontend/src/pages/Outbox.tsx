import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { ErrorNote, JobProgress, Modal, fmtDate, useJob } from "../components/ui";
import { EmailFrame } from "../components/EmailTemplateEditor";
import { MarkdownToolbar } from "../components/MarkdownToolbar";
import type { Notification } from "../types";

const FILTERS = [
  { key: "pending,needs_address,failed", label: "To send" },
  { key: "pending", label: "Pending" },
  { key: "needs_address", label: "Needs address" },
  { key: "failed", label: "Failed" },
  { key: "sent", label: "Sent" },
  { key: "cancelled", label: "Cancelled" },
  { key: "", label: "All" },
];
const STATUS_STYLE: Record<string, string> = {
  pending: "bg-sky-100 text-sky-800", needs_address: "bg-amber-100 text-amber-800", failed: "bg-rose-100 text-rose-800",
  sent: "bg-emerald-100 text-emerald-800", cancelled: "bg-slate-100 text-slate-500", sending: "bg-indigo-100 text-indigo-800",
};
const EVENT_STYLE: Record<string, string> = {
  SHORTLISTED: "text-emerald-700", WINNER: "text-amber-700", FINALIST: "text-emerald-700",
  REJECTED: "text-rose-700", NOT_SELECTED: "text-rose-700", ON_HOLD: "text-yellow-700",
};

export default function Outbox() {
  const [filter, setFilter] = useState(FILTERS[0].key);
  const [rows, setRows] = useState<Notification[]>([]);
  const [all, setAll] = useState<Notification[]>([]);
  const [sel, setSel] = useState<Set<number>>(new Set());
  const [edit, setEdit] = useState<(Notification & { save_address_to_idea?: boolean }) | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [cfg, setCfg] = useState<{ enabled: boolean; auto_send: boolean; host: string; from_email: string } | null>(null);

  const load = useCallback(async () => {
    const [r, a] = await Promise.all([
      api.get<Notification[]>(`/api/notifications${filter ? `?status=${filter}` : ""}`),
      api.get<Notification[]>("/api/notifications"),
    ]);
    setRows(r); setAll(a);
    setSel((s) => new Set([...s].filter((id) => r.some((x) => x.id === id))));
  }, [filter]);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);
  useEffect(() => { api.get<{ config: typeof cfg }>("/api/email/config").then((r) => setCfg(r.config)).catch(() => {}); }, []);
  const job = useJob(jobId, (j) => { load(); setMsg(`Sent ${j.result?.sent ?? 0}, failed ${j.result?.failed ?? 0}${j.result?.error ? ` (${j.result.error})` : ""}.`); });

  const counts = useMemo(() => Object.fromEntries(FILTERS.map((f) => [f.key, f.key ? all.filter((n) => f.key.split(",").includes(n.status)).length : all.length])), [all]);
  const sendable = rows.filter((r) => sel.has(r.id) && (r.status === "pending" || r.status === "failed"));
  const toggle = (id: number) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  async function send(ids: number[]) {
    setErr(null); setMsg("");
    try { const r = await api.post<{ job_id: number }>("/api/notifications/send", { ids }); setJobId(r.job_id); } catch (e) { setErr((e as Error).message); }
  }
  async function cancel() {
    const r = await api.post<{ cancelled: number }>("/api/notifications/cancel", { ids: [...sel] });
    setMsg(`Cancelled ${r.cancelled}.`); load();
  }
  async function generate() {
    setErr(null);
    try { const r = await api.post<{ created: number; skipped: number }>("/api/notifications/generate", {}); setMsg(`Queued ${r.created} email(s) for ideas that already have a decision (${r.skipped} already had one).`); load(); }
    catch (e) { setErr((e as Error).message); }
  }
  async function saveEdit() {
    if (!edit) return;
    setErr(null);
    try {
      await api.patch(`/api/notifications/${edit.id}`, { to_email: edit.to_email, cc: edit.cc, subject: edit.subject, body: edit.body, save_address_to_idea: !!edit.save_address_to_idea });
      setEdit(null); load();
    } catch (e) { setErr((e as Error).message); }
  }

  const notReady = cfg && (!cfg.host || !cfg.from_email);
  return (
    <div className="p-5 space-y-4 max-w-[1400px]">
      <div className="flex items-end justify-between flex-wrap gap-2">
        <div>
          <h1 className="text-xl font-semibold">Email Outbox</h1>
          <p className="text-sm text-muted">Shortlisted, rejected and final-verdict decisions queue an email to the submitter here. Review, edit if needed, then send. Changing a decision automatically cancels the unsent email for the old one.</p>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost" onClick={generate} title="Create emails for ideas decided before email was configured">Queue for existing decisions</button>
          <Link className="btn-ghost" to="/admin?tab=email">Email settings</Link>
        </div>
      </div>
      {cfg && !cfg.enabled && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">Email notifications are switched off, so new decisions won't queue emails. Turn them on in <Link className="underline" to="/admin?tab=email">Admin → Email</Link>.</div>}
      {notReady && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-800">SMTP is not configured yet. Emails can be queued and edited, but not sent.</div>}
      {cfg?.auto_send && <div className="text-xs text-muted">Auto-send is on: new decisions are emailed immediately.</div>}

      <div className="flex gap-1.5 flex-wrap">
        {FILTERS.map((f) => (
          <button key={f.label} onClick={() => setFilter(f.key)} className={`chip border px-2.5 py-1 ${filter === f.key ? "bg-brand-600 text-white border-brand-600" : "bg-white border-line text-slate-700 hover:bg-slate-50"}`}>
            {f.label} <span className="ml-1 opacity-70">{counts[f.key]}</span>
          </button>
        ))}
      </div>

      {sel.size > 0 && (
        <div className="card px-3 py-2 flex items-center gap-2 text-sm">
          <b>{sel.size} selected</b>
          <button className="btn-primary" disabled={!sendable.length || !!notReady} onClick={() => send(sendable.map((r) => r.id))}>Send {sendable.length}</button>
          <button className="btn-ghost" onClick={cancel}>Cancel emails</button>
          <button className="btn-ghost" onClick={() => setSel(new Set())}>Clear</button>
        </div>
      )}
      {job && job.status !== "done" && <JobProgress job={job} />}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}

      <div className="card overflow-x-auto">
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-muted border-b border-line">
            <th className="p-3 w-8"><input type="checkbox" checked={rows.length > 0 && rows.every((r) => sel.has(r.id))} onChange={(e) => setSel(e.target.checked ? new Set(rows.map((r) => r.id)) : new Set())} /></th>
            <th className="py-3">Idea</th><th>Decision</th><th>To</th><th>Subject</th><th>Status</th><th>Created</th><th />
          </tr></thead>
          <tbody>
            {rows.length === 0 && <tr><td colSpan={8} className="p-6 text-center text-muted">Nothing here.</td></tr>}
            {rows.map((n) => (
              <tr key={n.id} className="border-b border-line align-top hover:bg-slate-50">
                <td className="p-3"><input type="checkbox" checked={sel.has(n.id)} onChange={() => toggle(n.id)} /></td>
                <td className="py-3 pr-3"><Link className="text-brand-700 font-medium" to={`/ideas/${n.idea_id}`}>{n.title}</Link><div className="text-xs text-muted">{n.project_id} · {n.submitter}</div></td>
                <td className={`py-3 font-semibold text-xs ${EVENT_STYLE[n.event] || ""}`}>{n.event.startsWith("CUSTOM_") ? <span className="text-indigo-700">{n.label || "Custom"}</span> : n.event.replaceAll("_", " ")}</td>
                <td className="py-3 pr-3">{n.to_email || <span className="text-amber-700">no address</span>}{n.cc && <div className="text-xs text-muted">cc {n.cc}</div>}</td>
                <td className="py-3 pr-3 max-w-xs truncate" title={n.subject}>{n.subject}</td>
                <td className="py-3"><span className={`chip ${STATUS_STYLE[n.status] || ""}`}>{n.status.replace("_", " ")}</span>
                  {n.error && <div className="text-xs text-rose-700 max-w-[220px] mt-1">{n.error}</div>}
                  {n.sent_at && <div className="text-xs text-muted mt-1">{fmtDate(n.sent_at)} by {n.sent_by}</div>}</td>
                <td className="py-3 text-xs text-muted whitespace-nowrap">{fmtDate(n.created_at)}<div>{n.created_by}</div></td>
                <td className="py-3 pr-3 whitespace-nowrap">
                  <button className="btn-ghost" onClick={() => setEdit({ ...n })}>{["pending", "needs_address", "failed"].includes(n.status) ? "Review" : "View"}</button>
                  {(n.status === "pending" || n.status === "failed") && <button className="btn-ghost ml-1" disabled={!!notReady} onClick={() => send([n.id])}>Send</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit ? `${edit.event.startsWith("CUSTOM_") ? (edit.label || "Custom email") : edit.event.replaceAll("_", " ")} · ${edit.project_id}` : ""} wide>
        {edit && (() => {
          const editable = ["pending", "needs_address", "failed"].includes(edit.status);
          return (
            <div className="space-y-3">
              <div className="grid md:grid-cols-2 gap-3">
                <div><label className="label">To</label><input className="input" value={edit.to_email} disabled={!editable} onChange={(e) => setEdit({ ...edit, to_email: e.target.value })} placeholder="submitter@company.com" />
                  {editable && <label className="text-xs flex gap-1.5 mt-1 text-muted"><input type="checkbox" checked={!!edit.save_address_to_idea} onChange={(e) => setEdit({ ...edit, save_address_to_idea: e.target.checked })} /> Also save as this idea's submitter email</label>}</div>
                <div><label className="label">CC</label><input className="input" value={edit.cc} disabled={!editable} onChange={(e) => setEdit({ ...edit, cc: e.target.value })} placeholder="comma separated" /></div>
              </div>
              <div><label className="label">Subject</label><input className="input" value={edit.subject} disabled={!editable} onChange={(e) => setEdit({ ...edit, subject: e.target.value })} /></div>
              <MessageEditor value={edit.body} editable={editable} onChange={(body) => setEdit({ ...edit, body })} />
              {edit.error && <ErrorNote error={edit.error} />}
              <div className="flex justify-end gap-2">
                <button className="btn-ghost" onClick={() => setEdit(null)}>Close</button>
                {editable && <button className="btn-primary" onClick={saveEdit}>Save changes</button>}
              </div>
            </div>
          );
        })()}
      </Modal>
    </div>
  );
}

/** An outbox message is Markdown: edit it, or see it as it will be sent. */
function MessageEditor({ value, editable, onChange }: { value: string; editable: boolean; onChange: (v: string) => void }) {
  const ref = useRef<HTMLTextAreaElement>(null);
  const [view, setView] = useState<"edit" | "html" | "text">(editable ? "edit" : "html");
  const [out, setOut] = useState<{ html: string; text: string } | null>(null);
  useEffect(() => {
    if (view === "edit") return;
    const t = setTimeout(() => { api.post<{ html: string; text: string }>("/api/email/render", { body: value }).then(setOut).catch(() => setOut(null)); }, 150);
    return () => clearTimeout(t);
  }, [view, value]);
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-end gap-2">
        <label className="label !mb-0 mr-auto">Message (Markdown)</label>
        {(["edit", "html", "text"] as const).map((v) => (
          <button key={v} className={`tab ${view === v ? "tab-active" : ""}`} onClick={() => setView(v)}>
            {v === "edit" ? (editable ? "Edit" : "Markdown") : v === "html" ? "Formatted" : "Plain text"}</button>))}
      </div>
      {view === "edit" && <>
        {editable && <MarkdownToolbar target={ref} value={value} onChange={onChange} />}
        <textarea ref={ref} className="input font-mono !text-xs" rows={16} value={value} disabled={!editable} onChange={(e) => onChange(e.target.value)} />
      </>}
      {view === "html" && <div className="border border-slate-200 rounded-lg overflow-hidden">{out ? <EmailFrame html={out.html} className="h-[26rem]" /> : <div className="h-[26rem]" />}</div>}
      {view === "text" && <pre className="border border-slate-200 rounded-lg px-3 py-3 text-[13px] leading-relaxed whitespace-pre-wrap break-words font-sans h-[26rem] overflow-auto">{out?.text}</pre>}
    </div>
  );
}
