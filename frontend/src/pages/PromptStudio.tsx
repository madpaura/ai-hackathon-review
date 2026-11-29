import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import { isAdmin, useAuth } from "../auth";
import { ErrorNote, JobProgress, RecBadge, Spinner, fmtDate, useJob } from "../components/ui";
import type { IdeaRow, PromptGroup, PromptVersion } from "../types";

interface Crit { key: string; name: string; description: string; weight: number; active: boolean; }
interface DryRow { idea_id: number; project_id: string; title: string; before: { score: number | null; recommendation: string; scores: Record<string, number> }; after: { score: number | null; recommendation: string; scores: Record<string, number>; summary: string; red_flags: string[] } }

export default function PromptStudio() {
  const { user } = useAuth();
  const admin = isAdmin(user);
  const [groups, setGroups] = useState<PromptGroup[]>([]);
  const [key, setKey] = useState("score_phase1");
  const [sel, setSel] = useState<PromptVersion | null>(null);
  const [system, setSystem] = useState("");
  const [template, setTemplate] = useState("");
  const [notes, setNotes] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId);

  const load = useCallback(async () => {
    const g = await api.get<PromptGroup[]>("/api/prompts");
    setGroups(g);
    return g;
  }, []);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);
  const group = groups.find((g) => g.key === key);
  useEffect(() => {
    const v = group?.versions.find((x) => x.active) || group?.versions[0];
    if (v) { setSel(v); setSystem(v.system); setTemplate(v.template); setNotes(""); }
  }, [group]);
  const dirty = sel && (system !== sel.system || template !== sel.template);

  async function saveVersion(activate: boolean) {
    setErr(null); setMsg("");
    try {
      const v = await api.post<PromptVersion>(`/api/prompts/${key}/versions`, { system, template, notes, activate });
      await load(); setMsg(`Saved ${key} v${v.version}${activate ? " and activated" : ""}.`);
    } catch (e) { setErr((e as Error).message); }
  }
  async function activate(v: PromptVersion) { await api.post(`/api/prompts/${key}/activate/${v.version}`); await load(); setMsg(`Activated v${v.version}.`); }

  if (!groups.length) return <Spinner />;
  return (
    <div className="p-5 space-y-4 max-w-[1500px]">
      <div><h1 className="text-xl font-semibold">Prompt Studio</h1>
        <p className="text-sm text-muted">Tune how the AI reads and judges ideas. Every version is kept, and every AI score records the version that produced it. Dry-run on sample ideas before re-scoring everything.</p></div>
      <div className="grid lg:grid-cols-[220px_1fr] gap-4">
        <div className="card p-2 h-fit">
          {groups.map((g) => (
            <button key={g.key} onClick={() => setKey(g.key)} className={`w-full text-left rounded-lg px-3 py-2 text-sm ${g.key === key ? "bg-brand-50 text-brand-700 font-semibold" : "hover:bg-slate-50"}`}>
              {g.key.replaceAll("_", " ")}<div className="text-xs text-muted font-normal">v{g.versions.find((v) => v.active)?.version} active · {g.versions.length} versions</div>
            </button>
          ))}
        </div>
        <div className="space-y-4 min-w-0">
          <div className="card p-4 space-y-3">
            <div className="flex justify-between items-start gap-3">
              <div><div className="font-semibold">{key}</div><p className="text-sm text-muted">{group?.description}</p>
                <p className="text-xs text-muted mt-1">Placeholders: {group?.placeholders.split(", ").map((p) => <code key={p} className="bg-slate-100 rounded px-1 mr-1">{`{{${p}}}`}</code>)}. The output JSON schema is fixed by the system.</p></div>
              <select className="input w-52" value={sel?.version} onChange={(e) => { const v = group!.versions.find((x) => x.version === +e.target.value)!; setSel(v); setSystem(v.system); setTemplate(v.template); }}>
                {group?.versions.map((v) => <option key={v.version} value={v.version}>v{v.version}{v.active ? " (active)" : ""} · {v.created_by}</option>)}
              </select>
            </div>
            {sel && <p className="text-xs text-muted">Viewing v{sel.version} by {sel.created_by}, {fmtDate(sel.created_at)}{sel.notes && ` · “${sel.notes}”`}</p>}
            <div><label className="label">System prompt</label><textarea className="input font-mono !text-xs" rows={5} value={system} onChange={(e) => setSystem(e.target.value)} readOnly={!admin} /></div>
            <div><label className="label">Instruction template</label><textarea className="input font-mono !text-xs" rows={16} value={template} onChange={(e) => setTemplate(e.target.value)} readOnly={!admin} /></div>
            {admin && <div className="flex flex-wrap gap-2 items-center">
              <input className="input flex-1 min-w-[200px]" placeholder="Change note (e.g. 'penalise unquantified impact harder')" value={notes} onChange={(e) => setNotes(e.target.value)} />
              {sel && !sel.active && !dirty && <button className="btn-ghost" onClick={() => activate(sel)}>Activate v{sel.version}</button>}
              <button className="btn-ghost" disabled={!dirty} onClick={() => saveVersion(false)}>Save as draft version</button>
              <button className="btn-primary" disabled={!dirty} onClick={() => saveVersion(true)}>Save & activate</button>
              {key === "score_phase1" && <button className="btn-ghost" onClick={async () => { const r = await api.post<{ job_id: number }>("/api/pipeline/rescore", {}); setJobId(r.job_id); }}>Re-score all with active</button>}
            </div>}
            <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
            {job && <JobProgress job={job} />}
          </div>
          {key === "score_phase1" && <DryRun system={system} template={template} />}
          {(key === "score_phase1" || key === "eval_phase2") && <RubricEditor phase={key === "score_phase1" ? 1 : 2} readOnly={!admin} />}
        </div>
      </div>
    </div>
  );
}

