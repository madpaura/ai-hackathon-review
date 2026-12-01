import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { AuthImage, ErrorNote, Markdown, Modal, ScoreBar, Spinner } from "./ui";
import type { Criterion } from "../types";

export interface Ev { id: number; kind: string; locator: string; ref: Record<string, unknown>; title: string; attachment_id: number | null; text: string }
interface ClaimRow { id: number; text: string; category: string; source: string; status: string; explanation: string; evidence_ids: number[] }
interface CritOut { score: number; rationale: string; evidence_ids?: number[]; missing_evidence?: string; confidence?: number }
interface Flag { level: string; kind: string; message: string; other_id?: number }
interface Segment { start: number; end: number; type: string; summary: string; features_shown: string[] }
interface DossierData {
  dossier: {
    health?: { level: string; artifact: string; message: string }[];
    video?: { present?: boolean; filename?: string; probe?: { duration: number; width: number; height: number; has_audio: boolean }; transcript_engine?: string; error?: string; note?: string; attachment_id?: number; segments?: number; frames?: { t: number; image_id: number; status: string }[]; timeline?: { segments?: Segment[]; summary?: string; working_system_shown?: string } };
    code?: { error?: string; facts?: Record<string, unknown>; ai_usage?: Record<string, string[]>; dependencies?: Record<string, string[]>; mock_signals?: { file: string; count: number; lines: number[]; words: string[] }[]; git?: Record<string, unknown>; selected?: { path: string; reason: string; chars: number; truncated: boolean }[]; modules?: { module: string; files: string[]; summary: string }[]; wiki?: string };
    claims?: ClaimRow[]; claim_stats?: Record<string, number>; flags?: Flag[];
    scores?: Record<string, CritOut>; ai_score?: number | null; confidence?: number | null; summary?: string;
    strengths?: string[]; weaknesses?: string[]; risks?: string[]; questions?: string[]; built_at?: string;
  };
  evidence: Ev[]; segments: { start: number; end: number; text: string }[];
  final: { final_score?: number | null; final_basis?: string; p2_panel_avg?: number | null; p2_reviews_count?: number; discuss?: string[]; final_rank?: number };
  state: Record<string, { status: string; error: string; at: string }>;
}

const CLAIM: Record<string, [string, string]> = {
  demonstrated_and_implemented: ["Shown and in code", "bg-emerald-100 text-emerald-800"],
  implemented_not_shown: ["In code, not shown", "bg-sky-100 text-sky-800"],
  shown_not_found: ["Shown, not found in code", "bg-amber-100 text-amber-800"],
  claimed_only: ["Only claimed", "bg-slate-200 text-slate-700"],
  contradicted: ["Contradicted", "bg-rose-100 text-rose-800"],
  unchecked: ["Not checked", "bg-slate-100 text-slate-500"],
};
const SEG: Record<string, string> = { live_demo: "bg-emerald-500", recorded_ui: "bg-amber-400", code_walkthrough: "bg-violet-500", slides: "bg-sky-400", talking: "bg-slate-300", other: "bg-slate-200" };
const KIND_ICON: Record<string, string> = { code: "</>", doc: "▤", speech: "🗣", frame: "▣", form: "✎", fact: "∑" };
export const fmtT = (s: number) => { const t = Math.max(0, Math.round(s)); return `${String(Math.floor(t / 60)).padStart(2, "0")}:${String(t % 60).padStart(2, "0")}`; };

