import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { PolarAngleAxis, PolarGrid, PolarRadiusAxis, Radar, RadarChart, ResponsiveContainer, Tooltip } from "recharts";
import { api } from "../api";
import { ReferenceCard } from "../components/Reference";
import { canReview, isAdmin, useAuth } from "../auth";
import { AuthImage, ErrorNote, JobProgress, Markdown, Modal, RecBadge, RelevanceBadge, ScoreBar, Spinner, StatusBadge, TierBadge, fmtDate, useJob } from "../components/ui";
import { Dossier } from "../components/Dossier";
import type { AttachmentSummary, Criterion, CritScore, IdeaDetail as Detail, ImageAsset, Review } from "../types";
import { FormAnswer } from "../components/FormFields";

const TABS = ["Overview", "AI Assessment", "Wiki & Documents", "Similar", "Review", "Final Round", "Timeline", "Ask AI"] as const;
type Tab = (typeof TABS)[number];
const DECISION_STATES = new Set(["SHORTLISTED", "ON_HOLD", "REJECTED", "WINNER", "FINALIST", "NOT_SELECTED"]);

export default function IdeaDetail() {
  const { id } = useParams();
  const { user } = useAuth();
  const nav = useNavigate();
  const [d, setD] = useState<Detail | null>(null);
  const [tab, setTab] = useState<Tab>("Overview");
  const [err, setErr] = useState<string | null>(null);
  const [move, setMove] = useState<{ to: string; reason: string } | null>(null);
  const [ids, setIds] = useState<number[]>([]);
  const [toast, setToast] = useState("");

  const load = useCallback(() => {
    api.get<Detail>(`/api/ideas/${id}`).then(setD).catch((e) => setErr(e.message));
  }, [id]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { api.get<{ id: number; rank_overall: number | null }[]>("/api/ideas").then((r) => setIds([...r].sort((a, b) => (a.rank_overall ?? 1e9) - (b.rank_overall ?? 1e9)).map((x) => x.id))).catch(() => {}); }, []);

  if (err) return <div className="p-6"><ErrorNote error={err} /></div>;
  if (!d) return <Spinner />;
  const pos = ids.indexOf(d.id);
  const prev = pos > 0 ? ids[pos - 1] : null;
  const next = pos >= 0 && pos < ids.length - 1 ? ids[pos + 1] : null;

  async function doMove() {
    if (!move || !d) return;
    try {
      const r = await api.post<{ email: { status: string; to: string; auto_send_job: number | null } | null }>(`/api/ideas/${d.id}/transition`, move);
      setMove(null); load();
      if (r.email) setToast(r.email.status === "needs_address" ? "Email queued, but no address is known for the submitter. Add one on the Overview tab." : r.email.auto_send_job ? `Email being sent to ${r.email.to}.` : `Email to ${r.email.to} queued in the Outbox.`);
    } catch (e) { setErr((e as Error).message); }
  }

  return (
    <div className="p-5 space-y-4 max-w-[1400px]">
      <div className="flex items-center gap-2 text-sm text-muted">
        <Link to="/ideas" className="hover:text-ink">← Shortlisting</Link>
        <span className="flex-1" />
        <button className="btn-ghost" disabled={!prev} onClick={() => prev && nav(`/ideas/${prev}`)}>‹ Prev</button>
        <span className="tabular-nums">{pos + 1} / {ids.length}</span>
        <button className="btn-ghost" disabled={!next} onClick={() => next && nav(`/ideas/${next}`)}>Next ›</button>
      </div>

      <div className="card p-5">
        <div className="flex flex-wrap items-start gap-4">
          <div className="flex-1 min-w-[300px]">
            <div className="flex items-center gap-2 text-xs text-muted mb-1">
              <span className="font-mono">{d.project_id}</span>·
              <Link to={`/ideas?f.cluster_label=${encodeURIComponent(d.cluster_label || "")}`} className="hover:underline" title={(d.theme_reason as string) || "Theme"}>{d.cluster_label}</Link>
              {d.theme_secondary ? <span title="Second theme">+ {d.theme_secondary as string}</span> : null}
              {typeof d.theme_confidence === "number" && d.theme_confidence < 0.5 && <span className="chip bg-amber-50 text-amber-800" title={(d.theme_reason as string) || ""}>theme uncertain</span>}
              {d.duplicate_flag && <span className="chip bg-orange-100 text-orange-800">possible duplicate of “{d.nearest_title}”</span>}
              {d.conflicted && <span className="chip bg-slate-200 text-slate-700">Conflict of interest: you are on this team</span>}
            </div>
            <h1 className="text-xl font-semibold leading-snug">{d.title}</h1>
            <p className="text-sm text-slate-600 mt-1.5 max-w-3xl">{d.ai_summary || (d.form ?? []).find((f) => f.role === "problem")?.value || d.problem_statement}</p>
            <div className="flex flex-wrap items-center gap-2 mt-3">
              <StatusBadge status={d.status} /><TierBadge tier={d.tier} /><RecBadge rec={d.ai_recommendation} />
              {d.tags.map((t) => <span key={t} className="chip bg-brand-50 text-brand-700">#{t}</span>)}
              <TagEditor idea={d} onSaved={load} />
            </div>
            <Assignees d={d} onChange={load} />
          </div>
          <div className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm min-w-[300px]">
            <Metric label="AI score" value={<ScoreBar value={d.ai_score} />} />
            <Metric label="Panel avg" value={<ScoreBar value={d.panel_avg} />} />
            <Metric label="Rank" value={d.rank_overall ? `#${d.rank_overall} (${d.percentile}th pct)` : "–"} />
            <Metric label="Rank in theme" value={d.rank_in_cluster ? `#${d.rank_in_cluster} of ${d.cluster_size}` : "–"} />
            <Metric label="Reviews" value={`${d.reviews_count ?? 0} · ✓${d.accept} ✗${d.reject} ⏸${d.hold}`} />
            <Metric label="AI confidence" value={d.ai_confidence != null ? `${Math.round(d.ai_confidence * 100)}%` : "–"} />
            {d.p2_ai_score != null && <Metric label="Final AI score" value={<ScoreBar value={d.p2_ai_score} />} />}
            {d.final_decision && <Metric label="Decision" value={<span title={d.decision_reason}>{d.final_decision}</span>} />}
          </div>
        </div>
        {canReview(user) && d.allowed_transitions.length > 0 && (
          <div className="flex flex-wrap gap-2 mt-4 pt-4 border-t border-line items-center">
            <span className="text-xs font-semibold text-muted uppercase mr-1">Move to</span>
            {d.allowed_transitions.filter((s) => !["PROCESSING", "INGESTED", "AI_SCREENED"].includes(s)).map((s) => (
              <button key={s} onClick={() => setMove({ to: s, reason: "" })}
                className={s === "SHORTLISTED" || s === "WINNER" ? "btn-success" : s === "REJECTED" || s === "NOT_SELECTED" ? "btn-danger" : "btn-ghost"}>
                {s.replaceAll("_", " ")}
              </button>
            ))}
          </div>
        )}
      </div>

      {toast && <div className="rounded-lg border border-brand-100 bg-brand-50 px-3 py-2 text-sm text-brand-700 flex justify-between">✉ {toast}<button onClick={() => setToast("")}>×</button></div>}
      <div className="border-b border-line flex gap-1 overflow-x-auto">
        {TABS.map((t) => <button key={t} className={`tab ${tab === t ? "tab-active" : ""}`} onClick={() => setTab(t)}>{t}</button>)}
      </div>

      {tab === "Overview" && <Overview d={d} />}
      {tab === "AI Assessment" && <Assessment d={d} />}
      {tab === "Wiki & Documents" && <Documents d={d} onChange={load} />}
      {tab === "Similar" && <Similar d={d} />}
      {tab === "Review" && <ReviewPanel d={d} phase={1} onSaved={load} />}
      {tab === "Final Round" && <FinalPanel d={d} onChange={load} />}
      {tab === "Timeline" && <Timeline id={d.id} />}
      {tab === "Ask AI" && <AskAI id={d.id} />}

      <Modal open={!!move} onClose={() => setMove(null)} title={`Move to ${move?.to.replaceAll("_", " ")}`}>
        {move && (
          <div className="space-y-3">
            <p className="text-sm text-muted">From <b>{d.status}</b>. This is recorded in the idea's timeline and the audit log.</p>
            {["SHORTLISTED", "REJECTED", "ON_HOLD", "WINNER", "FINALIST", "NOT_SELECTED"].includes(move.to) && <p className="text-xs text-muted">If email notifications are enabled for this decision, an email to {d.submitter_email || d.submitter_email_resolved || "the submitter"} will be queued in the Email Outbox (or sent, if auto-send is on).</p>}
            <div><label className="label">Reason {DECISION_STATES.has(move.to) && "(required)"}</label>
              <textarea className="input" rows={3} value={move.reason} onChange={(e) => setMove({ ...move, reason: e.target.value })} autoFocus /></div>
            <div className="flex justify-end gap-2">
              <button className="btn-ghost" onClick={() => setMove(null)}>Cancel</button>
              <button className="btn-primary" disabled={DECISION_STATES.has(move.to) && !move.reason.trim()} onClick={doMove}>Confirm</button>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: React.ReactNode }) {
  return <div><div className="text-xs text-muted">{label}</div><div className="font-medium">{value}</div></div>;
}

interface Assignee { user_id: number; username: string; name: string; assigned_by: string; created_at: string }

function Assignees({ d, onChange }: { d: Detail; onChange: () => void }) {
  const { user } = useAuth();
  const [users, setUsers] = useState<{ id: number; username: string; full_name: string; role: string; active: boolean }[]>([]);
  const [adding, setAdding] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const list = (d.assignees as Assignee[] | undefined) ?? [];
  const admin = canReview(user);  // reviewers manage assignments too
  if (!list.length && !admin) return null;
  async function add(uid: number) {
    setErr(null);
    try {
      const r = await api.post<{ created: number; conflicts: number }>("/api/assignments", { idea_ids: [d.id], user_ids: [uid], mode: "each" });
      if (r.conflicts) setErr("That reviewer has a conflict of interest with this idea.");
      setAdding(false); onChange();
    } catch (e) { setErr((e as Error).message); }
  }
  async function remove(uid: number) {
    try { await api.post("/api/assignments/remove", { idea_ids: [d.id], user_ids: [uid] }); onChange(); } catch (e) { setErr((e as Error).message); }
  }
  return (
    <div className="flex flex-wrap items-center gap-1.5 mt-2 text-xs">
      <span className="text-muted">Assigned to:</span>
      {list.length === 0 && <span className="text-muted italic">nobody</span>}
      {list.map((a) => (
        <span key={a.user_id} className={`chip ${a.user_id === user?.id ? "bg-brand-600 text-white" : "bg-slate-100 text-slate-700"}`} title={`by ${a.assigned_by}, ${fmtDate(a.created_at)}`}>
          {a.name || a.username}{admin && <button className="ml-1 opacity-70 hover:opacity-100" onClick={() => remove(a.user_id)} title="Unassign">×</button>}
        </span>))}
      {admin && (adding
        ? <select className="input !py-0.5 !text-xs !w-44" autoFocus defaultValue="" onBlur={() => setAdding(false)} onChange={(e) => e.target.value && add(Number(e.target.value))}>
            <option value="">Choose reviewer…</option>
            {users.filter((u) => u.active && (u.role === "reviewer" || u.role === "admin") && !list.some((a) => a.user_id === u.id)).map((u) => <option key={u.id} value={u.id}>{u.full_name || u.username}</option>)}
          </select>
        : <button className="text-brand-700 underline" onClick={() => { setAdding(true); if (!users.length) api.get<typeof users>("/api/users").then(setUsers); }}>+ assign</button>)}
      {err && <span className="text-rose-700">{err}</span>}
    </div>
  );
}

function TagEditor({ idea, onSaved }: { idea: Detail; onSaved: () => void }) {
  const { user } = useAuth();
  const [v, setV] = useState("");
  if (!canReview(user)) return null;
  return (
    <form className="inline-flex" onSubmit={async (e) => { e.preventDefault(); if (!v.trim()) return; await api.patch(`/api/ideas/${idea.id}`, { tags: [...idea.tags, v.trim()] }); setV(""); onSaved(); }}>
      <input className="input !py-0.5 !text-xs w-28" placeholder="+ tag" value={v} onChange={(e) => setV(e.target.value)} />
    </form>
  );
}

function Field({ label, value }: { label: string; value: string }) {
  if (!value) return null;
  return <div><div className="label">{label}</div><div className="whitespace-pre-wrap text-sm leading-relaxed">{value}</div></div>;
}

function FormField({ f }: { f: Detail["form"][number] }) {
  if (!f.value) return null;
  return <div><div className="label">{f.label}</div>
    <div className="text-sm leading-relaxed">{f.hidden ? <span className="text-muted" title="Hidden in blind review">•••</span> : <FormAnswer kind={f.kind} value={f.value} />}</div></div>;
}

function EmailField({ d }: { d: Detail }) {
  const { user } = useAuth();
  const [v, setV] = useState(d.submitter_email || "");
  const [editing, setEditing] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const derived = !d.submitter_email && d.submitter_email_resolved;
  if (!editing) return (
    <div><div className="label">Email</div>
      <div className="text-sm">{d.submitter_email || (derived ? <span>{d.submitter_email_resolved} <span className="text-xs text-muted">(from address pattern)</span></span> : <span className="text-amber-700">not set</span>)}
        {canReview(user) && <button className="ml-2 text-xs text-brand-700 underline" onClick={() => setEditing(true)}>edit</button>}</div></div>
  );
  return (
    <div><div className="label">Email</div>
      <form className="flex gap-2" onSubmit={async (e) => { e.preventDefault(); setErr(null); try { await api.patch(`/api/ideas/${d.id}`, { submitter_email: v }); window.location.reload(); } catch (x) { setErr((x as Error).message); } }}>
        <input className="input" value={v} onChange={(e) => setV(e.target.value)} placeholder="name@company.com" autoFocus /><button className="btn-ghost">Save</button></form>
      <ErrorNote error={err} /></div>
  );
}

function Overview({ d }: { d: Detail }) {
  return (
    <div className="grid lg:grid-cols-3 gap-4">
      <div className="card p-5 lg:col-span-2 space-y-4">
        {(d.form ?? []).filter((f) => f.kind === "longtext").map((f) => <FormField key={f.key} f={f} />)}
      </div>
      <div className="space-y-4">
        <div className="card p-5 space-y-3">
          <Field label="Submitter" value={`${d.employee_name}${d.employee_id && d.employee_id !== "•••" ? ` (${d.employee_id})` : ""}`} />
          {!d.blind && <EmailField d={d} />}
          <Field label="Team name" value={d.team_name} />
          <Field label="Team members" value={d.team_members} />
          {(d.form ?? []).filter((f) => f.kind !== "longtext").map((f) => <FormField key={f.key} f={f} />)}
          <Field label="AI keywords" value={d.ai_keywords} />
          {d.blind && <p className="text-xs text-muted">Blind review is on: submitter identity is hidden.</p>}
        </div>
        {!d.blind && d.notifications?.length > 0 && (
          <div className="card p-5"><div className="label">Emails to submitter</div>
            {d.notifications.map((n) => (
              <div key={n.id} className="text-sm py-1 border-b border-line last:border-0 flex justify-between gap-2">
                <span>{(n.label || n.event.replaceAll("_", " ")).toLowerCase()} → {n.to_email || "no address"}</span>
                <span className={n.status === "sent" ? "text-emerald-700" : n.status === "cancelled" ? "text-muted" : n.status === "pending" ? "text-sky-700" : "text-rose-700"} title={n.error}>{n.status.replace("_", " ")}</span>
              </div>))}
            <Link to="/outbox" className="text-xs text-brand-700 underline">Open Outbox</Link>
          </div>
        )}
        <ReferenceCard items={d.reference} />
        {Object.keys(d.extra_columns || {}).length > 0 && (
          <div className="card p-5 space-y-2"><div className="label">Other imported columns</div>
            {Object.entries(d.extra_columns).map(([k, v]) => <Field key={k} label={k} value={v} />)}</div>
        )}
      </div>
    </div>
  );
}

function CritTable({ crits, scores, compare }: { crits: Criterion[]; scores: Record<string, CritScore>; compare?: Record<string, number> }) {
  return (
    <table className="w-full text-sm">
      <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 pr-3">Criterion</th><th className="w-14">Weight</th><th className="w-36">AI score</th>{compare && <th className="w-16">Panel</th>}<th>Rationale & evidence</th></tr></thead>
      <tbody>
        {crits.map((c) => {
          const s = scores?.[c.key];
          return (
            <tr key={c.key} className="border-b border-line align-top">
              <td className="py-2.5 pr-3 font-medium" title={c.description}>{c.name}</td>
              <td className="py-2.5 text-muted">{c.weight}</td>
              <td className="py-2.5"><ScoreBar value={s?.score ?? null} max={10} width={70} /></td>
              {compare && <td className="py-2.5 tabular-nums">{compare[c.key] ?? "–"}</td>}
              <td className="py-2.5 text-slate-700">{s?.rationale}{s?.evidence && <div className="text-xs text-muted mt-1 italic">“{s.evidence}”</div>}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function ScoreRadar({ crits, scores, panel }: { crits: Criterion[]; scores: Record<string, CritScore>; panel?: Record<string, number> }) {
  const data = crits.map((c) => ({ c: c.name.split(" ")[0], ai: scores?.[c.key]?.score ?? 0, panel: panel?.[c.key] ?? 0 }));
  return (
    <ResponsiveContainer width="100%" height={260}>
      <RadarChart data={data} outerRadius="72%">
        <PolarGrid /><PolarAngleAxis dataKey="c" tick={{ fontSize: 11 }} /><PolarRadiusAxis domain={[0, 10]} tick={false} axisLine={false} />
        <Radar name="AI" dataKey="ai" stroke="#2952d9" fill="#2952d9" fillOpacity={0.25} />
        {panel && <Radar name="Panel" dataKey="panel" stroke="#059669" fill="#059669" fillOpacity={0.15} />}
        <Tooltip />
      </RadarChart>
    </ResponsiveContainer>
  );
}

function usePanelCriterionAvg(ideaId: number, phase: number) {
  const [avg, setAvg] = useState<Record<string, number> | undefined>();
  useEffect(() => {
    api.get<{ mine: Review | null; others: Review[] }>(`/api/ideas/${ideaId}/reviews?phase=${phase}`).then((r) => {
      const all = [...r.others, ...(r.mine?.submitted ? [r.mine] : [])];
      if (!all.length) return setAvg(undefined);
      const out: Record<string, number> = {};
      for (const k of Object.keys(all[0].scores)) out[k] = Math.round((all.reduce((s, x) => s + (x.scores[k] ?? 0), 0) / all.length) * 10) / 10;
      setAvg(out);
    }).catch(() => {});
  }, [ideaId, phase]);
  return avg;
}

function ListBox({ title, items, tone }: { title: string; items: string[]; tone?: string }) {
  return (
    <div className="card p-4">
      <div className="label">{title}</div>
      {items?.length ? <ul className={`list-disc pl-5 space-y-1 text-sm ${tone || ""}`}>{items.map((x, i) => <li key={i}>{x}</li>)}</ul> : <p className="text-sm text-muted">None</p>}
    </div>
  );
}

function Assessment({ d }: { d: Detail }) {
  const crits = d.criteria["1"];
  const panel = usePanelCriterionAvg(d.id, 1);
  const [hist, setHist] = useState<{ id: number; prompt_version: string; model: string; score: number; created_at: string; dry_run: boolean; recommendation: string }[]>([]);
  useEffect(() => { api.get<typeof hist>(`/api/ideas/${d.id}/assessments`).then(setHist).catch(() => {}); }, [d.id]);
  if (!d.ai_scores || !Object.keys(d.ai_scores).length) return <div className="card p-5 text-muted">Not scored yet. An admin can run the AI pipeline from the Shortlisting page.</div>;
  return (
    <div className="space-y-4">
      <div className="grid lg:grid-cols-3 gap-4">
        <div className="card p-5 lg:col-span-2"><CritTable crits={crits} scores={d.ai_scores} compare={panel} /></div>
        <div className="card p-4">
          <ScoreRadar crits={crits} scores={d.ai_scores} panel={panel} />
          <p className="text-xs text-muted text-center">Blue: AI · Green: panel average (once reviews are submitted)</p>
          <p className="text-xs text-muted mt-2">Model: {d.ai_model} · Prompt: {d.ai_prompt_version}</p>
        </div>
      </div>
      <div className="grid md:grid-cols-2 lg:grid-cols-4 gap-4">
        <ListBox title="Strengths" items={d.ai_strengths} />
        <ListBox title="Weaknesses" items={d.ai_weaknesses} />
        <ListBox title="Red flags" items={d.red_flags_list} tone="text-rose-700" />
        <ListBox title="Unsupported claims" items={d.claims_unsupported} tone="text-orange-700" />
      </div>
      <ListBox title="Questions to ask the team" items={d.questions} />
      {d.external?.length > 0 && <ExternalScores d={d} />}
      {d.pipeline_error && <ErrorNote error={`Pipeline: ${d.pipeline_error}`} />}
      <div className="card p-4">
        <div className="label">Scoring history</div>
        <table className="w-full text-sm"><tbody>
          {hist.map((h) => <tr key={h.id} className="border-b border-line"><td className="py-1.5">{fmtDate(h.created_at)}</td><td>{h.prompt_version}{h.dry_run && " (dry run)"}</td><td className="text-muted">{h.model}</td><td className="tabular-nums">{h.score}</td><td><RecBadge rec={h.recommendation} /></td></tr>)}
        </tbody></table>
      </div>
    </div>
  );
}

function ExternalScores({ d }: { d: Detail }) {
  const name = (k: string) => d.criteria["1"].find((c) => c.key === k)?.name ?? k;
  return (
    <div className="card p-4 space-y-3">
      <div className="label">Other review systems <Link className="normal-case font-normal text-brand-700 hover:underline ml-1" to="/external">compare all →</Link></div>
      {d.external.map((x) => (
        <div key={x.source_id} className="border-b border-line last:border-0 pb-2">
          <div className="flex items-center gap-3 flex-wrap text-sm">
            <Link className="font-medium text-brand-700 hover:underline" to={`/external?source=${x.source_id}`}>{x.name}</Link>
            <span className="chip bg-slate-100 text-slate-700">{x.kind === "ai" ? "AI" : x.kind === "human" ? "human" : "other"}</span>
            <span className="tabular-nums">{x.score ?? "–"}<span className="text-muted text-xs"> /100</span></span>
            {x.recommendation && <RecBadge rec={x.recommendation} />}
            {d.ai_score != null && x.score != null && <span className={`text-xs ${Math.abs(x.score - d.ai_score) >= 15 ? "text-orange-700 font-semibold" : "text-muted"}`}>
              {x.score - d.ai_score > 0 ? "+" : ""}{(x.score - d.ai_score).toFixed(1)} vs our AI</span>}
          </div>
          {Object.keys(x.criteria).length > 0 && <div className="text-xs text-muted mt-1">{Object.entries(x.criteria).map(([k, v]) => `${name(k)} ${v}`).join(" · ")}</div>}
          {x.rows.filter((r) => r.comment || r.reviewer).map((r, k) => (
            <div key={k} className="text-xs mt-1"><span className="text-muted">{r.reviewer || "Comment"}{x.rows.length > 1 && r.raw_score ? ` (${r.raw_score})` : ""}:</span> {r.comment}</div>))}
        </div>))}
    </div>
  );
}

function AttachmentRow({ a, ideaId, onOpen, onChange }: { a: AttachmentSummary; ideaId: number; onOpen: () => void; onChange: () => void }) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const ok = a.extract_status === "ok";
  const repo = !!a.repo_link;
  async function remove() {
    setBusy(true); setErr(null);
    try { await api.del(`/api/ideas/${ideaId}/attachments/${a.id}`); onChange(); }
    catch (e) { setErr((e as Error).message); setBusy(false); setConfirm(false); }
  }
  return (
    <div className="flex items-center gap-3 py-2 border-b border-line text-sm">
      <span className={`h-2 w-2 rounded-full ${ok ? "bg-emerald-500" : a.fetch_status === "failed" || a.extract_status === "failed" ? "bg-rose-500" : "bg-slate-300"}`} />
      <div className="flex-1 min-w-0">
        <div className="font-medium truncate">{a.filename || a.source} <span className="text-xs text-muted">· {a.kind}{a.phase === 2 ? " · final" : ""}</span></div>
        <div className="text-xs text-muted truncate">
          {err ? <span className="text-rose-700">{err}</span>
            : repo && a.fetch_status === "failed" ? <span className="text-rose-700" title={a.fetch_error}>{a.fetch_error}</span>
            : repo ? (a.fetch_status === "ok" ? <span className="text-emerald-700">Repository reachable · cloned when the submission is evaluated</span> : "Repository link · checked on Retry or when evaluated")
            : a.fetch_status === "failed" ? <span className="text-rose-700">Fetch failed: {a.fetch_error}</span>
            : a.extract_status === "failed" ? <span className="text-rose-700">Extraction failed: {a.extract_error}</span>
              : ok ? `${a.extractor} · ${a.chars.toLocaleString()} chars${a.images_found ? ` · ${a.images_found} images (${a.images_described} explained${a.images_failed ? `, ${a.images_failed} failed` : ""})` : ""}${a.has_wiki ? " · wiki ready" : ""}` : `${a.fetch_status} / ${a.extract_status}${a.transcriber ? ` · ${a.transcriber}` : ""}`}
        </div>
      </div>
      {ok && <button className="btn-ghost" onClick={onOpen}>View</button>}
      {repo && /^https?:\/\//.test(a.source) && <a className="btn-ghost" href={a.source.replace(/\.git$/, "")} target="_blank" rel="noreferrer">Open</a>}
      {a.fetch_status === "ok" && a.has_file !== false && <button className="btn-ghost" onClick={() => api.download(`/api/ideas/${ideaId}/attachments/${a.id}/file`, a.filename)}>Download</button>}
      {canReview(user) && !confirm && <button className="btn-ghost" disabled={busy} title={repo ? "Check the repository can be read (uses the GitHub token)" : "Fetch and read the file again"}
        onClick={async () => { setBusy(true); setErr(null); try { await api.post(`/api/ideas/${ideaId}/attachments/${a.id}/retry`); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); onChange(); } }}>{busy ? "…" : repo ? "Check" : "Retry"}</button>}
      {isAdmin(user) && (confirm
        ? <span className="flex items-center gap-1 whitespace-nowrap"><span className="text-xs text-rose-700">Delete{repo ? " this link" : " this file"}?</span>
            <button className="btn-danger !py-1" disabled={busy} onClick={remove}>{busy ? "…" : "Delete"}</button>
            <button className="btn-ghost !py-1" disabled={busy} onClick={() => setConfirm(false)}>Cancel</button></span>
        : <button className="btn-ghost !text-rose-700" disabled={busy} title={repo ? "Remove this repository link (also clears the idea's repository link)" : "Delete this file permanently"} onClick={() => setConfirm(true)}>Delete</button>)}
    </div>
  );
}

function UploadBox({ ideaId, phase, onDone }: { ideaId: number; phase: number; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  return (
    <label className="block border-2 border-dashed border-line rounded-lg p-3 text-center text-sm text-muted cursor-pointer hover:bg-slate-50">
      {busy ? "Uploading…" : "Upload a file manually (fallback when a link can't be fetched)"}
      <input type="file" className="hidden" onChange={async (e) => {
        const f = e.target.files?.[0]; if (!f) return;
        setBusy(true); setErr(null);
        const fd = new FormData(); fd.append("file", f); fd.append("phase", String(phase));
        try { const a = await api.post<AttachmentSummary>(`/api/ideas/${ideaId}/attachments`, fd); await api.post(`/api/ideas/${ideaId}/attachments/${a.id}/retry`); onDone(); }
        catch (x) { setErr((x as Error).message); } finally { setBusy(false); }
      }} />
      <ErrorNote error={err} />
    </label>
  );
}

function FigureCard({ ideaId, img, onZoom }: { ideaId: number; img: ImageAsset; onZoom: (img: ImageAsset) => void }) {
  return (
    <div className="border border-line rounded-lg overflow-hidden bg-white flex flex-col">
      {img.has_file ? <AuthImage src={`/api/ideas/${ideaId}/images/${img.id}/file`} alt={img.title || img.location} className="h-36 w-full object-contain bg-slate-50 cursor-zoom-in" onClick={() => onZoom(img)} />
        : <div className="h-36 bg-slate-50 flex items-center justify-center text-xs text-muted">no preview</div>}
      <div className="p-2.5 text-xs space-y-1 flex-1">
        <div className="flex items-center gap-1.5 flex-wrap"><b className="text-sm">{img.title || img.kind || img.location}</b><RelevanceBadge r={img.relevance} /></div>
        <div className="text-muted">{img.location} · {img.kind.replaceAll("_", " ") || img.status}{img.source === "page_render" ? " · scanned page" : ""}</div>
        {img.intent && <p><i>Intent:</i> {img.intent}</p>}
        {img.status === "failed" && <p className="text-rose-700">{img.error}</p>}
        {img.status === "skipped" && <p className="text-muted">Skipped: {img.skip_reason}</p>}
      </div>
    </div>
  );
}

function ImageZoom({ ideaId, img, onClose }: { ideaId: number; img: ImageAsset | null; onClose: () => void }) {
  return (
    <Modal open={!!img} onClose={onClose} title={img ? `${img.title || img.kind} · ${img.location}` : ""} wide>
      {img && <div className="grid md:grid-cols-2 gap-4">
        {img.has_file && <AuthImage src={`/api/ideas/${ideaId}/images/${img.id}/file`} alt={img.title} className="w-full max-h-[65vh] object-contain bg-slate-50 rounded" />}
        <div className="text-sm space-y-2 max-h-[65vh] overflow-auto">
          <div className="flex gap-2"><RelevanceBadge r={img.relevance} /><span className="chip bg-slate-100">{img.kind.replaceAll("_", " ")}</span><span className="text-xs text-muted">{img.width}×{img.height}</span></div>
          {img.intent && <div><div className="label">Intent</div>{img.intent}</div>}
          {img.description && <div><div className="label">What it shows</div>{img.description}</div>}
          {img.key_data?.length > 0 && <div><div className="label">Key data</div><ul className="list-disc pl-5">{img.key_data.map((k, i) => <li key={i}>{k}</li>)}</ul></div>}
          {img.supports_claims && <div><div className="label">Evidence value</div>{img.supports_claims}</div>}
          {img.text_in_image && <div><div className="label">Text in image</div><Markdown>{img.text_in_image}</Markdown></div>}
          <p className="text-xs text-muted">Analysed by {img.model || "—"}</p>
        </div>
      </div>}
    </Modal>
  );
}

function Documents({ d, onChange }: { d: Detail; onChange: () => void }) {
  const [open, setOpen] = useState<{ a: AttachmentSummary; wiki: string; text: string; images: ImageAsset[] } | null>(null);
  const [view, setView] = useState<"wiki" | "text" | "images">("wiki");
  const [images, setImages] = useState<ImageAsset[]>([]);
  const [zoom, setZoom] = useState<ImageAsset | null>(null);
  const [showAll, setShowAll] = useState(false);
  const { user } = useAuth();
  useEffect(() => { api.get<ImageAsset[]>(`/api/ideas/${d.id}/images`).then(setImages).catch(() => {}); }, [d.id, d.attachments]);
  async function show(a: AttachmentSummary) {
    const r = await api.get<{ wiki_md: string; extracted_md: string; images: ImageAsset[] }>(`/api/ideas/${d.id}/attachments/${a.id}`);
    setOpen({ a, wiki: r.wiki_md, text: r.extracted_md, images: r.images }); setView("wiki");
  }
  const rank: Record<string, number> = { high: 0, medium: 1, low: 2, decorative: 3, "": 4 };
  const evidence = images.filter((i) => i.status === "described").sort((a, b) => rank[a.relevance] - rank[b.relevance]);
  const other = images.filter((i) => i.status !== "described" && i.status !== "duplicate" && i.has_file);
  return (
    <div className="grid lg:grid-cols-5 gap-4">
      <div className="card p-5 lg:col-span-3"><div className="label">Idea wiki (what the AI scorer reads)</div><Markdown>{d.idea_wiki}</Markdown></div>
      <div className="lg:col-span-2 space-y-3">
        <div className="card p-4">
          <div className="label">Attachments ({d.attachments.length})</div>
          {d.attachments.length === 0 && <p className="text-sm text-muted">No attachments referenced.</p>}
          {d.attachments.map((a) => <AttachmentRow key={a.id} a={a} ideaId={d.id} onOpen={() => show(a)} onChange={onChange} />)}
          {canReview(user) && <div className="mt-3"><UploadBox ideaId={d.id} phase={1} onDone={onChange} /></div>}
        </div>
        {(evidence.length > 0 || other.length > 0) && (
          <div className="card p-4">
            <div className="flex justify-between items-center mb-2"><div className="label !mb-0">Visual evidence ({evidence.length} explained)</div>
              {other.length > 0 && <button className="text-xs text-brand-700 underline" onClick={() => setShowAll(!showAll)}>{showAll ? "Hide" : "Show"} {other.length} not analysed</button>}</div>
            <div className="grid grid-cols-2 gap-2">
              {evidence.map((img) => <FigureCard key={img.id} ideaId={d.id} img={img} onZoom={setZoom} />)}
              {showAll && other.map((img) => <FigureCard key={img.id} ideaId={d.id} img={img} onZoom={setZoom} />)}
            </div>
          </div>
        )}
      </div>
      <ImageZoom ideaId={d.id} img={zoom} onClose={() => setZoom(null)} />
      <Modal open={!!open} onClose={() => setOpen(null)} title={open?.a.filename || ""} wide>
        {open && (<>
          <div className="flex gap-1 mb-3 border-b border-line">
            <button className={`tab ${view === "wiki" ? "tab-active" : ""}`} onClick={() => setView("wiki")}>LLM wiki</button>
            <button className={`tab ${view === "text" ? "tab-active" : ""}`} onClick={() => setView("text")}>Extracted text + figures</button>
            <button className={`tab ${view === "images" ? "tab-active" : ""}`} onClick={() => setView("images")}>Images ({open.images.length})</button>
          </div>
          {open.a.extract_notes?.length > 0 && <p className="text-xs text-muted mb-2">Extractor: <b>{open.a.extractor}</b> · {open.a.extract_notes.join(" · ")}</p>}
          <div className="max-h-[65vh] overflow-auto">
            {view === "images" ? (
              <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">{open.images.map((img) => <FigureCard key={img.id} ideaId={d.id} img={img} onZoom={setZoom} />)}</div>
            ) : <Markdown>{view === "wiki" ? open.wiki : open.text}</Markdown>}
          </div>
        </>)}
      </Modal>
    </div>
  );
}

function Similar({ d }: { d: Detail }) {
  return (
    <div className="card p-5">
      <p className="text-sm text-muted mb-3">Nearest ideas by semantic similarity. A similarity of {">"}0.85 is flagged as a possible duplicate, worth merging or comparing.</p>
      <table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2">Idea</th><th>Similarity</th><th>AI score</th><th>Status</th><th /></tr></thead>
        <tbody>{d.similar.map((s) => (
          <tr key={s.id} className="border-b border-line">
            <td className="py-2"><Link className="text-brand-700 font-medium" to={`/ideas/${s.id}`}>{s.title}</Link> <span className="text-xs text-muted font-mono">{s.project_id}</span></td>
            <td><ScoreBar value={Math.round(s.similarity * 100)} width={60} /></td>
            <td className="tabular-nums">{s.ai_score ?? "–"}</td>
            <td><StatusBadge status={s.status} /></td>
            <td><Link className="btn-ghost" to={`/compare?ids=${d.id},${s.id}`}>Compare</Link></td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

export function ReviewPanel({ d, phase, onSaved }: { d: Detail; phase: 1 | 2; onSaved: () => void }) {
  const { user } = useAuth();
  const crits = d.criteria[String(phase)];
  const ai = phase === 1 ? d.ai_scores : d.p2_scores;
  const [data, setData] = useState<{ mine: Review | null; others: Review[]; others_hidden: boolean } | null>(null);
  const [scores, setScores] = useState<Record<string, number>>({});
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [rec, setRec] = useState("");
  const [comment, setComment] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [saved, setSaved] = useState("");
  const [comments, setComments] = useState<{ id: number; user: string; body: string; created_at: string; phase: number }[]>([]);
  const [newComment, setNewComment] = useState("");

  const load = useCallback(async () => {
    const r = await api.get<NonNullable<typeof data>>(`/api/ideas/${d.id}/reviews?phase=${phase}`);
    setData(r);
    if (r.mine) { setScores(r.mine.scores); setReasons(r.mine.override_reasons); setRec(r.mine.recommendation); setComment(r.mine.comment); }
    setComments(await api.get(`/api/ideas/${d.id}/comments`));
  }, [d.id, phase]);
  useEffect(() => { load(); }, [load]);

  const total = crits.reduce((s, c) => s + c.weight, 0) || 1;
  const filled = crits.filter((c) => scores[c.key]);
  const overall = filled.length ? Math.round((filled.reduce((s, c) => s + c.weight * scores[c.key], 0) / filled.reduce((s, c) => s + c.weight, 0)) * 100) / 10 : null;

  async function save(submit: boolean) {
    setErr(null); setSaved("");
    try {
      await api.put(`/api/ideas/${d.id}/reviews/me`, { phase, scores, override_reasons: reasons, recommendation: rec, comment, submit });
      setSaved(submit ? "Review submitted." : "Draft saved."); await load(); onSaved();
    } catch (e) { setErr((e as Error).message); }
  }

  const blocked = d.conflicted || !canReview(user);
  return (
    <div className="grid lg:grid-cols-5 gap-4">
      <div className="card p-5 lg:col-span-3 space-y-4">
        <div className="flex items-center justify-between">
          <div><div className="font-semibold">My {phase === 2 ? "final" : "shortlisting"} review</div>
            <div className="text-xs text-muted">Score each criterion 1–10. Weighted overall: <b className="tabular-nums">{overall ?? "–"}</b>/100{data?.mine?.submitted && " · submitted (you can still update it)"}</div></div>
          {!blocked && ai && Object.keys(ai).length > 0 && <button className="btn-ghost" onClick={() => setScores(Object.fromEntries(crits.map((c) => [c.key, ai[c.key]?.score ?? 5])))} title="Start from the AI's scores, then adjust">Prefill from AI</button>}
        </div>
        {blocked && <ErrorNote error={d.conflicted ? "You have a conflict of interest with this idea and cannot review it." : "Your role is read-only."} />}
        {crits.map((c) => {
          const aiS = ai?.[c.key]?.score;
          const diverge = scores[c.key] && aiS && Math.abs(scores[c.key] - aiS) >= 3;
          return (
            <div key={c.key}>
              <div className="flex items-center justify-between text-sm">
                <span className="font-medium" title={c.description}>{c.name} <span className="text-xs text-muted">({Math.round((c.weight / total) * 100)}%)</span></span>
                <span className="text-xs text-muted">AI: {aiS ?? "–"}</span>
              </div>
              <div className="flex gap-1 mt-1">
                {Array.from({ length: 10 }, (_, i) => i + 1).map((n) => (
                  <button key={n} disabled={blocked} onClick={() => setScores({ ...scores, [c.key]: n })}
                    className={`h-8 flex-1 rounded-md text-xs font-semibold border ${scores[c.key] === n ? "bg-brand-600 text-white border-brand-600" : "bg-white border-line hover:bg-slate-50"} ${aiS === n && scores[c.key] !== n ? "ring-1 ring-brand-200" : ""}`}>{n}</button>
                ))}
              </div>
              {diverge && <input className="input mt-1.5 !text-xs" placeholder={`Why do you differ from the AI (${aiS})? Optional but helps calibration`} value={reasons[c.key] || ""} onChange={(e) => setReasons({ ...reasons, [c.key]: e.target.value })} disabled={blocked} />}
            </div>
          );
        })}
        <div><label className="label">Recommendation</label>
          <div className="flex gap-2">
            {[["ACCEPT", "btn-success"], ["HOLD", "btn-ghost"], ["REJECT", "btn-danger"]].map(([r, cls]) => (
              <button key={r} disabled={blocked} onClick={() => setRec(r)} className={`${rec === r ? cls : "btn-ghost"} flex-1 justify-center`}>{r === "ACCEPT" ? (phase === 2 ? "Advance" : "Accept") : r === "HOLD" ? "Hold" : "Reject"}</button>
            ))}
          </div></div>
        <div><label className="label">Comments for the panel</label><textarea className="input" rows={4} value={comment} onChange={(e) => setComment(e.target.value)} disabled={blocked} /></div>
        <ErrorNote error={err} />
        {saved && <div className="text-sm text-emerald-700">{saved}</div>}
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" disabled={blocked} onClick={() => save(false)}>Save draft</button>
          <button className="btn-primary" disabled={blocked || filled.length < crits.length || !rec} onClick={() => save(true)}>Submit review</button>
        </div>
      </div>
      <div className="lg:col-span-2 space-y-4">
        <div className="card p-4">
          <div className="label">Panel reviews</div>
          {data?.others_hidden ? <p className="text-sm text-muted">Other reviewers' scores are hidden until you submit your own. This avoids anchoring.</p>
            : data?.others.length ? data.others.map((r) => (
              <div key={r.id} className="border-b border-line py-2 text-sm">
                <div className="flex justify-between"><b>{r.reviewer}</b><span className="flex gap-2 items-center"><span className="tabular-nums">{r.overall}</span><RecBadge rec={r.recommendation} /></span></div>
                {r.comment && <p className="text-slate-600 mt-1 whitespace-pre-wrap">{r.comment}</p>}
                {Object.entries(r.override_reasons || {}).map(([k, v]) => <p key={k} className="text-xs text-muted">↳ {k}: {v}</p>)}
              </div>)) : <p className="text-sm text-muted">No other submitted reviews yet.</p>}
        </div>
        <div className="card p-4">
          <div className="label">Discussion</div>
          <div className="space-y-2 max-h-80 overflow-auto">
            {comments.filter((c) => c.phase === phase).map((c) => <div key={c.id} className="text-sm"><b>{c.user}</b> <span className="text-xs text-muted">{fmtDate(c.created_at)}</span><p className="whitespace-pre-wrap">{c.body}</p></div>)}
          </div>
          {canReview(user) && <form className="flex gap-2 mt-2" onSubmit={async (e) => { e.preventDefault(); if (!newComment.trim()) return; await api.post(`/api/ideas/${d.id}/comments`, { body: newComment, phase }); setNewComment(""); load(); }}>
            <input className="input" placeholder="Add a note for the panel…" value={newComment} onChange={(e) => setNewComment(e.target.value)} /><button className="btn-ghost">Post</button></form>}
        </div>
      </div>
    </div>
  );
}

function FinalPanel({ d, onChange }: { d: Detail; onChange: () => void }) {
  const { user } = useAuth();
  const inPhase2 = ["SHORTLISTED", "AWAITING_FINAL", "FINAL_SUBMITTED", "AI_EVALUATED", "IN_FINAL_REVIEW", "WINNER", "FINALIST", "NOT_SELECTED"].includes(d.status);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const job = useJob(jobId, () => onChange());
  if (!inPhase2) return <div className="card p-5 text-muted">This idea is not in the final round. Shortlist it first.</div>;
  const p2 = d.attachments.filter((a) => a.phase === 2);
  async function evaluate() {
    setBusy(true); setErr(null);
    try { const r = await api.post<{ job_id: number }>("/api/pipeline/phase2", { idea_ids: [d.id] }); setJobId(r.job_id); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <div className="space-y-4">
      {canReview(user) && <FinalSubmissionForm d={d} onDone={onChange} />}
      <div className="card p-4">
        <div className="flex items-center justify-between"><div className="label">Final artifacts ({p2.length})</div>
          {canReview(user) && <button className="btn-primary" disabled={busy || !p2.length || (!!job && job.status !== "done" && job.status !== "failed")} onClick={evaluate} title="Runs every step; steps whose inputs did not change are reused">{busy ? "Starting…" : "Evaluate this submission"}</button>}</div>
        {job && job.status !== "done" && <JobProgress job={job} />}
        {p2.map((a) => <AttachmentRow key={a.id} a={a} ideaId={d.id} onOpen={() => {}} onChange={onChange} />)}
        {d.video_url && <p className="text-sm mt-2">Demo video: <a className="text-brand-700 underline" href={d.video_url} target="_blank" rel="noreferrer">{d.video_url}</a></p>}
        {d.repo_url && <p className="text-sm">Repository: <span className="font-mono text-xs">{d.repo_url}</span></p>}
        <ErrorNote error={err} />
      </div>
      {d.status !== "SHORTLISTED" && d.status !== "AWAITING_FINAL" && <Dossier key={d.p2_ai_score ?? 0} ideaId={d.id} crits={d.criteria["2"]} />}
      {d.status !== "SHORTLISTED" && d.status !== "AWAITING_FINAL" && <ReviewPanel d={d} phase={2} onSaved={onChange} />}
    </div>
  );
}

function FinalSubmissionForm({ d, onDone }: { d: Detail; onDone: () => void }) {
  const [video, setVideo] = useState(d.video_url || "");
  const [repo, setRepo] = useState(d.repo_url || "");
  const [files, setFiles] = useState<FileList | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState(["SHORTLISTED", "AWAITING_FINAL"].includes(d.status));
  if (!open) return <button className="btn-ghost" onClick={() => setOpen(true)}>Add / update final submission</button>;
  async function submit() {
    setBusy(true); setErr(null);
    const fd = new FormData(); fd.append("video_url", video); fd.append("repo_url", repo);
    Array.from(files || []).forEach((f) => fd.append("files", f));
    try { await api.post(`/api/ideas/${d.id}/final`, fd); setOpen(false); onDone(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <div className="card p-4 space-y-3">
      <div className="font-semibold">Final submission</div>
      <div className="grid md:grid-cols-2 gap-3">
        <div><label className="label">Demo video (URL or path)</label><input className="input" value={video} onChange={(e) => setVideo(e.target.value)} placeholder="https://… or /share/demo.mp4" /></div>
        <div><label className="label">Source code (git URL, zip URL or path)</label><input className="input" value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="https://github.com/org/repo.git" /></div>
      </div>
      <div><label className="label">Files: PPT/PDF deck, code .zip, video, transcript (.txt/.vtt)</label><input type="file" multiple onChange={(e) => setFiles(e.target.files)} className="text-sm" /></div>
      <ErrorNote error={err} />
      <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={() => setOpen(false)}>Cancel</button><button className="btn-primary" disabled={busy} onClick={submit}>{busy ? "Uploading…" : "Save submission"}</button></div>
    </div>
  );
}

function Timeline({ id }: { id: number }) {
  const [ev, setEv] = useState<{ type: string; at: string; actor: string; from?: string; to?: string; text: string }[]>([]);
  useEffect(() => { api.get<typeof ev>(`/api/ideas/${id}/timeline`).then(setEv).catch(() => {}); }, [id]);
  const icon: Record<string, string> = { transition: "➜", ai: "✦", review: "✓", comment: "💬", audit: "•", email: "✉" };
  return (
    <div className="card p-5">
      <ol className="relative border-l-2 border-line ml-2 space-y-4">
        {ev.map((e, i) => (
          <li key={i} className="ml-4">
            <span className="absolute -left-[9px] mt-0.5 flex h-4 w-4 items-center justify-center rounded-full bg-white border border-line text-[9px]">{icon[e.type]}</span>
            <div className="text-xs text-muted">{fmtDate(e.at)} · {e.actor}</div>
            {e.type === "transition" ? <div className="text-sm flex items-center gap-2 flex-wrap">{e.from && <StatusBadge status={e.from} />}→<StatusBadge status={e.to!} />{e.text && <span className="text-slate-600">{e.text}</span>}</div>
              : <div className="text-sm text-slate-700">{e.text}</div>}
          </li>
        ))}
      </ol>
    </div>
  );
}

function AskAI({ id }: { id: number }) {
  const [q, setQ] = useState("");
  const [log, setLog] = useState<{ q: string; a: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const suggestions = ["What evidence supports the impact numbers?", "What would it take to pilot this in 2 weeks?", "What are the biggest delivery risks?", "Which existing systems does this depend on?"];
  async function ask(question: string) {
    setBusy(true); setErr(null);
    try { const r = await api.post<{ answer: string }>(`/api/ideas/${id}/ask`, { question }); setLog([...log, { q: question, a: r.answer }]); setQ(""); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <div className="card p-5 space-y-3">
      <p className="text-sm text-muted">Answers are grounded only in this idea's form fields, documents and code profile.</p>
      <div className="flex gap-2 flex-wrap">{suggestions.map((s) => <button key={s} className="chip bg-slate-100 hover:bg-slate-200 px-2.5 py-1" onClick={() => ask(s)} disabled={busy}>{s}</button>)}</div>
      {log.map((l, i) => <div key={i} className="border-t border-line pt-3"><div className="font-medium text-sm">Q: {l.q}</div><Markdown>{l.a}</Markdown></div>)}
      <ErrorNote error={err} />
      <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (q.trim()) ask(q); }}>
        <input className="input" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask about this idea…" /><button className="btn-primary" disabled={busy}>{busy ? "Thinking…" : "Ask"}</button>
      </form>
    </div>
  );
}
