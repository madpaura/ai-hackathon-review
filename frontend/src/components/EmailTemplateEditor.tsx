import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { ErrorNote } from "./ui";
import { MarkdownToolbar, applyEdit } from "./MarkdownToolbar";

export interface PlaceholderGroup { group: string; internal: boolean; items: { key: string; label: string }[] }
interface Preview {
  from: string; to_email: string; cc: string; subject: string; body: string; html: string; text: string;
  idea: { id: number; project_id: string; title: string };
  unknown: string[]; empty: string[]; internal: string[]; cc_skipped: string[];
}
interface IdeaPick { id: number; project_id: string; title: string; decision: string }
export type Tpl = { subject: string; body: string; cc?: string; name?: string; custom?: boolean };
type Field = "subject" | "body" | "cc";

/** Template editor: every idea field can be inserted, and the result is previewed live for a chosen idea. */
export function EmailTemplateEditor({ events, eventLabel, catalog }: {
  events: string[]; eventLabel: Record<string, string>; catalog: PlaceholderGroup[];
}) {
  const [templates, setTemplates] = useState<Record<string, Tpl>>({});
  const [saved, setSaved] = useState<Record<string, Tpl>>({});
  const [event, setEvent] = useState("SHORTLISTED");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const subjectRef = useRef<HTMLInputElement>(null);
  const bodyRef = useRef<HTMLTextAreaElement>(null);
  const ccRef = useRef<HTMLInputElement>(null);
  const lastFocus = useRef<Field>("body");

  useEffect(() => { api.get<Record<string, Tpl>>("/api/email/templates").then((t) => { setTemplates(t); setSaved(t); }); }, []);
  const tpl = templates[event] || { subject: "", body: "", cc: "" };
  const dirty = Object.keys(templates).filter((e) => templates[e].subject !== saved[e]?.subject
    || templates[e].body !== saved[e]?.body || (templates[e].cc || "") !== (saved[e]?.cc || "")
    || (templates[e].name || "") !== (saved[e]?.name || ""));
  const setTpl = (t: Tpl) => setTemplates((all) => ({ ...all, [event]: t }));
  const customs = Object.keys(templates).filter((k) => templates[k].custom);
  const label = (k: string) => templates[k]?.custom ? (templates[k].name || "Custom email") : (eventLabel[k] || k);
  const pick = (k: string) => { setEvent(k); setConfirmDelete(false); };

  async function createCustom() {
    setErr(null); setMsg("");
    try {
      const r = await api.post<{ key: string; templates: Record<string, Tpl> }>("/api/email/templates/custom",
        { name: `Custom email ${customs.length + 1}` });
      setTemplates((all) => ({ ...all, [r.key]: r.templates[r.key] })); setSaved((all) => ({ ...all, [r.key]: r.templates[r.key] }));
      pick(r.key);
      setMsg("New custom email created. Name it, write it, then save. Send it from Final Round > Submissions & links.");
    } catch (e) { setErr((e as Error).message); }
  }
  async function deleteCustom() {
    setErr(null); setMsg("");
    try {
      await api.post(`/api/email/templates/${event}/delete`);
      const name = label(event);
      const drop = (all: Record<string, Tpl>) => { const n = { ...all }; delete n[event]; return n; };
      setTemplates(drop); setSaved(drop); pick("SHORTLISTED");
      setMsg(`Deleted "${name}". Emails already queued from it keep their text.`);
    } catch (e) { setErr((e as Error).message); }
  }

  function insert(key: string) {
    const token = `{{${key}}}`;
    const field = lastFocus.current;
    const el = field === "subject" ? subjectRef.current : field === "cc" ? ccRef.current : bodyRef.current;
    applyEdit(el, tpl[field] || "", (v) => setTpl({ ...tpl, [field]: v }),
      (v, s, e) => ({ value: v.slice(0, s) + token + v.slice(e), start: s + token.length, end: s + token.length }));
  }
  function addCc(key: string) {
    const cur = (tpl.cc || "").trim().replace(/[,;]\s*$/, "");
    setTpl({ ...tpl, cc: (cur ? `${cur}, ` : "") + `{{${key}}}` });
  }

  async function save() {
    setErr(null); setMsg("");
    try {
      const t = await api.put<Record<string, Tpl>>("/api/email/templates", templates);
      setTemplates(t); setSaved(t);
      setMsg("Templates saved. New emails use them; already-queued emails keep their text.");
    } catch (e) { setErr((e as Error).message); }
  }
  async function reset() {
    setErr(null); setMsg("");
    const t = await api.post<Record<string, Tpl>>(`/api/email/templates/${event}/reset`);
    setTemplates((all) => ({ ...all, [event]: t[event] })); setSaved((all) => ({ ...all, [event]: t[event] }));
    setMsg(`${label(event)} template reset to the default.`);
  }

  return (
    <div className="card p-4 space-y-3">
      <div className="flex flex-wrap gap-2 justify-between items-center">
        <div className="font-semibold">Email templates</div>
        <div className="flex flex-wrap gap-1">{events.map((e) => (
          <button key={e} className={`tab ${event === e ? "tab-active" : ""}`} onClick={() => pick(e)}>
            {label(e)}{dirty.includes(e) && <span className="text-amber-600" title="Unsaved changes"> •</span>}
          </button>))}</div>
      </div>
      <div className="flex flex-wrap gap-1 items-center border-t border-slate-100 pt-2">
        <span className="text-xs text-muted mr-1" title="Emails you write yourself and send to final-round participants">Custom emails:</span>
        {customs.map((k) => (
          <button key={k} className={`tab ${event === k ? "tab-active" : ""}`} onClick={() => pick(k)}>
            {label(k)}{dirty.includes(k) && <span className="text-amber-600" title="Unsaved changes"> •</span>}
          </button>))}
        {!customs.length && <span className="text-xs text-muted">none yet</span>}
        <button className="btn-ghost !text-xs" onClick={createCustom}>+ New custom email</button>
      </div>
      <div className="grid lg:grid-cols-2 gap-4 items-start">
        <div className="space-y-3 min-w-0">
          {tpl.custom && <div><label className="label">Name (only you see it)</label>
            <input className="input" value={tpl.name || ""} maxLength={120} placeholder="e.g. Demo day schedule"
              onChange={(e) => setTpl({ ...tpl, name: e.target.value })} />
            <div className="text-xs text-muted mt-1">Send it from Final Round &gt; Submissions &amp; links &gt; ✉ Custom email.</div></div>}
          <div><label className="label">Subject</label>
            <input ref={subjectRef} className="input" value={tpl.subject} onFocus={() => { lastFocus.current = "subject"; }}
              onChange={(e) => setTpl({ ...tpl, subject: e.target.value })} /></div>
          <CcField inputRef={ccRef} value={tpl.cc || ""} catalog={catalog} onFocus={() => { lastFocus.current = "cc"; }}
            onChange={(cc) => setTpl({ ...tpl, cc })} onPick={addCc} />
          <div className="space-y-1"><label className="label !mb-0">Body (Markdown: bold, headings, lists, links, tables…)</label>
            <MarkdownToolbar target={bodyRef} value={tpl.body} onChange={(body) => { lastFocus.current = "body"; setTpl({ ...tpl, body }); }} />
            <textarea ref={bodyRef} className="input font-mono !text-xs" rows={16} value={tpl.body} onFocus={() => { lastFocus.current = "body"; }}
              onChange={(e) => setTpl({ ...tpl, body: e.target.value })} /></div>
          <FieldPicker catalog={catalog} onPick={insert} />
        </div>
        <PreviewPane event={event} tpl={tpl} />
      </div>
      <div className="flex flex-wrap justify-end items-center gap-2">
        {dirty.length > 0 && <span className="text-xs text-amber-700 mr-auto">Unsaved changes: {dirty.map(label).join(", ")}</span>}
        {tpl.custom
          ? (confirmDelete
            ? <><span className="text-xs text-rose-700">Delete "{label(event)}"? Queued emails keep their text.</span>
              <button className="btn-ghost" onClick={() => setConfirmDelete(false)}>Keep</button>
              <button className="btn-ghost !text-rose-700" onClick={deleteCustom}>Delete</button></>
            : <button className="btn-ghost !text-rose-700" onClick={() => setConfirmDelete(true)}>Delete this custom email</button>)
          : <button className="btn-ghost" onClick={reset}>Reset to default</button>}
        <button className="btn-primary" disabled={!dirty.length} onClick={save}>Save templates</button>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
    </div>
  );
}

