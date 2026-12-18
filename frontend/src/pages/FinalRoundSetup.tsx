import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { Link } from "react-router-dom";
import { ErrorNote, Markdown, fmtDate } from "../components/ui";
import { FORM_KIND_LABELS, FieldDialog, useFormFields, type FormFieldDef } from "../components/FormFields";

interface Cfg {
  portal_open: boolean; deadline: string; allow_late: boolean; title: string; guidelines_md: string;
  links: { label: string; url: string }[]; contact_email: string; portal_base_url: string;
  required: Record<string, boolean>; max_mb: Record<string, number>;
  lock_after_submit: boolean; confirm_email: boolean; require_email_code: boolean;
}
interface Spec { label: string; ext: string[]; hint: string }

/** ISO with offset -> value for <input type="datetime-local"> in the browser's timezone. */
function toLocalInput(iso: string) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
/** datetime-local value -> ISO with the browser's UTC offset. */
function fromLocalInput(v: string) {
  if (!v) return "";
  const d = new Date(v);
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? "+" : "-";
  const p = (n: number) => String(Math.floor(Math.abs(n))).padStart(2, "0");
  return `${v}:00${sign}${p(off / 60)}:${p(off % 60)}`;
}

/** Public address of this app including any sub-path, e.g. https://host/hackathon */
const APP_URL = window.location.origin + import.meta.env.BASE_URL.replace(/\/$/, "");

