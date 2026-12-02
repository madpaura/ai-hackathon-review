import { Link } from "react-router-dom";
import { useEffect, useRef, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api } from "../api";
import { useAuth } from "../auth";
import type { Job } from "../types";

export const STATUS_STYLE: Record<string, string> = {
  SUBMITTED: "bg-slate-100 text-slate-700", INGESTED: "bg-slate-100 text-slate-700",
  PROCESSING: "bg-amber-100 text-amber-800", AI_SCREENED: "bg-sky-100 text-sky-800",
  IN_REVIEW: "bg-indigo-100 text-indigo-800", SHORTLISTED: "bg-emerald-100 text-emerald-800",
  ON_HOLD: "bg-yellow-100 text-yellow-800", REJECTED: "bg-rose-100 text-rose-800",
  AWAITING_FINAL: "bg-teal-100 text-teal-800", FINAL_SUBMITTED: "bg-cyan-100 text-cyan-800",
  AI_EVALUATED: "bg-sky-100 text-sky-800", IN_FINAL_REVIEW: "bg-violet-100 text-violet-800",
  WINNER: "bg-amber-200 text-amber-900", FINALIST: "bg-emerald-200 text-emerald-900",
  NOT_SELECTED: "bg-slate-200 text-slate-700", WITHDRAWN: "bg-slate-100 text-slate-400",
};

export function StatusBadge({ status }: { status: string }) {
  return <span className={`chip ${STATUS_STYLE[status] || "bg-slate-100"}`}>{status.replaceAll("_", " ")}</span>;
}

export function RecBadge({ rec }: { rec: string }) {
  if (!rec) return null;
  const s = /SHORTLIST|ACCEPT|WINNER/.test(rec) ? "bg-emerald-100 text-emerald-800"
    : /REJECT|NOT_SELECTED/.test(rec) ? "bg-rose-100 text-rose-800" : "bg-amber-100 text-amber-800";
  return <span className={`chip ${s}`}>{rec.replaceAll("_", " ")}</span>;
}

export function TierBadge({ tier }: { tier: string }) {
  if (!tier) return null;
  const s = tier === "Top" ? "bg-emerald-100 text-emerald-800" : tier === "Bottom" ? "bg-rose-100 text-rose-800" : "bg-slate-100 text-slate-700";
  return <span className={`chip ${s}`}>{tier}</span>;
}

export function scoreColor(v: number | null | undefined, max = 100) {
  if (v == null) return "#cbd5e1";
  const p = v / max;
  return p >= 0.7 ? "#059669" : p >= 0.5 ? "#d97706" : "#e11d48";
}

export function ScoreBar({ value, max = 100, width = 80 }: { value: number | null | undefined; max?: number; width?: number }) {
  return (
    <span className="inline-flex items-center gap-2">
      <span className="h-1.5 rounded-full bg-slate-100 overflow-hidden" style={{ width }}>
        <span className="block h-full rounded-full" style={{ width: `${Math.max(0, Math.min(1, (value ?? 0) / max)) * 100}%`, background: scoreColor(value, max) }} />
      </span>
      <span className="tabular-nums text-xs font-semibold min-w-8">{value ?? "–"}</span>
    </span>
  );
}

export function Markdown({ children }: { children: string }) {
  return <div className="prose-wiki"><ReactMarkdown remarkPlugins={[remarkGfm]}>{children || "_Nothing yet._"}</ReactMarkdown></div>;
}

export function Modal({ open, onClose, title, children, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; wide?: boolean }) {
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-slate-900/40 p-4 overflow-auto" onMouseDown={onClose}>
      <div className={`card mt-10 w-full ${wide ? "max-w-5xl" : "max-w-xl"} p-5`} onMouseDown={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <h3 className="text-base font-semibold">{title}</h3>
          <button className="text-muted hover:text-ink text-xl leading-none" onClick={onClose} aria-label="Close">×</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 text-muted text-sm p-4">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-brand-500 border-t-transparent" />{label || "Loading…"}
    </div>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}</div>;
}

export function Stat({ label, value, hint, tone, onClick }: { label: string; value: ReactNode; hint?: string; tone?: string; onClick?: () => void }) {
  const body = <>
    <div className="text-xs font-medium text-muted">{label}</div>
    <div className={`text-2xl font-semibold tabular-nums ${tone || ""}`}>{value}</div>
    {hint && <div className="text-xs text-muted mt-0.5">{hint}</div>}
  </>;
  if (!onClick) return <div className="card px-4 py-3">{body}</div>;
  return <button className="card px-4 py-3 text-left hover:border-brand-300 hover:shadow-sm transition" onClick={onClick} title={`Show these ideas in Shortlisting`}>{body}</button>;
}