export function Dossier({ ideaId, crits }: { ideaId: number; crits: Criterion[] }) {
  const [d, setD] = useState<DossierData | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const [play, setPlay] = useState<number | null>(null);
  useEffect(() => { api.get<DossierData>(`/api/finals/${ideaId}/dossier`).then(setD).catch((e) => setErr(e.message)); }, [ideaId]);
  const evById = useMemo(() => new Map((d?.evidence ?? []).map((e) => [e.id, e])), [d]);
  if (err) return <ErrorNote error={err} />;
  if (!d) return <Spinner />;
  const x = d.dossier;
  if (!x || !Object.keys(x).length) return <div className="card p-5 text-sm text-muted">No evaluation file yet. Run the final-round evaluation for this submission.</div>;
  const v = x.video ?? {};
  const code = x.code ?? {};
  const chip = (id: number) => <EvChip key={id} ev={evById.get(id)} id={id} onOpen={() => setOpen(id)} />;
  const videoAtt = v.attachment_id;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        <Tile label="Final score" value={d.final.final_score ?? "–"} hint={d.final.final_basis} />
        <Tile label="AI score" value={x.ai_score ?? "–"} hint={x.confidence != null ? `confidence ${Math.round(x.confidence * 100)}%` : ""} />
        <Tile label="Panel" value={d.final.p2_panel_avg ?? "–"} hint={`${d.final.p2_reviews_count ?? 0} review(s)`} />
        <Tile label="Claims backed by evidence" value={`${(x.claim_stats?.demonstrated_and_implemented ?? 0) + (x.claim_stats?.implemented_not_shown ?? 0)}/${x.claims?.length ?? 0}`} hint={`${x.claim_stats?.demonstrated_and_implemented ?? 0} shown working`} />
        <Tile label="Rank" value={d.final.final_rank ?? "–"} hint={d.final.discuss?.length ? `discuss: ${d.final.discuss.join("; ")}` : ""} tone={d.final.discuss?.length ? "text-orange-700" : ""} />
      </div>

      {((x.health?.length ?? 0) > 0 || (x.flags?.length ?? 0) > 0) && <div className="card p-4 space-y-1">
        <div className="label">Checks and flags</div>
        {[...(x.health ?? []).map((h) => ({ level: h.level, text: `${h.artifact}: ${h.message}` })), ...(x.flags ?? []).map((f) => ({ level: f.level, text: f.message }))].map((f, k) => (
          <div key={k} className={`text-sm ${f.level === "error" ? "text-rose-700" : f.level === "warning" ? "text-amber-700" : "text-muted"}`}>{f.level === "error" ? "✕" : f.level === "warning" ? "!" : "·"} {f.text}</div>))}
        <p className="text-xs text-muted pt-1">Flags point the panel at things to check. They never change the score by themselves.</p>
      </div>}

      {x.summary && <div className="card p-4 space-y-2">
        <div className="flex justify-between items-start gap-3"><p className="text-sm">{x.summary}</p></div>
        <div className="grid md:grid-cols-3 gap-4 text-sm">
          <List title="Strengths" items={x.strengths} /><List title="Weaknesses" items={x.weaknesses} /><List title="Questions for the team" items={x.questions} tone="text-brand-700" />
        </div>
      </div>}

      {x.scores && <div className="card p-4 overflow-x-auto">
        <div className="label">Scores by criterion, with the evidence behind them</div>
        <table className="w-full text-sm"><tbody>{crits.map((c) => { const s = x.scores?.[c.key]; if (!s) return null; return (
          <tr key={c.key} className="border-b border-line align-top">
            <td className="py-2 pr-3 w-48 font-medium">{c.name}<div className="text-xs text-muted font-normal">weight {c.weight}</div></td>
            <td className="py-2 w-28"><ScoreBar value={s.score} max={10} width={50} />{s.confidence != null && <div className={`text-[11px] ${s.confidence <= 0.35 ? "text-orange-700" : "text-muted"}`}>conf. {Math.round(s.confidence * 100)}%</div>}</td>
            <td className="py-2"><div>{s.rationale}</div>
              {s.missing_evidence && <div className="text-xs text-amber-700 mt-0.5">Missing: {s.missing_evidence}</div>}
              <div className="flex flex-wrap gap-1 mt-1">{(s.evidence_ids ?? []).map(chip)}</div></td>
          </tr>); })}</tbody></table>
      </div>}

      {(x.claims?.length ?? 0) > 0 && <div className="card p-4 overflow-x-auto">
        <div className="label">Claims checked against the code, deck and video</div>
        <table className="w-full text-sm"><tbody>{x.claims!.map((c) => (
          <tr key={c.id} className="border-b border-line align-top">
            <td className="py-2 pr-3 w-44"><span className={`chip ${CLAIM[c.status]?.[1] ?? ""}`}>{CLAIM[c.status]?.[0] ?? c.status}</span><div className="text-[11px] text-muted mt-0.5">{c.category} · from {c.source}</div></td>
            <td className="py-2"><div>{c.text}</div><div className="text-xs text-muted">{c.explanation}</div>
              <div className="flex flex-wrap gap-1 mt-1">{c.evidence_ids.map(chip)}</div></td>
          </tr>))}</tbody></table>
      </div>}

      <div className="card p-4 space-y-3">
        <div className="flex items-center gap-3 flex-wrap"><div className="label !mb-0">Demo video</div>
          {v.probe && <span className="text-xs text-muted">{fmtT(v.probe.duration)} · {v.probe.width}×{v.probe.height} · {v.probe.has_audio ? "audio" : "no audio"} · transcript: {v.transcript_engine || "none"}</span>}
          {v.timeline?.working_system_shown && <span className={`chip ${v.timeline.working_system_shown === "yes" ? "bg-emerald-100 text-emerald-800" : v.timeline.working_system_shown === "partly" ? "bg-amber-100 text-amber-800" : "bg-rose-100 text-rose-800"}`}>working system shown: {v.timeline.working_system_shown}</span>}
          {videoAtt && <button className="btn-ghost !text-xs ml-auto" onClick={() => setPlay(0)}>▶ Play video</button>}
        </div>
        {v.error && <ErrorNote error={v.error} />}{v.note && <p className="text-sm text-muted">{v.note}</p>}
        {v.timeline?.summary && <p className="text-sm">{v.timeline.summary}</p>}
        {(v.timeline?.segments?.length ?? 0) > 0 && v.probe?.duration ? <TimelineBar segs={v.timeline!.segments!} duration={v.probe.duration} onSeek={videoAtt ? setPlay : undefined} /> : null}
        {(v.timeline?.segments?.length ?? 0) > 0 && <table className="w-full text-sm"><tbody>{v.timeline!.segments!.map((s, k) => (
          <tr key={k} className="border-b border-line align-top">
            <td className="py-1.5 w-28 tabular-nums">{videoAtt ? <button className="text-brand-700 hover:underline" onClick={() => setPlay(s.start)}>{fmtT(s.start)}–{fmtT(s.end)}</button> : `${fmtT(s.start)}–${fmtT(s.end)}`}</td>
            <td className="w-32"><span className={`inline-block w-2 h-2 rounded-full mr-1.5 ${SEG[s.type] ?? "bg-slate-200"}`} />{s.type.replace("_", " ")}</td>
            <td>{s.summary}{s.features_shown?.length > 0 && <div className="text-xs text-muted">shows: {s.features_shown.join(", ")}</div>}</td></tr>))}</tbody></table>}
        {(v.frames?.length ?? 0) > 0 && <div className="flex gap-2 overflow-x-auto pb-1">{v.frames!.map((f) => (
          <button key={f.image_id} className="shrink-0 text-center" onClick={() => videoAtt ? setPlay(f.t) : undefined} title={`Frame at ${fmtT(f.t)}`}>
            <AuthImage src={`/api/ideas/${ideaId}/images/${f.image_id}/file`} alt={`frame ${fmtT(f.t)}`} className="h-20 rounded border border-line" />
            <div className="text-[11px] text-muted tabular-nums">{fmtT(f.t)}</div></button>))}</div>}
        {d.segments.length > 0 && <details><summary className="text-sm cursor-pointer text-brand-700">Transcript ({d.segments.length} lines)</summary>
          <div className="max-h-64 overflow-auto text-sm mt-2 space-y-0.5">{d.segments.map((s, k) => (
            <div key={k}><button className="tabular-nums text-xs text-brand-700 w-12 inline-block" onClick={() => videoAtt && setPlay(s.start)}>{fmtT(s.start)}</button> {s.text}</div>))}</div></details>}
      </div>

      <div className="card p-4 space-y-3">
        <div className="label">Source code (read, never run)</div>
        {code.error ? <ErrorNote error={code.error} /> : <>
          <div className="grid sm:grid-cols-3 lg:grid-cols-6 gap-3 text-sm">
            {Object.entries(code.facts ?? {}).filter(([, val]) => val != null).map(([k, val]) => (
              <div key={k}><div className="text-xs text-muted">{k.replaceAll("_", " ")}</div><div className="font-medium truncate" title={JSON.stringify(val)}>{typeof val === "object" ? Object.keys(val as object).join(", ") : String(val)}</div></div>))}
          </div>
          <div className="grid md:grid-cols-3 gap-4 text-sm">
            <div><div className="text-xs text-muted mb-1">AI libraries and where</div>
              {Object.keys(code.ai_usage ?? {}).length ? Object.entries(code.ai_usage!).map(([lib, files]) => <div key={lib}><b>{lib}</b> <span className="text-xs text-muted">{files.slice(0, 3).join(", ")}{files.length > 3 ? " …" : ""}</span></div>) : <span className="text-muted">none detected</span>}</div>
            <div><div className="text-xs text-muted mb-1">Git history</div>
              {code.git?.available ? <span>{String(code.git.commits)} commits by {String(code.git.authors)} author(s), {String(code.git.first).slice(0, 10)} → {String(code.git.last).slice(0, 10)}{code.git.shallow ? " (shallow)" : ""}</span> : <span className="text-muted">{String(code.git?.reason ?? "not available")}</span>}</div>
            <div><div className="text-xs text-muted mb-1">Possible stubs / mocks</div>
              {(code.mock_signals ?? []).length ? code.mock_signals!.slice(0, 5).map((m) => <div key={m.file} className="text-xs"><CodeLink ideaId={ideaId} path={m.file} line={m.lines[0]} /> <span className="text-muted">{m.words.join(", ")}</span></div>) : <span className="text-muted">none</span>}</div>
          </div>
          {(code.selected?.length ?? 0) > 0 && <details><summary className="text-sm cursor-pointer text-brand-700">Files the evaluator read ({code.selected!.length})</summary>
            <div className="text-xs mt-2 grid md:grid-cols-2 gap-x-6">{code.selected!.map((f) => <div key={f.path}><CodeLink ideaId={ideaId} path={f.path} /> <span className="text-muted">{f.reason}{f.truncated ? " (partly)" : ""}</span></div>)}</div></details>}
          {code.wiki && <details open><summary className="text-sm cursor-pointer text-brand-700">What the code really implements</summary><div className="mt-2"><Markdown>{code.wiki}</Markdown></div></details>}
          {(code.modules?.length ?? 0) > 0 && <details><summary className="text-sm cursor-pointer text-brand-700">Module summaries ({code.modules!.length})</summary>
            <div className="space-y-3 mt-2">{code.modules!.map((m) => <div key={m.module}><div className="font-mono text-xs">{m.module}</div><Markdown>{m.summary}</Markdown></div>)}</div></details>}
        </>}
      </div>

      <StepsCard state={d.state} builtAt={x.built_at} />
      <EvidenceModal ideaId={ideaId} id={open} ev={open ? evById.get(open) : undefined} onClose={() => setOpen(null)} onPlay={(t) => { setOpen(null); setPlay(t); }} />
      {videoAtt && <VideoModal ideaId={ideaId} attId={videoAtt} t={play} onClose={() => setPlay(null)} />}
    </div>
  );
}