export default function FinalRoundSetup() {
  const [cfg, setCfg] = useState<Cfg | null>(null);
  const [specs, setSpecs] = useState<Record<string, Spec>>({});
  const [preview, setPreview] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [emailReady, setEmailReady] = useState(true);
  const load = useCallback(() => api.get<{ config: Cfg; artifacts: Record<string, Spec>; email_ready: boolean }>("/api/final-round/config")
    .then((r) => { setCfg(r.config); setSpecs(r.artifacts); setEmailReady(r.email_ready); }), []);
  useEffect(() => { load(); }, [load]);
  if (!cfg) return null;
  const set = (p: Partial<Cfg>) => setCfg({ ...cfg, ...p });
  async function save(extra: Partial<Cfg> = {}) {
    setErr(null); setMsg("");
    try { setCfg(await api.put<Cfg>("/api/final-round/config", { ...cfg, ...extra })); setMsg("Saved."); return true; } catch (e) { setErr((e as Error).message); return false; }
  }
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return (
    <div className="space-y-4">
      <div className={`card p-4 flex flex-wrap items-center justify-between gap-3 ${cfg.portal_open ? "border-emerald-300" : ""}`}>
        <div>
          <div className="font-semibold">Submission portal is {cfg.portal_open ? <span className="text-emerald-700">OPEN</span> : <span className="text-slate-500">CLOSED</span>}</div>
          <p className="text-xs text-muted">A team can upload only while the portal is open <b>and</b> its own link is activated (Final Round → Submissions){cfg.deadline ? ", until the deadline" : ""}. While closed, links show the guidelines but no uploads.</p>
        </div>
        <button className={cfg.portal_open ? "btn-danger" : "btn-success"} onClick={() => save({ portal_open: !cfg.portal_open })}>{cfg.portal_open ? "Close portal" : "Open portal"}</button>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Schedule & links</div>
        <div className="grid md:grid-cols-3 gap-3">
          <div><label className="label">Deadline ({tz})</label><input className="input" type="datetime-local" value={toLocalInput(cfg.deadline)} onChange={(e) => set({ deadline: fromLocalInput(e.target.value) })} />
            {cfg.deadline && <p className="text-xs text-muted mt-0.5">{fmtDate(cfg.deadline)} · <button className="underline" onClick={() => set({ deadline: "" })}>clear</button></p>}</div>
          <div className="pt-6"><label className="flex gap-2 text-sm"><input type="checkbox" checked={cfg.allow_late} onChange={(e) => set({ allow_late: e.target.checked })} /> Accept late submissions</label></div>
          <div><label className="label">Contact email shown to teams</label><input className="input" value={cfg.contact_email} onChange={(e) => set({ contact_email: e.target.value })} placeholder="hackathon@yourcompany.com" /></div>
        </div>
        <div><label className="label">Portal base URL (used to build links in emails)</label>
          <input className="input font-mono !text-xs" value={cfg.portal_base_url} onChange={(e) => set({ portal_base_url: e.target.value })} placeholder={APP_URL} />
          <p className="text-xs text-muted mt-0.5">The address teams reach this app at, e.g. https://hackathon-review.yourcompany.com. Links look like <code>{(cfg.portal_base_url || APP_URL).replace(/\/$/, "")}/submit/&lt;private-token&gt;</code>.
            {!cfg.portal_base_url && <> <button className="underline text-brand-700" onClick={() => set({ portal_base_url: APP_URL })}>Use {APP_URL}</button></>}
            {cfg.portal_base_url && import.meta.env.BASE_URL !== "/" && !cfg.portal_base_url.replace(/\/$/, "").endsWith(import.meta.env.BASE_URL.replace(/\/$/, "")) &&
              <span className="block text-amber-700">This app is served under {import.meta.env.BASE_URL}. The base URL should normally end with it, e.g. {APP_URL}</span>}</p></div>
      </div>

      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-center"><div className="font-semibold">Rules & guidelines</div>
          <div className="flex gap-1"><button className={`tab ${!preview ? "tab-active" : ""}`} onClick={() => setPreview(false)}>Edit</button><button className={`tab ${preview ? "tab-active" : ""}`} onClick={() => setPreview(true)}>Preview</button></div></div>
        <div><label className="label">Page title</label><input className="input" value={cfg.title} onChange={(e) => set({ title: e.target.value })} /></div>
        {preview ? <div className="border border-line rounded-lg p-4"><Markdown>{cfg.guidelines_md}</Markdown></div>
          : <textarea className="input font-mono !text-xs" rows={16} value={cfg.guidelines_md} onChange={(e) => set({ guidelines_md: e.target.value })} />}
        <p className="text-xs text-muted">Markdown. Shown on the submission page and included (as plain text) in the shortlist and submission-link emails via {"{{final_round_guide}}"}.</p>
        <div><div className="label">Useful links (rubric, templates, demo tips, office hours…)</div>
          {cfg.links.map((l, i) => (
            <div key={i} className="flex gap-2 mb-1.5">
              <input className="input w-1/3" value={l.label} placeholder="Label" onChange={(e) => set({ links: cfg.links.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)) })} />
              <input className="input flex-1 font-mono !text-xs" value={l.url} placeholder="https://…" onChange={(e) => set({ links: cfg.links.map((x, j) => (j === i ? { ...x, url: e.target.value } : x)) })} />
              <button className="btn-ghost" onClick={() => set({ links: cfg.links.filter((_, j) => j !== i) })}>✕</button>
            </div>))}
          <button className="btn-ghost" onClick={() => set({ links: [...cfg.links, { label: "", url: "" }] })}>+ Add link</button></div>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Artifacts</div>
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="py-1">Artifact</th><th>Accepted types</th><th>Required</th><th className="w-36">Max size (MB)</th></tr></thead>
          <tbody>{Object.entries(specs).map(([k, s]) => (
            <tr key={k} className="border-t border-line">
              <td className="py-2 font-medium">{s.label}</td><td className="text-xs text-muted">{s.ext.join(" ")}</td>
              <td><input type="checkbox" checked={!!cfg.required[k]} onChange={(e) => set({ required: { ...cfg.required, [k]: e.target.checked } })} /></td>
              <td><input className="input" type="number" min={1} max={k === "video" ? 100 : 2000} value={cfg.max_mb[k]} onChange={(e) => set({ max_mb: { ...cfg.max_mb, [k]: Number(e.target.value) } })} /></td>
            </tr>))}</tbody></table>
        <p className="text-xs text-muted">File contents are checked against the type (not just the extension). Archives are never unpacked on upload. Demo videos are capped at 100 MB.</p>
      </div>
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Protection &amp; confirmation</div>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.lock_after_submit} onChange={(e) => set({ lock_after_submit: e.target.checked })} />
          <span><b>Lock an entry when the team submits</b><br /><span className="text-xs text-muted">After Submit, files and details can't be changed (by the team or anyone else with the link). Unlock a team in Final Round → Submissions &amp; links.</span></span></label>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.confirm_email} onChange={(e) => set({ confirm_email: e.target.checked })} />
          <span><b>Email the team a confirmation when they submit</b><br /><span className="text-xs text-muted">Lists every file and link received, with the time. Sent straight away (not held in the Outbox) to the idea's email address.
            Edit the wording in <Link className="underline" to="/admin?tab=email">Admin → Email templates → Submission received</Link>.</span></span></label>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.require_email_code} onChange={(e) => set({ require_email_code: e.target.checked })} />
          <span><b>Require a 6-digit email code before changes</b><br /><span className="text-xs text-muted">Anyone with the link can read the guidelines, but uploading, removing, saving details or submitting needs a code emailed to the idea's address.
            Each code works for 10 minutes (5 tries); a confirmed browser stays confirmed for 12 hours. Makes a forwarded or leaked link useless on its own.</span></span></label>
        {(cfg.require_email_code || cfg.confirm_email) && !emailReady && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
          Email is not set up yet (Admin → Email → SMTP server). {cfg.require_email_code ? "Teams won't be able to get a code, so they can't upload." : "Confirmation emails will fail until it is."}</div>}
        <p className="text-xs text-muted">Always on: rate limits per team link and per address, blocking of addresses that try many invalid links, at most three uploads at once per team, and an activity log per link (Final Round → Submissions &amp; links → Activity).</p>
      </div>

      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <div className="flex justify-end"><button className="btn-primary" onClick={() => save()}>Save final round setup</button></div>

      <IdeaUpdatesSetup />
    </div>
  );
}