function FieldPicker({ catalog, onPick }: { catalog: PlaceholderGroup[]; onPick: (key: string) => void }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({ Email: true, Submission: true });
  const needle = q.trim().toLowerCase();
  const groups = useMemo(() => catalog.map((g) => ({
    ...g, items: needle ? g.items.filter((i) => i.key.toLowerCase().includes(needle) || i.label.toLowerCase().includes(needle)) : g.items,
  })).filter((g) => g.items.length), [catalog, needle]);
  const total = catalog.reduce((n, g) => n + g.items.length, 0);
  return (
    <div className="border border-slate-200 rounded-lg">
      <div className="flex flex-wrap items-center gap-2 px-3 py-2 border-b border-slate-200 bg-slate-50 rounded-t-lg">
        <span className="text-sm font-medium">Insert a field</span>
        <span className="text-xs text-muted">{total} available · click to insert at the cursor</span>
        <input className="input !py-1 !text-xs w-full sm:w-48 sm:ml-auto" placeholder="Search fields…" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="max-h-80 overflow-auto divide-y divide-slate-100">
        {groups.map((g) => {
          const shown = !!needle || !!open[g.group];
          return (
            <div key={g.group}>
              <button className="w-full flex items-center gap-2 px-3 py-1.5 text-left text-xs font-semibold text-slate-600 hover:bg-slate-50"
                onClick={() => setOpen({ ...open, [g.group]: !open[g.group] })}>
                <span className="w-3">{shown ? "▾" : "▸"}</span>{g.group}<span className="font-normal text-muted">({g.items.length})</span>
                {g.internal && <span className="ml-auto font-normal text-[11px] rounded bg-amber-50 text-amber-800 px-1.5" title="Written for the panel. Check before sending it to submitters.">panel data</span>}
              </button>
              {shown && <div className="px-3 pb-2 grid sm:grid-cols-2 gap-x-3 gap-y-0.5">
                {g.items.map((i) => (
                  <button key={i.key} className="text-left rounded px-1.5 py-0.5 hover:bg-indigo-50 min-w-0" title={`Insert {{${i.key}}}`} onClick={() => onPick(i.key)}>
                    <code className="text-[11px] text-indigo-700 break-all">{`{{${i.key}}}`}</code>
                    <span className="block text-[11px] text-muted truncate">{i.label}</span>
                  </button>))}
              </div>}
            </div>);
        })}
        {!groups.length && <div className="px-3 py-3 text-xs text-muted">No field matches “{q}”.</div>}
      </div>
    </div>
  );
}

