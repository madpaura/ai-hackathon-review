import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api";
import { canReview, useAuth } from "../auth";
import { ErrorNote, JobProgress, RecBadge, Spinner, fmtDate, useJob } from "../components/ui";
import type { IdeaRow, PromptGroup, PromptStage, PromptVersion } from "../types";
import { NewRunModal } from "./Runs";

interface Crit { key: string; name: string; description: string; weight: number; active: boolean; }
interface DryRow { idea_id: number; project_id: string; title: string; before: { score: number | null; recommendation: string; scores: Record<string, number> }; after: { score: number | null; recommendation: string; scores: Record<string, number>; summary: string; red_flags: string[] } }

export default function PromptStudio() {
  const { user } = useAuth();
  const admin = canReview(user);  // reviewers tune prompts, rubric and themes too
  const [groups, setGroups] = useState<PromptGroup[]>([]);
  const [stages, setStages] = useState<PromptStage[]>([]);
  const [params, setParams] = useSearchParams();
  const key = params.get("key") || "score_phase1";
  const setKey = (k: string) => setParams({ key: k }, { replace: true });
  const [sel, setSel] = useState<PromptVersion | null>(null);
  const [system, setSystem] = useState("");
  const [template, setTemplate] = useState("");
  const [notes, setNotes] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const [runFor, setRunFor] = useState<number | null>(null);
  const nav = useNavigate();
  const job = useJob(jobId);

  const load = useCallback(async () => {
    const [g, st] = await Promise.all([api.get<PromptGroup[]>("/api/prompts"), api.get<PromptStage[]>("/api/prompt-stages")]);
    setGroups(g); setStages(st);
    return g;
  }, []);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);
  const group = groups.find((g) => g.key === key);
  const stage = group?.stage || "shortlist";
  const stageInfo = stages.find((s) => s.key === stage);
  const sections = useMemo(() => {
    const out: { name: string; items: PromptGroup[] }[] = [];
    for (const g of groups.filter((x) => x.stage === stage)) {
      const sec = out.find((x) => x.name === g.section);
      if (sec) sec.items.push(g); else out.push({ name: g.section, items: [g] });
    }
    return out;
  }, [groups, stage]);
  function pickStage(s: string) {
    if (s === stage) return;
    const first = groups.find((g) => g.stage === s);
    if (first) setKey(first.key);
  }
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
      <div className="border-b border-line flex gap-1 overflow-x-auto">
        {stages.map((s) => (
          <button key={s.key} onClick={() => pickStage(s.key)} className={`px-4 py-2 text-sm whitespace-nowrap border-b-2 -mb-px ${s.key === stage ? "border-brand-600 text-brand-700 font-semibold" : "border-transparent text-muted hover:text-slate-800"}`}>
            {s.label} <span className="text-xs text-muted font-normal">{groups.filter((g) => g.stage === s.key).length}</span>
          </button>
        ))}
      </div>
      {stageInfo && <p className="text-sm text-muted -mt-1">{stageInfo.description}</p>}
      <div className="grid lg:grid-cols-[240px_1fr] gap-4">
        <div className="card p-2 h-fit space-y-2">
          {sections.map((sec) => (
            <div key={sec.name}>
              <div className="px-3 pt-1 pb-0.5 text-[11px] uppercase tracking-wide text-muted font-semibold">{sec.name}</div>
              {sec.items.map((g) => (
                <button key={g.key} onClick={() => setKey(g.key)} className={`w-full text-left rounded-lg px-3 py-2 text-sm ${g.key === key ? "bg-brand-50 text-brand-700 font-semibold" : "hover:bg-slate-50"}`}>
                  {g.name}<div className="text-xs text-muted font-normal"><span className="font-mono">{g.key}</span> · v{g.versions.find((v) => v.active)?.version} active · {g.versions.length}</div>
                </button>
              ))}
            </div>
          ))}
        </div>
        <div className="space-y-4 min-w-0">
          <div className="card p-4 space-y-3">
            <div className="flex justify-between items-start gap-3">
              <div><div className="font-semibold">{group?.name} <span className="font-mono text-xs text-muted font-normal">{key}</span></div><p className="text-sm text-muted">{group?.description}</p>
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
              {key === "score_phase1" && sel && !dirty && <button className="btn-ghost" onClick={() => setRunFor(sel.version)} title="Score ideas with this version without changing live scores, then compare">Trial run with v{sel.version}…</button>}
              {key === "score_phase1" && <button className="btn-ghost" onClick={async () => { const r = await api.post<{ job_id: number }>("/api/pipeline/rescore", {}); setJobId(r.job_id); }}>Re-score all with active</button>}
            </div>}
            <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
            {job && <JobProgress job={job} />}
            {key === "score_phase1" && <p className="text-xs text-muted">To nudge the prompt safely: save a draft version, start a <b>trial run</b> on it, then compare runs and the panel's agreement in <Link className="underline text-brand-700" to="/runs">Scoring runs</Link>. Make the best run live from there.</p>}
          </div>
          {key === "classify_ideas" && <ThemeEditor readOnly={!admin} />}
          {key === "score_phase1" && <DryRun system={system} template={template} />}
          {runFor != null && <NewRunModal open version={runFor} onClose={() => setRunFor(null)} onStarted={(r) => { setRunFor(null); nav(`/runs?ids=0,${r.id}`); }} />}
          {(key === "score_phase1" || key === "eval_phase2" || key === "eval_criterion" || key === "eval_summary") && <RubricEditor phase={key === "score_phase1" ? 1 : 2} readOnly={!admin} />}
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

interface Theme { name: string; description: string }
interface Tax { mode: string; categories: Theme[]; default: Theme[]; counts: Record<string, number>; job_id?: number | null }

function ThemeEditor({ readOnly }: { readOnly: boolean }) {
  const [t, setT] = useState<Tax | null>(null);
  const [rows, setRows] = useState<Theme[]>([]);
  const [mode, setMode] = useState("taxonomy");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [jobId, setJobId] = useState<number | null>(null);
  const load = useCallback(() => api.get<Tax>("/api/taxonomy").then((r) => { setT(r); setRows(r.categories); setMode(r.mode); }), []);
  const job = useJob(jobId, () => load());
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);
  if (!t) return null;
  const upd = (i: number, p: Partial<Theme>) => setRows(rows.map((r, j) => (j === i ? { ...r, ...p } : r)));
  const move = (i: number, d: number) => { const n = [...rows]; const [x] = n.splice(i, 1); n.splice(Math.max(0, Math.min(n.length, i + d)), 0, x); setRows(n); };
  async function save() {
    setErr(null); setMsg("");
    try { const r = await api.put<Tax>("/api/taxonomy", { mode, categories: rows.filter((x) => x.name.trim()), reclassify: true }); setT(r); setRows(r.categories); if (r.job_id) setJobId(r.job_id); setMsg(mode === "taxonomy" ? "Saved. Ideas are being re-classified." : "Saved. Automatic clusters are being recomputed."); }
    catch (e) { setErr((e as Error).message); }
  }
  const total = Object.values(t.counts).reduce((a, b) => a + b, 0);
  return (
    <div className="card p-4 space-y-3">
      <div className="flex justify-between items-start gap-3 flex-wrap">
        <div><div className="font-semibold">Themes</div>
          <p className="text-sm text-muted">The broad categories every idea is placed in (shown as <b>Theme</b> in Shortlisting, Dashboard and charts). The description tells the AI what belongs in each theme, so it matters as much as the name. “Other” is added automatically.</p></div>
        <select className="input !w-auto" value={mode} disabled={readOnly} onChange={(e) => setMode(e.target.value)}>
          <option value="taxonomy">Classify into these themes (AI)</option>
          <option value="auto">Automatic clusters from text similarity</option>
        </select>
      </div>
      {mode === "taxonomy" && <>
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="w-14" /><th className="w-[32%]">Theme</th><th>What belongs here (sent to the AI)</th><th className="w-16 text-right">Ideas</th><th className="w-8" /></tr></thead>
          <tbody>{rows.map((r, i) => (
            <tr key={i} className="border-t border-line align-top">
              <td className="py-1.5 whitespace-nowrap text-muted">{!readOnly && <><button className="px-1" onClick={() => move(i, -1)} title="Move up">↑</button><button className="px-1" onClick={() => move(i, 1)} title="Move down">↓</button></>}</td>
              <td className="py-1.5 pr-2"><input className="input" value={r.name} disabled={readOnly} onChange={(e) => upd(i, { name: e.target.value })} /></td>
              <td className="py-1.5 pr-2"><textarea className="input !text-xs" rows={2} value={r.description} disabled={readOnly} onChange={(e) => upd(i, { description: e.target.value })} /></td>
              <td className="py-1.5 text-right tabular-nums">{t.counts[r.name] ? <Link className="text-brand-700 hover:underline" to={`/ideas?f.cluster_label=${encodeURIComponent(r.name)}`}>{t.counts[r.name]}</Link> : <span className="text-muted">0</span>}</td>
              <td className="py-1.5 text-right">{!readOnly && <button className="btn-ghost !px-1.5" onClick={() => setRows(rows.filter((_, j) => j !== i))}>✕</button>}</td>
            </tr>))}
            {["Other", "Unclassified"].filter((k) => t.counts[k]).map((k) => (
              <tr key={k} className="border-t border-line text-muted"><td /><td className="py-1.5 italic">{k}</td><td className="text-xs">{k === "Other" ? "Ideas the AI could not place in any theme. Many here means a theme is missing." : "Not classified yet (or the theme was removed)."}</td>
                <td className="text-right tabular-nums"><Link className="text-brand-700 hover:underline" to={`/ideas?f.cluster_label=${k}`}>{t.counts[k]}</Link></td><td /></tr>))}
          </tbody></table>
        {!readOnly && <div className="flex gap-2 flex-wrap">
          <button className="btn-ghost" onClick={() => setRows([...rows, { name: "", description: "" }])}>+ Theme</button>
          <button className="btn-ghost" onClick={() => setRows(t.default)} title="Replace the list with the built-in themes">Reset to built-in list</button>
        </div>}
      </>}
      {mode === "auto" && <p className="text-sm text-muted">Ideas are grouped by text similarity and each group is named by the AI (cluster_names prompt). Useful for spotting themes you have not thought of; group names change between runs.</p>}
      {!readOnly && <div className="flex justify-end items-center gap-3"><span className="text-xs text-muted">{total} ideas. Only ideas whose text or theme list changed are re-classified.</span><button className="btn-primary" onClick={save}>Save & re-classify</button></div>}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      {job && job.status !== "done" && <JobProgress job={job} />}
    </div>
  );
}