interface UpdCfg { open: boolean; deadline: string; fields: string[]; note_md: string; confirm_email?: boolean; hidden_fields?: string[] }
interface Candidate { key: string; label: string; kind: string; builtin: boolean; team: boolean }

/** The organisers' questions (yes/no, single or multiple choice, …) asked of every team that may update its idea. */
function UpdateQuestions() {
  const { fields, meta, reload } = useFormFields();
  const qs = fields.filter((f) => f.scope === "update");
  const [edit, setEdit] = useState<FormFieldDef | "new" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  async function run(fn: () => Promise<unknown>, note = "") {
    setErr(null); setMsg("");
    try { await fn(); await reload(); setMsg(note); } catch (e) { setErr((e as Error).message); }
  }
  const move = (i: number, d: -1 | 1) => {
    const ids = qs.map((q) => q.id as number); const j = i + d;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    run(() => api.put("/api/form/fields/order", { ids }));
  };
  if (!meta) return null;
  return (
    <div className="rounded-lg border border-line p-3 space-y-2">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div><div className="font-medium">Questions for teams</div>
          <p className="text-xs text-muted max-w-3xl">Asked of every team that may update, below their details (switched-on questions are always asked). Answers are saved on the idea: they appear as columns in Shortlisting and Final Round, on the idea page and in the Excel export,
            and emails can use them as <code>{"{{f_<key>}}"}</code>. They are not on the entry form and the AI does not read them.</p></div>
        <button className="btn-primary" onClick={() => setEdit("new")}>+ Add question</button>
      </div>
      {qs.length > 0 ? <table className="w-full text-sm"><tbody>{qs.map((q, i) => (
        <tr key={q.key} className={`border-t border-line align-top ${q.active ? "" : "opacity-55"}`}>
          <td className="py-1.5 w-16 whitespace-nowrap"><button className="btn-ghost !px-1.5 !py-0.5" disabled={i === 0} onClick={() => move(i, -1)} title="Move up">↑</button>
            <button className="btn-ghost !px-1.5 !py-0.5" disabled={i === qs.length - 1} onClick={() => move(i, 1)} title="Move down">↓</button></td>
          <td className="py-1.5 pr-3"><div className="font-medium">{q.label}{q.required && <span className="text-rose-600" title="Required"> *</span>}{!q.active && <span className="ml-1.5 chip bg-amber-100 text-amber-800">off</span>}</div>
            <div className="text-xs text-muted"><span className="font-mono">{`{{${q.data_key}}}`}</span>{q.options.length > 0 && <> · {q.options.join(" / ")}</>}</div></td>
          <td className="py-1.5 pr-3 whitespace-nowrap text-xs">{FORM_KIND_LABELS[q.kind] ?? q.kind}</td>
          <td className="py-1.5 pr-3 whitespace-nowrap text-xs text-muted tabular-nums">{q.filled ?? 0} answered</td>
          <td className="py-1.5 text-right whitespace-nowrap">
            <button className="btn-ghost !py-1" onClick={() => setEdit(q)}>Edit</button>
            <button className="btn-ghost !py-1" onClick={() => run(() => api.patch(`/api/form/fields/${q.id}`, { active: !q.active }), q.active ? `"${q.label}" is no longer asked; its answers are kept.` : `"${q.label}" is asked again.`)}>{q.active ? "Switch off" : "Switch on"}</button>
            {!q.filled && <button className="btn-ghost !py-1 !text-rose-700" onClick={() => run(() => api.del(`/api/form/fields/${q.id}`), `"${q.label}" deleted.`)}>Delete</button>}
          </td>
        </tr>))}</tbody></table>
        : <p className="text-sm text-muted">No questions yet. Add one to ask teams, e.g. "Will you attend the finale onsite?" (Yes / No) or "Which platforms does your solution run on?" (multiple choice).</p>}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      {edit && <FieldDialog scope="update" field={edit === "new" ? null : edit} meta={meta} onClose={() => setEdit(null)}
        onSaved={async (note) => { setEdit(null); await reload(); setMsg(note); }} />}
    </div>
  );
}