export function PreviewPane({ event, tpl }: { event: string; tpl: Tpl }) {
  const [ideaId, setIdeaId] = useState<number | null>(null);
  const [q, setQ] = useState("");
  const [options, setOptions] = useState<IdeaPick[]>([]);
  const [pv, setPv] = useState<Preview | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [view, setView] = useState<"html" | "text">("html");
  const seq = useRef(0);

  useEffect(() => {
    const t = setTimeout(() => {
      api.get<IdeaPick[]>(`/api/email/preview-ideas?event=${encodeURIComponent(event)}&q=${encodeURIComponent(q)}`).then(setOptions).catch(() => setOptions([]));
    }, 250);
    return () => clearTimeout(t);
  }, [event, q]);

  useEffect(() => {
    const n = ++seq.current;
    const t = setTimeout(() => {
      api.post<Preview>("/api/email/preview", { event, idea_id: ideaId, subject: tpl.subject, body: tpl.body, cc: tpl.cc || "" })
        .then((r) => { if (n === seq.current) { setPv(r); setErr(null); } })
        .catch((e) => { if (n === seq.current) { setPv(null); setErr((e as Error).message); } });
    }, 400);
    return () => clearTimeout(t);
  }, [event, ideaId, tpl.subject, tpl.body, tpl.cc]);

  const inList = pv && options.some((o) => o.id === pv.idea.id);
  return (
    <div className="space-y-2 min-w-0 lg:sticky lg:top-4">
      <div className="flex flex-wrap items-end gap-2">
        <div className="flex-1 min-w-[12rem]"><label className="label">Preview with idea</label>
          <div className="flex gap-1">
            <input className="input !text-xs w-28 shrink-0" placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} />
            <select className="input !text-xs min-w-0" value={pv?.idea.id ?? ""} onChange={(e) => setIdeaId(e.target.value ? Number(e.target.value) : null)}>
              {pv && !inList && <option value={pv.idea.id}>{pv.idea.project_id} · {pv.idea.title}</option>}
              {options.map((o) => <option key={o.id} value={o.id}>{o.project_id} · {o.title}{o.decision ? ` (${o.decision.replaceAll("_", " ").toLowerCase()})` : ""}</option>)}
            </select>
          </div></div>
        <div className="flex gap-1">
          <button className={`tab ${view === "html" ? "tab-active" : ""}`} title="How most mail apps show it" onClick={() => setView("html")}>Formatted</button>
          <button className={`tab ${view === "text" ? "tab-active" : ""}`} title="Sent alongside, for mail apps that show text only" onClick={() => setView("text")}>Plain text</button>
        </div>
      </div>
      <ErrorNote error={err} />
      {pv && <>
        <div className="border border-slate-200 rounded-lg overflow-hidden bg-white">
          <div className="px-3 py-2 bg-slate-50 border-b border-slate-200 text-xs space-y-0.5">
            <div><span className="text-muted w-14 inline-block">From</span>{pv.from || <span className="text-amber-700">From address not set (SMTP server above)</span>}</div>
            <div><span className="text-muted w-14 inline-block">To</span>{pv.to_email || <span className="text-amber-700">no address for this idea</span>}</div>
            {pv.cc && <div><span className="text-muted w-14 inline-block">CC</span>{pv.cc}</div>}
            <div className="pt-1 text-sm font-semibold break-words"><span className="text-muted font-normal text-xs w-14 inline-block">Subject</span>{pv.subject}</div>
          </div>
          {view === "text"
            ? <pre className="px-3 py-3 text-[13px] leading-relaxed whitespace-pre-wrap break-words font-sans max-h-[32rem] overflow-auto">{pv.text}</pre>
            : <EmailFrame html={pv.html} />}
        </div>
        <div className="text-xs space-y-1">
          {pv.cc_skipped.length > 0 && <div className="text-amber-800">Not added to CC (no email address found): {pv.cc_skipped.map((k) => <code key={k} className="bg-amber-50 rounded px-1 mr-1">{k}</code>)}</div>}
          {pv.unknown.length > 0 && <div className="text-rose-700">Not a known field, sent as typed: {pv.unknown.map((k) => <code key={k} className="bg-rose-50 rounded px-1 mr-1">{`{{${k}}}`}</code>)}</div>}
          {pv.internal.length > 0 && <div className="text-amber-800">Uses panel data the submitter will see: {pv.internal.map((k) => <code key={k} className="bg-amber-50 rounded px-1 mr-1">{`{{${k}}}`}</code>)}</div>}
          {pv.empty.length > 0 && <div className="text-muted">Empty for this idea: {pv.empty.map((k) => <code key={k} className="bg-slate-100 rounded px-1 mr-1">{`{{${k}}}`}</code>)}</div>}
          <div className="text-muted">Preview only: nothing is saved or sent, and no submission link is created.</div>
        </div>
      </>}
    </div>
  );
}