/** Polls a job until it finishes. */
export function useJob(jobId: number | null, onDone?: (j: Job) => void) {
  const [job, setJob] = useState<Job | null>(null);
  const cb = useRef(onDone);
  cb.current = onDone;
  useEffect(() => {
    if (!jobId) return;
    let alive = true;
    const tick = async () => {
      try {
        const j = await api.get<Job>(`/api/jobs/${jobId}`);
        if (!alive) return;
        setJob(j);
        if (["done", "failed", "cancelled"].includes(j.status)) { cb.current?.(j); return; }
      } catch { /* retry */ }
      if (alive) setTimeout(tick, 1200);
    };
    tick();
    return () => { alive = false; };
  }, [jobId]);
  return job;
}

export function JobProgress({ job, onChange }: { job: Job | null; onChange?: () => void }) {
  const { user } = useAuth();
  const [requested, setRequested] = useState("");
  const [err, setErr] = useState("");
  const status = job?.status;
  useEffect(() => { setRequested(""); }, [status]);
  if (!job) return null;
  const pct = job.total ? Math.round((job.progress / job.total) * 100) : 0;
  const tone = job.status === "failed" ? "bg-rose-500" : job.status === "done" ? "bg-emerald-500"
    : job.status === "cancelled" ? "bg-slate-400" : ["cancelling", "pausing", "paused"].includes(job.status) ? "bg-amber-500" : "bg-brand-500";
  const active = job.status === "queued" || job.status === "running";
  const label = job.status === "cancelling" ? "cancelling…" : job.status === "pausing" ? "pausing…" : job.status;
  const staff = user?.role === "admin" || user?.role === "reviewer";
  const act = async (what: "pause" | "resume" | "cancel") => {
    setRequested(what); setErr("");
    try { await api.post(`/api/jobs/${job.id}/${what}`); onChange?.(); } catch (e) { setRequested(""); setErr((e as Error).message); }
  };
  return (
    <div className="card px-4 py-3">
      <div className="flex flex-wrap justify-between items-center gap-x-3 gap-y-1 text-sm mb-1.5">
        <span className="font-medium">{job.kind.replaceAll("_", " ")} · <span className={["paused", "pausing"].includes(job.status) ? "text-amber-700" : ""}>{label}</span></span>
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-muted tabular-nums">{job.progress}/{job.total} {job.message && `· ${job.message}`}</span>
          {staff && <Link className="text-xs text-muted underline" to={`/jobs?job=${job.id}`} title="Open this job's log">log</Link>}
          {staff && active && (
            <button className="btn-ghost !py-0.5 !text-xs" disabled={!!requested} title="Items in progress finish, nothing new starts. Resume later to continue where it stopped, even after a server restart."
              onClick={() => act("pause")}>{requested === "pause" ? "Pausing…" : "Pause"}</button>)}
          {staff && job.status === "paused" && (
            <button className="btn-primary !py-0.5 !text-xs" disabled={!!requested} title="Continue with the items not finished yet"
              onClick={() => act("resume")}>{requested === "resume" ? "Resuming…" : "Resume"}</button>)}
          {staff && (active || job.status === "paused" || job.status === "pausing") && (
            <button className="btn-ghost !py-0.5 !text-xs !text-rose-700" disabled={!!requested} title="Stop this job for good. Items not yet started are skipped; items already in progress finish."
              onClick={() => act("cancel")}>{requested === "cancel" ? "Cancelling…" : "Cancel"}</button>
          )}
        </span>
      </div>
      {err && <div className="text-xs text-rose-700 mb-1">{err}</div>}
      <div className="h-2 rounded-full bg-slate-100 overflow-hidden"><div className={`h-full ${tone} transition-all`} style={{ width: `${job.status === "done" ? 100 : pct}%` }} /></div>
      {job.status === "failed" && <pre className="mt-2 text-xs text-rose-700 whitespace-pre-wrap max-h-40 overflow-auto">{job.error}</pre>}
    </div>
  );
}

export function fmtDate(s: string | null | undefined) {
  if (!s) return "";
  const d = new Date(s.endsWith("Z") || s.includes("+") ? s : s + "Z");
  return d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** <img> for authenticated endpoints: fetches with the bearer token and shows an object URL. */
export function AuthImage({ src, alt, className, onClick }: { src: string; alt: string; className?: string; onClick?: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    let u: string | null = null;
    let alive = true;
    api.get<Blob>(src).then((b) => { if (!alive) return; u = URL.createObjectURL(b); setUrl(u); }).catch(() => setUrl(null));
    return () => { alive = false; if (u) URL.revokeObjectURL(u); };
  }, [src]);
  return url ? <img src={url} alt={alt} className={className} onClick={onClick} /> : <div className={`${className} bg-slate-100 animate-pulse`} />;
}

const RELEVANCE_STYLE: Record<string, string> = { high: "bg-emerald-100 text-emerald-800", medium: "bg-sky-100 text-sky-800", low: "bg-slate-100 text-slate-600", decorative: "bg-slate-100 text-slate-400" };
export function RelevanceBadge({ r }: { r: string }) {
  return r ? <span className={`chip ${RELEVANCE_STYLE[r] || "bg-slate-100"}`}>{r}</span> : null;
}
