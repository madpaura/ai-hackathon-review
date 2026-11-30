import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { ErrorNote, Modal } from "./ui";

interface Options {
  steps: { key: string; label: string }[];
  presets: { key: string; label: string; steps: string[]; hint: string }[];
  scopes: { key: string; label: string }[];
  status: Record<string, number>;
}

/** What each step already has, e.g. "24/24 extracted", so admins can see what is safe to skip. */
function have(step: string, s: Record<string, number>): string {
  switch (step) {
    case "fetch": return `${s.fetched}/${s.docs} fetched`;
    case "extract": return `${s.extracted}/${s.readable_docs} extracted`;
    case "images": return "";
    case "doc_wiki": return `${s.doc_wikis}/${s.readable_docs} have a wiki`;
    case "idea_wiki": return `${s.idea_wikis}/${s.ideas} have a wiki`;
    case "score": return `${s.scored}/${s.ideas} scored`;
    case "themes": return `${s.themed}/${s.ideas} have a theme`;
    case "similarity": return `${s.similarity}/${s.ideas} done`;
    default: return "";
  }
}

export function PipelineDialog({ open, ideaIds, onClose, onStarted }: {
  open: boolean; ideaIds?: number[]; onClose: () => void; onStarted: (jobId: number) => void;
}) {
  const [o, setO] = useState<Options | null>(null);
  const [preset, setPreset] = useState("full");
  const [steps, setSteps] = useState<string[]>([]);
  const [scope, setScope] = useState("all");
  const [force, setForce] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!open) return;
    setErr(null);
    api.get<Options>("/api/pipeline/options").then((r) => {
      setO(r);
      // Data already processed? Default to jumping straight to analysis.
      const s = r.status;
      const ready = s.ideas > 0 && s.idea_wikis >= s.ideas;
      const p = r.presets.find((x) => x.key === (ready ? "analysis" : "full")) ?? r.presets[0];
      setPreset(p.key); setSteps(p.steps);
    }).catch((e) => setErr(e.message));
  }, [open]);
  const chosen = o?.presets.find((p) => p.key === preset);
  const matchesPreset = useMemo(() => o?.presets.find((p) => p.steps.length === steps.length && p.steps.every((x) => steps.includes(x)))?.key ?? "custom", [o, steps]);
  useEffect(() => { if (o) setPreset(matchesPreset); }, [matchesPreset, o]);

  async function start() {
    setBusy(true); setErr(null);
    try {
      const r = await api.post<{ job_id: number }>("/api/pipeline/phase1", { steps, scope, force, idea_ids: ideaIds?.length ? ideaIds : null });
      onStarted(r.job_id);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const perIdea = steps.some((x) => ["fetch", "extract", "images", "doc_wiki", "idea_wiki", "score"].includes(x));
  return (
    <Modal open={open} onClose={onClose} title={ideaIds?.length ? `Run AI on ${ideaIds.length} selected idea${ideaIds.length === 1 ? "" : "s"}` : "Run AI pipeline"} wide>
      {!o ? <ErrorNote error={err} /> : (
        <div className="grid md:grid-cols-[1fr_1.1fr] gap-5">
          <div className="space-y-2">
            <div className="label">Start from</div>
            {o.presets.map((p) => (
              <label key={p.key} className={`block border rounded-lg px-3 py-2 cursor-pointer ${preset === p.key ? "border-brand-400 bg-brand-50/50" : "border-line hover:bg-slate-50"}`}>
                <span className="flex items-center gap-2 text-sm font-medium"><input type="radio" checked={preset === p.key} onChange={() => { setPreset(p.key); setSteps(p.steps); }} />{p.label}</span>
                <span className="block text-xs text-muted ml-6">{p.hint}</span>
              </label>))}
            {preset === "custom" && <div className="border border-brand-400 bg-brand-50/50 rounded-lg px-3 py-2 text-sm font-medium">Custom selection</div>}
          </div>
          <div className="space-y-3">
            <div>
              <div className="label">Steps</div>
              <div className="border border-line rounded-lg divide-y divide-line">
                {o.steps.map((s, k) => (
                  <label key={s.key} className={`flex items-center gap-2 px-3 py-1.5 text-sm cursor-pointer ${steps.includes(s.key) ? "" : "text-muted"}`}>
                    <input type="checkbox" checked={steps.includes(s.key)} onChange={(e) => setSteps(e.target.checked ? o.steps.map((x) => x.key).filter((x) => x === s.key || steps.includes(x)) : steps.filter((x) => x !== s.key))} />
                    <span className="w-4 text-xs text-muted tabular-nums">{k + 1}</span>
                    <span className="flex-1">{s.label}</span>
                    <span className="text-[11px] text-muted tabular-nums">{have(s.key, o.status)}</span>
                  </label>))}
                <div className="flex items-center gap-2 px-3 py-1.5 text-sm text-muted"><input type="checkbox" checked disabled /><span className="w-4" /><span className="flex-1">Rank, tiers & outliers</span><span className="text-[11px]">always · no AI</span></div>
              </div>
              {chosen && steps.includes("score") && !steps.includes("idea_wiki") && o.status.idea_wikis < o.status.ideas &&
                <p className="text-xs text-amber-700 mt-1">{o.status.ideas - o.status.idea_wikis} idea(s) have no wiki yet; they will be scored from their form fields only.</p>}
            </div>
            {!ideaIds?.length && <div><label className="label">Ideas</label>
              <select className="input" value={scope} onChange={(e) => setScope(e.target.value)}>{o.scopes.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}</select></div>}
            <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={force} onChange={(e) => setForce(e.target.checked)} />
              <span>Redo the chosen steps even when nothing changed<span className="block text-xs text-muted">Off: documents, wikis, scores and themes whose inputs are unchanged are reused (no AI cost). On: e.g. to re-read files that were replaced at the source.</span></span></label>
            <ErrorNote error={err} />
            <div className="flex justify-between items-center gap-2">
              <span className="text-xs text-muted">{perIdea ? "Per-idea steps run in parallel (Admin → AI models → Parallel processing)." : "No per-idea AI work."}</span>
              <div className="flex gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button>
                <button className="btn-primary" disabled={busy} onClick={start}>{busy ? "Starting…" : steps.length ? "Run" : "Re-rank only"}</button></div>
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
}