function Tile({ label, value, hint, tone }: { label: string; value: React.ReactNode; hint?: string; tone?: string }) {
  return <div className="card p-3"><div className="text-xs text-muted">{label}</div><div className={`text-xl font-semibold tabular-nums ${tone ?? ""}`}>{value}</div>{hint && <div className={`text-[11px] ${tone || "text-muted"}`}>{hint}</div>}</div>;
}

function List({ title, items, tone }: { title: string; items?: string[]; tone?: string }) {
  return <div><div className="text-xs text-muted mb-1">{title}</div>{items?.length ? <ul className={`list-disc ml-4 space-y-0.5 ${tone ?? ""}`}>{items.map((s, k) => <li key={k}>{s}</li>)}</ul> : <span className="text-muted">–</span>}</div>;
}

function EvChip({ ev, id, onOpen }: { ev?: Ev; id: number; onOpen: () => void }) {
  return <button className="chip bg-slate-100 text-slate-700 hover:bg-brand-50 hover:text-brand-700 max-w-[280px] truncate" title={ev?.text.slice(0, 300)} onClick={onOpen}>
    <span className="opacity-60 mr-1">{KIND_ICON[ev?.kind ?? ""] ?? "E"}</span>{ev?.locator ?? `E${id}`}</button>;
}