function DryRun({ system, template }: { system: string; template: string }) {
  const [ideas, setIdeas] = useState<IdeaRow[]>([]);
  const [pick, setPick] = useState<number[]>([]);
  const [rows, setRows] = useState<DryRow[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<IdeaRow[]>("/api/ideas").then((r) => { setIdeas(r); const s = [...r].filter((x) => x.ai_score != null).sort((a, b) => (b.ai_score ?? 0) - (a.ai_score ?? 0)); setPick([s[0], s[Math.floor(s.length / 2)], s[s.length - 1]].filter(Boolean).map((x) => x.id)); }); }, []);
  const opts = useMemo(() => ideas.map((i) => ({ id: i.id, label: `${i.project_id} · ${i.title} (${i.ai_score ?? "–"})` })), [ideas]);
  async function run() {
    setBusy(true); setErr(null);
    try { setRows(await api.post<DryRow[]>("/api/prompts/score_phase1/dry-run", { system, template, idea_ids: pick })); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <div className="card p-4 space-y-3">
      <div className="font-semibold">Dry run: try the prompt above on sample ideas</div>
      <p className="text-sm text-muted">Pre-selected: highest, median and lowest scored ideas. Nothing on the ideas changes.</p>
      <div className="flex flex-wrap gap-2">
        {pick.map((id, k) => <select key={k} className="input w-80" value={id} onChange={(e) => setPick(pick.map((p, j) => (j === k ? +e.target.value : p)))}>{opts.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}</select>)}
        {pick.length < 5 && <button className="btn-ghost" onClick={() => opts[0] && setPick([...pick, opts[0].id])}>+ idea</button>}
        <button className="btn-primary" disabled={busy || !pick.length} onClick={run}>{busy ? "Scoring…" : "Run dry run"}</button>
      </div>
      <ErrorNote error={err} />
      {rows && <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2">Idea</th><th>Current</th><th>Draft prompt</th><th>Δ</th><th>Draft summary / flags</th></tr></thead>
        <tbody>{rows.map((r) => { const delta = r.after.score != null && r.before.score != null ? Math.round((r.after.score - r.before.score) * 10) / 10 : null; return (
          <tr key={r.idea_id} className="border-b border-line align-top"><td className="py-2 pr-2 font-medium">{r.title}<div className="text-xs text-muted font-mono">{r.project_id}</div></td>
            <td className="py-2">{r.before.score ?? "–"} <RecBadge rec={r.before.recommendation} /></td>
            <td className="py-2">{r.after.score ?? "–"} <RecBadge rec={r.after.recommendation} /></td>
            <td className={`py-2 tabular-nums font-semibold ${delta && delta > 0 ? "text-emerald-700" : delta && delta < 0 ? "text-rose-700" : ""}`}>{delta != null ? (delta > 0 ? `+${delta}` : delta) : ""}</td>
            <td className="py-2 text-xs text-slate-600">{r.after.summary}{r.after.red_flags?.length > 0 && <div className="text-rose-700">{r.after.red_flags.join("; ")}</div>}</td></tr>); })}</tbody></table>}
    </div>
  );
}

function RubricEditor({ phase, readOnly }: { phase: 1 | 2; readOnly: boolean }) {
  const [rows, setRows] = useState<Crit[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<Crit[]>(`/api/rubric/${phase}`).then(setRows); }, [phase]);
  const total = rows.filter((r) => r.active).reduce((s, r) => s + Number(r.weight || 0), 0);
  const upd = (i: number, p: Partial<Crit>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  async function save() {
    setErr(null); setMsg("");
    try { setRows(await api.put<Crit[]>(`/api/rubric/${phase}`, rows.map((r) => ({ ...r, weight: Number(r.weight) })))); setMsg("Rubric saved. Re-score to apply it to all ideas."); } catch (e) { setErr((e as Error).message); }
  }
  return (
    <div className="card p-4 space-y-3">
      <div className="flex justify-between"><div className="font-semibold">Phase {phase} rubric</div><span className="text-xs text-muted">Weights are relative (total {total}); the score is normalised to 0–100.</span></div>
      <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th>On</th><th>Key</th><th>Name</th><th>What it means (sent to the AI)</th><th className="w-24">Weight</th><th className="w-14">%</th></tr></thead>
        <tbody>{rows.map((r, i) => (
          <tr key={i} className="border-t border-line">
            <td className="py-1.5"><input type="checkbox" checked={r.active} disabled={readOnly} onChange={(e) => upd(i, { active: e.target.checked })} /></td>
            <td><input className="input !text-xs font-mono w-36" value={r.key} disabled={readOnly} onChange={(e) => upd(i, { key: e.target.value })} /></td>
            <td><input className="input w-48" value={r.name} disabled={readOnly} onChange={(e) => upd(i, { name: e.target.value })} /></td>
            <td><input className="input" value={r.description} disabled={readOnly} onChange={(e) => upd(i, { description: e.target.value })} /></td>
            <td><input className="input" type="number" min={0} value={r.weight} disabled={readOnly} onChange={(e) => upd(i, { weight: e.target.value as unknown as number })} /></td>
            <td className="tabular-nums text-muted">{r.active && total ? Math.round((Number(r.weight) / total) * 100) : 0}%</td>
          </tr>))}</tbody></table>
      {!readOnly && <div className="flex gap-2 justify-end">
        <button className="btn-ghost" onClick={() => setRows([...rows, { key: `criterion_${rows.length + 1}`, name: "New criterion", description: "", weight: 10, active: true }])}>+ Criterion</button>
        <button className="btn-primary" onClick={save}>Save rubric</button></div>}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
    </div>
  );
}