/** Idea updates: which fields teams may correct, and when. Saved separately from the final-round setup. */
function IdeaUpdatesSetup() {
  const [cfg, setCfg] = useState<UpdCfg | null>(null);
  const [cands, setCands] = useState<Candidate[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  useEffect(() => {
    api.get<{ config: UpdCfg; candidates: Candidate[] }>("/api/final-round/updates/config")
      .then((r) => { setCfg(r.config); setCands(r.candidates); }).catch(() => {});
  }, []);
  if (!cfg) return null;  // older server without idea updates
  const set = (p: Partial<UpdCfg>) => setCfg({ ...cfg, ...p });
  async function save(extra: Partial<UpdCfg> = {}) {
    setErr(null); setMsg("");
    try { setCfg(await api.put<UpdCfg>("/api/final-round/updates/config", { ...cfg, ...extra })); setMsg("Saved."); } catch (e) { setErr((e as Error).message); }
  }
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const toggle = (k: string, on: boolean) => set({ fields: on ? [...cfg.fields, k] : cfg.fields.filter((x) => x !== k) });
  const hidden = cfg.hidden_fields ?? [];
  const readOnly = cands.filter((c) => !cfg.fields.includes(c.key));
  const show = (k: string, on: boolean) => set({ hidden_fields: on ? hidden.filter((x) => x !== k) : [...hidden, k] });
  return (
    <div className={`card p-4 space-y-3 ${cfg.open ? "border-emerald-300" : ""}`}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="font-semibold">Idea updates are {cfg.open ? <span className="text-emerald-700">OPEN</span> : <span className="text-slate-500">CLOSED</span>}</div>
          <p className="text-xs text-muted">Teams of selected ideas can correct parts of their original submission, such as who is on the team, through their final-round link.
            A team can change the fields below only while updates are open <b>and</b> updates are allowed for their idea (Final Round → Submissions &amp; links){cfg.deadline ? ", until the deadline" : ""}.
            This is separate from final uploads: updates work even while the portal is closed.</p>
        </div>
        <button className={cfg.open ? "btn-danger" : "btn-success"} onClick={() => save({ open: !cfg.open })}>{cfg.open ? "Close updates" : "Open updates"}</button>
      </div>
      <div className="grid md:grid-cols-3 gap-3">
        <div><label className="label">Deadline ({tz})</label><input className="input" type="datetime-local" value={toLocalInput(cfg.deadline)} onChange={(e) => set({ deadline: fromLocalInput(e.target.value) })} />
          {cfg.deadline && <p className="text-xs text-muted mt-0.5">{fmtDate(cfg.deadline)} · <button className="underline" onClick={() => set({ deadline: "" })}>clear</button></p>}</div>
      </div>
      <div><div className="label">Fields teams can change</div>
        <div className="grid sm:grid-cols-2 md:grid-cols-3 gap-x-4 gap-y-1">{cands.map((c) => (
          <label key={c.key} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={cfg.fields.includes(c.key)} onChange={(e) => toggle(c.key, e.target.checked)} />
            <span>{c.label}</span>{c.team ? <span className="text-[11px] text-muted">team</span> : null}</label>))}</div>
        <p className="text-xs text-muted mt-1">Teams see their whole submission; only the ticked fields can be edited. Every change is kept in the idea's timeline with the value before and after.
          Changing a question the AI reads does not rescore the idea by itself. Email address and Project ID can never be changed by teams.</p></div>
      {cfg.hidden_fields !== undefined && <div><div className="flex items-center justify-between"><div className="label">Shown to teams under "As you submitted it"</div>
          <span className="text-xs space-x-2"><button className="text-brand-700 hover:underline" onClick={() => set({ hidden_fields: [] })}>all</button>
            <button className="text-brand-700 hover:underline" onClick={() => set({ hidden_fields: readOnly.map((c) => c.key) })}>none</button></span></div>
        <div className="grid sm:grid-cols-2 md:grid-cols-3 gap-x-4 gap-y-1">{readOnly.map((c) => (
          <label key={c.key} className="flex items-center gap-2 text-sm"><input type="checkbox" checked={!hidden.includes(c.key)} onChange={(e) => show(c.key, e.target.checked)} />
            <span>{c.label}</span></label>))}</div>
        <p className="text-xs text-muted mt-1">The parts of their submission teams can read but not change. Unticked ones are left out of the team's page (they stay on the idea for the panel). Fields teams can change are always shown, and empty fields never are.</p></div>}
      <UpdateQuestions />
      <div><label className="label">Message shown above the fields (Markdown)</label>
        <textarea className="input" rows={3} value={cfg.note_md} onChange={(e) => set({ note_md: e.target.value })} /></div>
      {cfg.confirm_email !== undefined && <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.confirm_email} onChange={(e) => set({ confirm_email: e.target.checked })} />
        <span><b>Email the team a confirmation when they save changes</b><br /><span className="text-xs text-muted">Lists each detail they changed with its new value and the time. Sent straight away (not held in the Outbox) to the idea's email address,
          once for every save that changes something. Edit the wording in <Link className="underline" to="/admin?tab=email">Admin → Email templates → Update received</Link>.</span></span></label>}
      <p className="text-xs text-muted">Email teams their link from Final Round → Submissions &amp; links → ✉ Email update links. Edit the wording in <Link className="underline" to="/admin?tab=email">Admin → Email templates → Idea update link</Link>.</p>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <div className="flex justify-end"><button className="btn-primary" onClick={() => save()}>Save idea updates</button></div>
    </div>
  );
}