function TimelineBar({ segs, duration, onSeek }: { segs: Segment[]; duration: number; onSeek?: (t: number) => void }) {
  return (
    <div>
      <div className="flex h-3 rounded overflow-hidden border border-line">{segs.map((s, k) => (
        <button key={k} className={`${SEG[s.type] ?? "bg-slate-200"} h-full border-r border-white/60`} style={{ width: `${Math.max(0.5, ((s.end - s.start) / duration) * 100)}%` }}
          title={`${fmtT(s.start)} ${s.type}: ${s.summary}`} onClick={() => onSeek?.(s.start)} />))}</div>
      <div className="flex gap-3 text-[11px] text-muted mt-1 flex-wrap">{Object.entries(SEG).map(([k, c]) => <span key={k}><span className={`inline-block w-2 h-2 rounded-full mr-1 ${c}`} />{k.replace("_", " ")}</span>)}</div>
    </div>
  );
}

function CodeLink({ ideaId, path, line }: { ideaId: number; path: string; line?: number }) {
  const [open, setOpen] = useState(false);
  return <><button className="font-mono text-brand-700 hover:underline" onClick={() => setOpen(true)}>{path}{line ? `:${line}` : ""}</button>
    {open && <Modal open title={path} onClose={() => setOpen(false)} wide><CodeView ideaId={ideaId} path={path} start={line} end={line} /></Modal>}</>;
}