/** The email's HTML part, isolated from the portal's styles and scripts. */
export function EmailFrame({ html, className = "h-[32rem]" }: { html: string; className?: string }) {
  const doc = `<!doctype html><html><head><meta charset="utf-8"><base target="_blank"></head><body style="margin:12px;background:#fff">${html}</body></html>`;
  return <iframe title="Email preview" sandbox="allow-popups allow-popups-to-escape-sandbox" className={`w-full bg-white ${className}`} srcDoc={doc} />;
}

const ADDRESS_HINT = /email|mail|member|manager|lead|owner|contact|mentor|sponsor|employee_id/i;

/** This template's CC: typed addresses and fields, e.g. "office@x.com, {{col_manager_email}}". */
function CcField({ inputRef, value, catalog, onChange, onFocus, onPick }: {
  inputRef: React.RefObject<HTMLInputElement | null>; value: string; catalog: PlaceholderGroup[];
  onChange: (v: string) => void; onFocus: () => void; onPick: (key: string) => void;
}) {
  const suggested = catalog.flatMap((g) => g.items).filter((i) => ADDRESS_HINT.test(i.key) || ADDRESS_HINT.test(i.label));
  return (
    <div><label className="label">CC for this email</label>
      <div className="flex gap-1">
        <input ref={inputRef} className="input min-w-0" value={value} onFocus={onFocus} onChange={(e) => onChange(e.target.value)}
          placeholder="e.g. office@company.com, {{team_members}}" />
        <select className="input !w-40 shrink-0 !text-xs" value="" title="Add a field to CC"
          onChange={(e) => { if (e.target.value) onPick(e.target.value); }}>
          <option value="">+ CC from field…</option>
          {suggested.length > 0 && <optgroup label="Likely addresses">
            {suggested.map((i) => <option key={`s-${i.key}`} value={i.key}>{i.label}</option>)}</optgroup>}
          {catalog.map((g) => <optgroup key={g.group} label={g.group}>
            {g.items.map((i) => <option key={i.key} value={i.key}>{i.label}</option>)}</optgroup>)}
        </select>
      </div>
      <div className="text-xs text-muted mt-1">
        Type addresses, pick fields, or both, separated by commas. A field can hold emails, or names and IDs that the
        address pattern turns into emails. Added on top of "Always CC" in the settings above.
      </div>
    </div>
  );
}
