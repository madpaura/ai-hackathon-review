import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";

export interface LogLine { id: number; ts: string; level: "info" | "warning" | "error"; message: string }

const TONE: Record<string, string> = { info: "text-slate-700", warning: "text-amber-700", error: "text-rose-700" };
const MARK: Record<string, string> = { info: " ", warning: "!", error: "✕" };

/** Tails a job's log while it runs (incremental, every ~1.5s) and keeps the full log once it finishes. */
export function JobLog({ jobId, active }: { jobId: number; active: boolean }) {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [level, setLevel] = useState<"all" | "warning" | "error">("all");
  const [q, setQ] = useState("");
  const [follow, setFollow] = useState(true);
  const [copied, setCopied] = useState(false);
  const last = useRef(0);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stop = false;
    last.current = 0;
    setLines([]);
    const pull = async () => {
      try {
        const more = await api.get<LogLine[]>(`/api/jobs/${jobId}/logs?after=${last.current}&limit=2000`);
        if (stop || !more.length) return;
        last.current = more[more.length - 1].id;
        setLines((prev) => [...prev, ...more]);
      } catch { /* keep what we have */ }
    };
    pull();
    const t = active ? setInterval(pull, 1500) : undefined;
    // one last pull shortly after the job finishes, so the closing lines appear
    const tail = !active ? setTimeout(pull, 800) : undefined;
    return () => { stop = true; if (t) clearInterval(t); if (tail) clearTimeout(tail); };
  }, [jobId, active]);

  const shown = useMemo(() => lines.filter((l) =>
    (level === "all" || (level === "warning" ? l.level !== "info" : l.level === "error")) &&
    (!q || l.message.toLowerCase().includes(q.toLowerCase()))), [lines, level, q]);
  useEffect(() => { if (follow && box.current) box.current.scrollTop = box.current.scrollHeight; }, [shown, follow]);
  const counts = useMemo(() => ({ warning: lines.filter((l) => l.level === "warning").length, error: lines.filter((l) => l.level === "error").length }), [lines]);
  const t0 = lines.length ? new Date(lines[0].ts).getTime() : 0;
  const stamp = (ts: string) => { const s = (new Date(ts).getTime() - t0) / 1000; return s < 60 ? `+${s.toFixed(1)}s` : `+${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, "0")}s`; };

  async function copy() {
    const text = shown.map((l) => `${l.ts}  ${l.level.toUpperCase().padEnd(7)} ${l.message}`).join("\n");
    try { await navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
  }

  return (
    <div className="border border-line rounded-lg overflow-hidden">
      <div className="flex flex-wrap items-center gap-2 px-2 py-1.5 bg-slate-50 border-b border-line text-xs">
        <select className="input !w-auto !py-0.5 !text-xs" value={level} onChange={(e) => setLevel(e.target.value as typeof level)}>
          <option value="all">All lines ({lines.length})</option>
          <option value="warning">Warnings & errors ({counts.warning + counts.error})</option>
          <option value="error">Errors only ({counts.error})</option>
        </select>
        <input className="input !w-48 !py-0.5 !text-xs" placeholder="Filter text, e.g. HACK-1004" value={q} onChange={(e) => setQ(e.target.value)} />
        <label className="flex items-center gap-1"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> follow</label>
        {active && <span className="text-brand-700 flex items-center gap-1"><span className="inline-block w-1.5 h-1.5 rounded-full bg-brand-500 animate-pulse" /> live</span>}
        <button className="ml-auto underline text-muted" onClick={copy}>{copied ? "copied" : "copy"}</button>
      </div>
      <div ref={box} className="max-h-80 overflow-auto font-mono text-[11.5px] leading-5 bg-white px-2 py-1"
        onScroll={(e) => { const el = e.currentTarget; if (el.scrollHeight - el.scrollTop - el.clientHeight > 30 && follow) setFollow(false); }}>
        {shown.length === 0 && <div className="text-muted py-2">{lines.length ? "No lines match." : active ? "Waiting for output…" : "No log lines for this job (jobs before this version have none)."}</div>}
        {shown.map((l) => (
          <div key={l.id} className={`flex gap-2 ${TONE[l.level]} ${l.level !== "info" ? "bg-amber-50/40" : ""}`} title={new Date(l.ts).toLocaleString()}>
            <span className="text-slate-400 shrink-0 w-14 text-right tabular-nums">{stamp(l.ts)}</span>
            <span className="shrink-0 w-3 text-center">{MARK[l.level]}</span>
            <span className="whitespace-pre-wrap break-words min-w-0">{l.message}</span>
          </div>))}
      </div>
    </div>
  );
}