export function CodeView({ ideaId, path, start, end }: { ideaId: number; path: string; start?: number; end?: number }) {
  const [text, setText] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { api.get<{ text: string }>(`/api/finals/${ideaId}/code?path=${encodeURIComponent(path)}`).then((r) => setText(r.text)).catch((e) => setErr(e.message)); }, [ideaId, path]);
  useEffect(() => { if (text != null && start && box.current) box.current.querySelector(`[data-l="${start}"]`)?.scrollIntoView({ block: "center" }); }, [text, start]);
  if (err) return <ErrorNote error={err} />;
  if (text == null) return <Spinner />;
  return (
    <div ref={box} className="max-h-[65vh] overflow-auto font-mono text-[12px] leading-5 border border-line rounded">
      {text.split("\n").map((l, k) => { const n = k + 1; const hit = start && n >= start && n <= (end ?? start); return (
        <div key={k} data-l={n} className={`flex ${hit ? "bg-amber-100" : ""}`}><span className="w-12 shrink-0 text-right pr-2 text-slate-400 select-none">{n}</span><span className="whitespace-pre">{l}</span></div>); })}
    </div>
  );
}

function EvidenceModal({ ideaId, id, ev, onClose, onPlay }: { ideaId: number; id: number | null; ev?: Ev; onClose: () => void; onPlay: (t: number) => void }) {
  const [full, setFull] = useState<Ev | null>(null);
  useEffect(() => { setFull(null); if (id) api.get<Ev>(`/api/finals/${ideaId}/evidence/${id}`).then(setFull).catch(() => {}); }, [ideaId, id]);
  if (!id) return null;
  const e = full ?? ev;
  const r = (e?.ref ?? {}) as { path?: string; start?: number; end?: number; t?: number; image_id?: number };
  return (
    <Modal open title={e ? `${e.locator}` : `Evidence E${id}`} onClose={onClose} wide>
      {!e ? <Spinner /> : e.kind === "code" && r.path ? <CodeView ideaId={ideaId} path={r.path} start={r.start} end={r.end} />
        : <div className="space-y-3">
          {e.kind === "frame" && r.image_id && <AuthImage src={`/api/ideas/${ideaId}/images/${r.image_id}/file`} alt={e.locator} className="max-h-[50vh] rounded border border-line" />}
          {(e.kind === "frame" || e.kind === "speech") && r.t != null && e.attachment_id && <button className="btn-ghost !text-xs" onClick={() => onPlay(r.t!)}>▶ Play from {fmtT(r.t)}</button>}
          <div className="text-sm whitespace-pre-wrap max-h-[50vh] overflow-auto">{e.text}</div>
          <p className="text-xs text-muted">Evidence E{e.id} · {e.kind}</p>
        </div>}
    </Modal>
  );
}

function VideoModal({ ideaId, attId, t, onClose }: { ideaId: number; attId: number; t: number | null; onClose: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const ref = useRef<HTMLVideoElement>(null);
  const want = t != null;
  useEffect(() => {
    if (!want || url) return;
    api.get<Blob>(`/api/ideas/${ideaId}/attachments/${attId}/file`).then((b) => setUrl(URL.createObjectURL(b))).catch((e) => setErr(e.message));
  }, [want, url, ideaId, attId]);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const seek = useCallback(() => { if (ref.current && t != null) { ref.current.currentTime = t; ref.current.play().catch(() => {}); } }, [t]);
  useEffect(() => { seek(); }, [seek]);
  if (t == null) return null;
  return (
    <Modal open title={`Demo video · ${fmtT(t)}`} onClose={onClose} wide>
      {err ? <ErrorNote error={err} /> : !url ? <Spinner label="Loading video…" /> :
        <video ref={ref} src={url} controls className="w-full max-h-[70vh] bg-black rounded" onLoadedMetadata={seek} />}
    </Modal>
  );
}

function StepsCard({ state, builtAt }: { state: Record<string, { status: string; error: string; at: string }>; builtAt?: string }) {
  const rows = Object.entries(state ?? {});
  if (!rows.length) return null;
  return (
    <details className="card p-4"><summary className="text-sm cursor-pointer text-muted">Pipeline steps for this submission{builtAt ? ` · file built ${new Date(builtAt).toLocaleString()}` : ""}</summary>
      <table className="w-full text-xs mt-2"><tbody>{rows.map(([k, s]) => (
        <tr key={k} className="border-b border-line"><td className="py-1 w-24 font-medium">{k}</td>
          <td className={`w-16 ${s.status === "ok" ? "text-emerald-700" : "text-rose-700"}`}>{s.status}</td>
          <td className="w-44 text-muted">{s.at ? new Date(s.at).toLocaleString() : ""}</td><td className="text-amber-700">{s.error}</td></tr>))}</tbody></table>
    </details>
  );
}

