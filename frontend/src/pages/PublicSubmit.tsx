import { useCallback, useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { Markdown } from "../components/ui";
import { ThemedPage, usePublicTheme } from "../components/Theme";

interface UpdField { key: string; label: string; help: string; kind: string; options: string[]; required: boolean; limit: number; value: string; editable: boolean; question?: boolean }
interface Updates {
  enabled: boolean; can_edit: boolean; reason: string; deadline: string; deadline_passed: boolean; values_hidden: boolean;
  note_md: string; edited_at: string | null; fields: UpdField[];
}
interface Art { id: number; filename: string; size_bytes: number; uploaded_at: string; checks?: { level: string; message: string }[] }
interface View {
  idea: { project_id: string; title: string; team: string; submitter_first_name: string; status: string };
  can_upload: boolean; reason: string; title: string; guidelines_md: string; links: { label: string; url: string }[];
  contact_email: string; deadline: string; deadline_passed: boolean; allow_late: boolean;
  required: Record<string, boolean>; max_mb: Record<string, number>;
  artifacts_spec: Record<string, { label: string; ext: string[]; hint: string }>;
  artifacts: Record<string, Art | null>; repo_url: string; video_url: string; notes: string; submitted_at: string | null;
  locked: boolean; lock_after_submit: boolean; confirm_email: boolean;
  code_required: boolean; verified: boolean; email_hint: string; code_minutes: number; confirmation_to?: string;
  preview?: { link_exists: boolean; link_active: boolean; visits: number; code_required?: boolean;
    updates?: { allowed: boolean; open: boolean; can_edit: boolean; reason: string; fields: number } };
  updates: Updates | null; changed?: string[];
}

const REASONS: Record<string, string> = {
  portal_closed: "Final submissions are not open yet. You can read the guidelines now; uploads will be enabled when the panel opens the final round.",
  link_inactive: "Your team's submission link hasn't been activated yet. You can read the guidelines now; uploads will be enabled when the panel activates your link.",
  deadline_passed: "The submission deadline has passed. Uploads are closed.",
  closed_decided: "Submissions are closed for this idea.",
  submitted_locked: "Your entry has been submitted and is locked, so nothing can be changed by mistake. If you need to change something, contact the organisers.",
};
const ORDER = ["source", "doc", "video"];

const fmtSize = (n: number) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);
function fmtWhen(iso: string) {
  const s = /[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z";  // naive timestamps are UTC
  try { return new Date(s).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }); } catch { return iso; }
}

class HttpError extends Error { constructor(msg: string, public status: number) { super(msg); } }
const SESSION_HEADER = "X-Submit-Session";

/** The pass a browser gets after entering the emailed code (kept per link; storage may be unavailable). */
function sessionStore(token: string) {
  const key = `hrs_submit:${token.slice(0, 16)}`;
  return {
    get: () => { try { return localStorage.getItem(key) || ""; } catch { return ""; } },
    set: (v: string) => { try { if (v) localStorage.setItem(key, v); else localStorage.removeItem(key); } catch { /* private window */ } },
  };
}

async function call<T>(method: string, url: string, body?: unknown, session = ""): Promise<T> {
  const headers: Record<string, string> = body ? { "Content-Type": "application/json" } : {};
  if (session) headers[SESSION_HEADER] = session;
  const res = await fetch(url, { method, headers, body: body ? JSON.stringify(body) : undefined });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw new HttpError(typeof j.detail === "string" ? j.detail : `Request failed (${res.status})`, res.status);
  return j as T;
}

function uploadWithProgress(url: string, file: File, onProgress: (p: number) => void, session: string): Promise<View> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const fd = new FormData();
    fd.append("file", file);
    xhr.open("POST", url);
    if (session) xhr.setRequestHeader(SESSION_HEADER, session);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100)); };
    xhr.onload = () => {
      let j: { detail?: string } = {};
      try { j = JSON.parse(xhr.responseText); } catch { /* not json */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(j as unknown as View);
      else reject(new HttpError(typeof j.detail === "string" ? j.detail : xhr.status === 413 ? "File is too large" : `Upload failed (${xhr.status})`, xhr.status));
    };
    xhr.onerror = () => reject(new Error("Network error during upload. Check your connection and try again."));
    xhr.send(fd);
  });
}

/** Team-facing page. With `preview`, an admin sees exactly what the team sees, with every action disabled. */
export default function PublicSubmit({ preview = false }: { preview?: boolean }) {
  const { token = "", id = "" } = useParams();
  const base = `${import.meta.env.BASE_URL.replace(/\/$/, "")}/api/public/submission/${encodeURIComponent(token)}`;
  const [v, setV] = useState<View | null>(null);
  const [notFound, setNotFound] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [details, setDetails] = useState({ repo_url: "", video_url: "", notes: "" });
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [tab, setTab] = useState<Tab | null>(() => {
    const h = window.location.hash.slice(1);
    return h === "idea" || h === "final" || h === "guide" ? h : null;
  });
  useEffect(() => {  // follow #idea / #final / #guide when the address changes (links in emails, back button)
    const on = () => { const h = window.location.hash.slice(1); if (h === "idea" || h === "final" || h === "guide") setTab(h); };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const store = useMemo(() => sessionStore(token), [token]);
  const [session, setSessionState] = useState(store.get);
  const setSession = (v: string) => { store.set(v); setSessionState(v); };

  const load = useCallback(async () => {
    try {
      const r = preview ? await api.get<View>(`/api/final-round/preview/${id}`) : await call<View>("GET", base, undefined, store.get());
      setV(r); setDetails({ repo_url: r.repo_url, video_url: r.video_url, notes: r.notes });
    } catch (e) { setNotFound((e as Error).message); }
  }, [base, preview, id, store]);
  useEffect(() => { load(); document.title = preview ? "Preview: final submission" : "Final submission"; }, [load, preview]);

  if (notFound) return <Shell><div className="card p-8 text-center"><h1 className="text-lg font-semibold">Link not valid</h1><p className="text-sm text-muted mt-2">{notFound}</p></div></Shell>;
  if (!v) return <Shell><p className="text-muted p-6">Loading…</p></Shell>;

  const canEdit = !!v.updates?.can_edit;
  const needCode = !preview && (v.can_upload || canEdit) && v.code_required && !v.verified;
  const locked = preview || !v.can_upload || needCode;
  const editLocked = preview || !canEdit || needCode;
  const required = ORDER.filter((k) => v.required[k]);
  const done = required.filter((k) => v.artifacts[k] || (k === "source" && v.repo_url) || (k === "video" && v.video_url));
  const ready = done.length === required.length;
  const u = v.updates;
  const toAnswer = u && !u.values_hidden ? u.fields.filter((f) => f.question && f.required && !f.value.trim()).length : 0;
  const ideaBadge: Badge | null = !u ? null : u.can_edit ? (u.edited_at && !toAnswer ? { label: "Updated ✓", tone: "ok" } : { label: "Action needed", tone: "warn" })
    : { label: u.edited_at ? "Updated ✓" : "Closed", tone: u.edited_at ? "ok" : "muted" };
  const finalBadge: Badge = v.submitted_at ? { label: "Submitted ✓", tone: "ok" }
    : v.can_upload ? { label: `${done.length}/${required.length} ready`, tone: "warn" }
    : { label: v.reason === "deadline_passed" ? "Closed" : "Opens later", tone: "muted" };
  const tabs: { key: Tab; label: string; short: string; badge?: Badge | null }[] = [
    ...(u ? [{ key: "idea" as Tab, label: "Your idea", short: "Idea", badge: ideaBadge }] : []),
    { key: "final", label: "Final submission", short: "Final", badge: finalBadge },
    { key: "guide", label: "Guidelines", short: "Guide" },
  ];
  // open on what needs attention: an idea to review, then uploads that are open
  const suggested: Tab = u?.can_edit && !u.edited_at ? "idea" : v.can_upload && !v.submitted_at ? "final" : u ? "idea" : "final";
  const active: Tab = tab && tabs.some((t) => t.key === tab) ? tab : suggested;
  const go = (t: Tab) => {
    setTab(t);
    try { history.replaceState(null, "", `#${t}`); } catch { /* ignore */ }
    document.getElementById("team-tabs")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  /** A 401 means the emailed-code pass is missing or no longer valid: forget it and ask for a code again. */
  function fail(e: unknown) {
    if (e instanceof HttpError && e.status === 401) { setSession(""); load(); }
    setErr((e as Error).message);
  }
  async function saveDetails() {
    setErr(null); setMsg("");
    try { setV(await call<View>("POST", `${base}/details`, details, session)); setMsg("Saved."); } catch (e) { fail(e); }
  }
  async function submit() {
    setBusy(true); setErr(null); setMsg(""); setConfirming(false);
    try {
      await call<View>("POST", `${base}/details`, details, session);
      const r = await call<View>("POST", `${base}/submit`, undefined, session);
      setV(r);
      setMsg((r.locked ? "Your final submission has been received and is now locked." : "Your final submission has been received. You can still replace files until the deadline.")
        + (r.confirmation_to ? ` A confirmation email is on its way to ${r.confirmation_to}.` : ""));
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { fail(e); } finally { setBusy(false); }
  }
  const editableCount = u ? u.fields.filter((f) => f.editable && !f.question).length : 0;
  const questionCount = u ? u.fields.filter((f) => f.question).length : 0;

  return (
    <Shell>
      {preview && v.preview && <PreviewBanner v={v} />}
      <div className="card p-6">
        <div className="text-xs text-muted font-mono">{v.idea.project_id}{v.idea.team ? ` · ${v.idea.team}` : ""}</div>
        <h1 className="text-xl font-semibold mt-1">{v.idea.title}</h1>
        <p className="text-sm opacity-80 mt-1">Hi {v.idea.submitter_first_name || "there"}! Everything for your team is on this page. No login is needed.{v.code_required ? " To make changes you'll enter a code we email to your team." : ""} Keep this link private.</p>
        <div className="label mt-5">What to do now</div>
        <div className={`grid gap-3 ${u ? "sm:grid-cols-2" : ""}`}>
          {u && <TaskTile icon="✎" title="Review your idea" badge={ideaBadge!} attention={u.can_edit && (!u.edited_at || toAnswer > 0)}
            text={u.can_edit ? `${editableCount ? `Check what you submitted and update ${editableCount === 1 ? "1 detail" : `up to ${editableCount} details`}, such as your team.` : "Check what you submitted."}${questionCount ? ` Answer ${questionCount === 1 ? "a question" : `${questionCount} questions`} from the organisers.` : ""}${toAnswer ? ` ${toAnswer === 1 ? "1 question needs" : `${toAnswer} questions need`} an answer.` : ""}` : UPDATE_REASONS[u.reason] || "Updates are closed."}
            due={u.can_edit ? u.deadline : ""} dueLabel="Update by"
            action={{ label: u.can_edit ? (u.edited_at ? "Review again" : "Review & update") : "View your idea", onClick: () => go("idea") }} />}
          <TaskTile icon="⇪" title={v.title} badge={finalBadge} attention={v.can_upload && !v.submitted_at}
            text={v.submitted_at ? `Received ${fmtWhen(v.submitted_at)}.${v.locked ? " Your entry is locked." : ""}`
              : v.can_upload ? `Upload your ${required.map((k) => v.artifacts_spec[k].label.toLowerCase()).join(", ")}.` : SHORT_REASONS[v.reason] || "Not open right now."}
            due={!v.submitted_at && (v.can_upload || v.reason === "portal_closed" || v.reason === "link_inactive") ? v.deadline : ""} dueLabel="Due"
            action={{ label: v.submitted_at ? "View submission" : v.can_upload ? "Upload files" : "See what you'll need", onClick: () => go("final") }} />
        </div>
        {msg && <div className="mt-4 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{msg}</div>}
      </div>

      {needCode && <CodeCard v={v} base={base} onVerified={(s) => { setSession(s); setErr(null); setMsg(v.can_upload ? "Thanks, you can now upload and submit from this browser." : "Thanks, you can now update your idea from this browser."); load(); }} />}

      <div id="team-tabs" role="tablist" aria-label="Sections" className="card p-1.5 flex gap-1 sticky top-2 z-20 scroll-mt-2">
        {tabs.map((t) => (
          <button key={t.key} role="tab" aria-selected={active === t.key} onClick={() => go(t.key)}
            className={`pub-tab flex-1 min-w-0 whitespace-nowrap flex items-center justify-center gap-1.5 sm:gap-2 rounded-lg px-2 sm:px-4 py-2.5 text-sm font-semibold transition ${active === t.key ? "pub-tab-active bg-brand-600 text-white shadow-sm" : "text-slate-600 hover:bg-slate-100"}`}>
            <span className="sm:hidden">{t.short}</span><span className="hidden sm:inline">{t.label}</span>
            {t.badge && <span className="hidden sm:inline-flex"><BadgeChip b={t.badge} onDark={active === t.key} /></span>}
            {t.badge && t.badge.tone !== "muted" && <span title={t.badge.label} className={`sm:hidden w-2 h-2 rounded-full ${t.badge.tone === "warn" ? "bg-amber-400" : "bg-emerald-400"}`} />}
          </button>))}
      </div>

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{err}</div>}

      {active === "idea" && u && <IdeaCard u={u} base={base} session={session} disabled={editLocked} preview={preview} onSaved={(r) => { setV(r); setErr(null); }} onError={fail} />}

      {active === "guide" && <div className="card p-6"><Guidelines v={v} /></div>}

      {active === "final" && <>
        {!v.can_upload && !v.submitted_at && !preview && (
          <div className="card p-4 flex flex-wrap items-center justify-between gap-3 border-amber-200 bg-amber-50/60">
            <div className="text-sm text-amber-900"><b>{finalBadge.label}.</b> {REASONS[v.reason] || "Uploads are closed."}</div>
            <button className="btn-ghost" onClick={() => go("guide")}>Read the guidelines</button>
          </div>)}
        <div className="grid md:grid-cols-3 gap-4">
          {ORDER.map((k) => <UploadCard key={k} kind={k} v={v} base={base} session={session} disabled={locked} onDone={(r) => { setV(r); setErr(null); }} onError={fail} />)}
        </div>
        <div className="card p-6 space-y-3">
          <div className="font-semibold">Optional details</div>
          <div className="grid md:grid-cols-2 gap-3">
            <div><label className="label">Repository link</label><input className="input" disabled={locked} value={details.repo_url} onChange={(e) => setDetails({ ...details, repo_url: e.target.value })} placeholder="https://github.com/org/repo (in addition to, or instead of, the zip)" /></div>
            <div><label className="label">Video link (if over the size limit)</label><input className="input" disabled={locked} value={details.video_url} onChange={(e) => setDetails({ ...details, video_url: e.target.value })} placeholder="https://…" /></div>
          </div>
          <div><label className="label">Notes for the panel</label><textarea className="input" rows={3} disabled={locked} value={details.notes} onChange={(e) => setDetails({ ...details, notes: e.target.value })} placeholder="How to run it, test accounts, what to look at first…" /></div>
          <div className="flex justify-end"><button className="btn-ghost" disabled={locked} onClick={saveDetails}>Save details</button></div>
        </div>
        <div className="card p-6 flex flex-wrap items-center justify-between gap-3">
          <div className="text-sm">{ready ? "All required items are ready." : `Still needed: ${required.filter((k) => !done.includes(k)).map((k) => v.artifacts_spec[k].label).join(", ")}`}
            {v.submitted_at && !v.locked && <div className="text-xs text-muted">Already submitted. Submitting again records your latest files.</div>}
            {v.lock_after_submit && !v.locked && <div className="text-xs text-amber-800">Submitting locks your entry: after that, files can only be changed by the organisers.</div>}</div>
          {confirming ? <div className="flex items-center gap-2"><span className="text-sm">Submit and lock your entry?</span>
              <button className="btn-ghost" onClick={() => setConfirming(false)}>Cancel</button>
              <button className="btn-primary" disabled={busy} onClick={submit}>{busy ? "Submitting…" : "Yes, submit"}</button></div>
            : <button className="btn-primary !px-5 !py-2" disabled={locked || !ready || busy} onClick={() => (v.lock_after_submit ? setConfirming(true) : submit())}>
              {busy ? "Submitting…" : v.submitted_at ? "Re-submit" : "Submit final entry"}</button>}
        </div>
      </>}
    </Shell>
  );
}

type Tab = "idea" | "final" | "guide";
interface Badge { label: string; tone: "ok" | "warn" | "muted" }
const TONE: Record<Badge["tone"], string> = { ok: "bg-emerald-100 text-emerald-800", warn: "bg-amber-100 text-amber-900", muted: "bg-slate-100 text-slate-600" };
const SHORT_REASONS: Record<string, string> = {
  portal_closed: "Opens when the panel starts the final round. You can see what you'll need now.",
  link_inactive: "Opens when the panel activates your team's link.", deadline_passed: "The deadline has passed.",
  closed_decided: "Closed for this idea.", submitted_locked: "Submitted and locked.",
};

function BadgeChip({ b, onDark = false }: { b: Badge; onDark?: boolean }) {
  return <span className={`chip whitespace-nowrap ${onDark ? "bg-white/20 text-white" : TONE[b.tone]}`}>{b.label}</span>;
}

/** "5 days left", "18 hours left"; urgent in the last two days. */
function timeLeft(iso: string): { text: string; urgent: boolean } | null {
  const s = /[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z";
  const ms = new Date(s).getTime() - Date.now();
  if (isNaN(ms)) return null;
  if (ms <= 0) return { text: "closed", urgent: true };
  const h = ms / 36e5;
  if (h < 1) return { text: "less than an hour left", urgent: true };
  if (h < 24) return { text: `${Math.floor(h)} hour${Math.floor(h) === 1 ? "" : "s"} left`, urgent: true };
  const d = Math.floor(h / 24);
  return { text: `${d} day${d === 1 ? "" : "s"} left`, urgent: h < 48 };
}

function TaskTile({ icon, title, badge, text, due, dueLabel, action, attention }: {
  icon: string; title: string; badge: Badge; text: string; due: string; dueLabel: string; attention: boolean;
  action: { label: string; onClick: () => void };
}) {
  const left = due ? timeLeft(due) : null;
  return (
    <div className={`task-tile rounded-xl border p-4 flex flex-col gap-2 ${attention ? "task-tile-attention border-brand-300 bg-brand-50/50 ring-1 ring-brand-200" : "border-line bg-white/60"}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 font-semibold"><span className="task-icon w-8 h-8 rounded-lg bg-brand-100 text-brand-700 flex items-center justify-center text-base">{icon}</span>{title}</div>
        <BadgeChip b={badge} />
      </div>
      <p className="text-sm opacity-80 flex-1">{text}</p>
      {due && <div className={`text-xs font-medium ${left?.urgent ? "text-rose-700" : "opacity-70"}`}>{dueLabel} {fmtWhen(due)}{left ? ` · ${left.text}` : ""}</div>}
      <div><button className={`${attention ? "btn-primary" : "btn-ghost"} !px-4`} onClick={action.onClick}>{action.label} →</button></div>
    </div>
  );
}

const UPDATE_REASONS: Record<string, string> = {
  closed: "Updates to your idea are closed.", deadline_passed: "The deadline for updating your idea has passed.",
  no_fields: "There is nothing to update right now.", closed_decided: "Updates are closed for this idea.",
};

/** The team's original submission, with the fields the organisers opened for changes editable. */
function IdeaCard({ u, base, session, disabled, preview, onSaved, onError }: { u: Updates; base: string; session: string; disabled: boolean; preview: boolean; onSaved: (v: View) => void; onError: (e: unknown) => void }) {
  const initial = useMemo(() => Object.fromEntries(u.fields.map((f) => [f.key, f.value])), [u]);
  const [vals, setVals] = useState<Record<string, string>>(initial);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState("");
  useEffect(() => setVals(initial), [initial]);
  const editable = u.fields.filter((f) => f.editable);
  const dirty = editable.filter((f) => (vals[f.key] ?? "").trim() !== f.value.trim());
  async function save() {
    setBusy(true); setSaved("");
    try {
      const r = await call<View>("POST", `${base}/idea`, { values: Object.fromEntries(dirty.map((f) => [f.key, vals[f.key] ?? ""])) }, session);
      onSaved(r);
      setSaved(r.changed?.length ? `Saved: ${r.changed.join(", ")}.` + (r.confirmation_to ? ` A confirmation email is on its way to ${r.confirmation_to}.` : "")
        : "No changes to save.");
    } catch (e) { onError(e); } finally { setBusy(false); }
  }
  const put = (k: string, v: string) => { setVals((x) => ({ ...x, [k]: v })); setSaved(""); };
  const input = (f: UpdField) => {
    const p = { className: "input", disabled, value: vals[f.key] ?? "", maxLength: f.limit,
      onChange: (e: { target: { value: string } }) => put(f.key, e.target.value) };
    const cur = vals[f.key] ?? "";
    const pill = (on: boolean) => `flex items-center gap-2 rounded-lg border px-3 py-2 text-sm cursor-pointer ${on ? "border-brand-500 bg-brand-50 text-brand-800" : "border-line bg-white hover:bg-slate-50"} ${disabled ? "opacity-60 cursor-not-allowed" : ""}`;
    if (f.kind === "yesno" || (f.kind === "choice" && f.question)) {
      const opts = f.kind === "yesno" ? ["Yes", "No"] : f.options;
      return <div className="flex flex-wrap gap-2" role="radiogroup" aria-label={f.label}>{opts.map((o) => (
        <label key={o} className={pill(cur === o)}><input type="radio" name={f.key} disabled={disabled} checked={cur === o} onChange={() => put(f.key, o)} />{o}</label>))}</div>;
    }
    if (f.kind === "multichoice") {
      const picked = new Set(cur.split(";").map((x) => x.trim()).filter(Boolean));
      const flip = (o: string) => { const n = new Set(picked); if (n.has(o)) n.delete(o); else n.add(o); put(f.key, f.options.filter((x) => n.has(x)).join("; ")); };
      return <div className="flex flex-wrap gap-2" aria-label={f.label}>{f.options.map((o) => (
        <label key={o} className={pill(picked.has(o))}><input type="checkbox" disabled={disabled} checked={picked.has(o)} onChange={() => flip(o)} />{o}</label>))}
        <span className="w-full text-xs text-muted">Tick all that apply.</span></div>;
    }
    if (f.kind === "longtext") return <textarea {...p} rows={Math.min(10, Math.max(3, (vals[f.key] ?? "").split("\n").length + 1))} />;
    if (f.kind === "choice") return <select {...p}><option value="">—</option>{f.options.map((o) => <option key={o}>{o}</option>)}</select>;
    if (f.kind === "date") return <input {...p} type="date" />;
    if (f.kind === "number") return <input {...p} inputMode="decimal" />;
    return <input {...p} type={f.kind === "link" ? "url" : "text"} placeholder={f.kind === "link" ? "https://…" : ""} />;
  };
  const canChange = (f: UpdField) => f.editable && u.can_edit;
  const changeable = u.fields.filter((f) => canChange(f) && !f.question);
  const questions = u.fields.filter((f) => f.question && u.can_edit);
  const asSubmitted = u.fields.filter((f) => !canChange(f) && !f.question);
  const unanswered = questions.filter((f) => f.required && !(vals[f.key] ?? "").trim());
  const field = (f: UpdField) => (
    <div key={f.key}>
      <div className="label">{f.label}{f.required ? <span className="text-rose-600"> *</span> : null}</div>
      {input(f)}{f.help && <p className="text-xs text-muted mt-0.5">{f.help}</p>}
    </div>);
  return (
    <div className="space-y-4">
      <div className="card p-6 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="font-semibold text-lg">{changeable.length || questions.length ? "Update your details" : "Your idea"}</div>
          <div className="flex flex-wrap gap-2 text-sm">
            {u.deadline && u.can_edit && <span className={`chip px-3 py-1 ${u.deadline_passed ? "bg-rose-100 text-rose-800" : "bg-brand-50 text-brand-700"}`}>Update by {fmtWhen(u.deadline)}</span>}
            {u.edited_at && <span className="chip px-3 py-1 bg-emerald-100 text-emerald-800">Last updated {fmtWhen(u.edited_at)}</span>}
          </div>
        </div>
        {u.note_md && u.can_edit && <Markdown>{u.note_md}</Markdown>}
        {!u.can_edit && !preview && <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">{UPDATE_REASONS[u.reason] || "Updates are closed."}</div>}
        {u.values_hidden ? (u.can_edit && <p className="text-sm text-muted">Enter the code we email you (above) to see and update your idea's details.</p>)
          : changeable.length > 0 && <div className="space-y-4">{changeable.map(field)}</div>}
        {saved && !dirty.length && <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm text-emerald-800">✓ {saved}</div>}
      </div>

      {!u.values_hidden && questions.length > 0 && (
        <div className="card p-6 space-y-5">
          <div><div className="font-semibold">Questions from the organisers</div>
            <p className="text-xs text-muted">Questions marked <span className="text-rose-600">*</span> must be answered before you can save. You can change your answers until updates close.</p></div>
          {questions.map((f) => (
            <div key={f.key} className="space-y-1.5">
              <div className="text-sm font-medium">{f.label}{f.required ? <span className="text-rose-600"> *</span> : null}</div>
              {f.help && <p className="text-xs text-muted -mt-1">{f.help}</p>}
              {input(f)}
            </div>))}
        </div>)}

      {!u.values_hidden && asSubmitted.length > 0 && (
        <div className="card p-6 space-y-4">
          <div><div className="font-semibold">As you submitted it</div>
            <p className="text-xs text-muted">{changeable.length ? "These can't be changed now. Contact the organisers if something here is wrong." : "Your idea as the panel sees it."}</p></div>
          <div className="grid gap-4">{asSubmitted.map((f) => (
            <div key={f.key} className="rounded-lg bg-slate-50/70 border border-line px-4 py-3">
              <div className="label !mb-1">{f.label}</div>
              <div className="text-sm whitespace-pre-wrap text-slate-700">{f.value || <span className="text-muted">—</span>}</div>
            </div>))}</div>
        </div>)}

      {u.can_edit && (changeable.length > 0 || questions.length > 0) && dirty.length > 0 && (
        <div className="sticky bottom-3 z-20">
          <div className="card px-4 py-3 flex flex-wrap items-center justify-between gap-3 shadow-lg ring-1 ring-brand-200">
            <span className="text-sm font-medium">{dirty.length} unsaved change{dirty.length === 1 ? "" : "s"}: {dirty.map((f) => f.label).join(", ")}
              {unanswered.length > 0 && <span className="block text-xs text-rose-700 font-normal">Still to answer: {unanswered.map((f) => f.label).join(", ")}</span>}</span>
            <span className="flex gap-2">
              <button className="btn-ghost" disabled={busy} onClick={() => { setVals(initial); setSaved(""); }}>Discard</button>
              <button className="btn-primary !px-5" disabled={disabled || busy || unanswered.length > 0} onClick={save}>{busy ? "Saving…" : "Save changes"}</button>
            </span>
          </div>
        </div>)}
    </div>
  );
}

function Guidelines({ v }: { v: View }) {
  return <>
    <Markdown>{v.guidelines_md}</Markdown>
    {v.links.length > 0 && <div className="mt-4"><div className="label">Useful links</div>
      <ul className="space-y-1 text-sm">{v.links.map((l) => <li key={l.url}><a className="text-brand-700 underline" href={l.url} target="_blank" rel="noreferrer noopener">{l.label}</a></li>)}</ul></div>}
    {v.contact_email && <p className="text-sm text-muted mt-4">Questions? <a className="underline" href={`mailto:${v.contact_email}`}>{v.contact_email}</a></p>}
  </>;
}

function PreviewBanner({ v }: { v: View }) {
  const p = v.preview!;
  const why = v.can_upload ? "Uploads are OPEN for this team right now." : REASONS[v.reason] || "Uploads are closed.";
  return (
    <div className="rounded-lg border-2 border-dashed border-brand-500 bg-brand-50 px-4 py-3 text-sm space-y-1">
      <div className="font-semibold text-brand-700">Admin preview: this is what team {v.idea.project_id} sees. Buttons are disabled here.</div>
      <div className={v.can_upload ? "text-emerald-700" : "text-amber-800"}><b>For the team:</b> {why}</div>
      {p.updates && <div className={p.updates.can_edit ? "text-emerald-700" : "text-amber-800"}><b>Idea updates:</b>{" "}
        {p.updates.can_edit ? `OPEN for this team (${p.updates.fields} field${p.updates.fields === 1 ? "" : "s"} can be changed).`
          : !p.updates.allowed ? "not allowed for this team, so the page has no \"Your idea\" tab. Select the team in Final Round → Submissions & links and click ✎ Allow idea updates."
          : !p.updates.open ? "allowed for this team, but updates are closed. Click Open updates in Admin → Final Round → Idea updates."
          : p.updates.reason === "deadline_passed" ? "the update deadline has passed (Admin → Final Round → Idea updates)."
          : p.updates.reason === "no_fields" ? "no fields are chosen yet (Admin → Final Round → Idea updates → Fields teams can change)."
          : "closed for this idea."}</div>}
      {p.code_required && <div className="text-xs text-muted">Email codes are on: the team sees their idea's details after entering the emailed code; you see them here straight away.</div>}
      <div className="text-xs text-muted">Link {p.link_exists ? (p.link_active ? "active" : "created, not activated") : "not created yet (Copy link creates it)"} · team visits: {p.visits}.
        {" "}Open the portal in Admin → Final round and activate links in Final Round → Submissions &amp; links.</div>
    </div>
  );
}

function UploadCard({ kind, v, base, session, disabled, onDone, onError }: { kind: string; v: View; base: string; session: string; disabled: boolean; onDone: (v: View) => void; onError: (e: unknown) => void }) {
  const spec = v.artifacts_spec[kind];
  const cur = v.artifacts[kind];
  const [pct, setPct] = useState<number | null>(null);
  const [drag, setDrag] = useState(false);
  async function send(file: File) {
    const ext = file.name.toLowerCase().endsWith(".tar.gz") ? ".tar.gz" : "." + (file.name.split(".").pop() || "").toLowerCase();
    if (!spec.ext.includes(ext)) { onError(new Error(`${spec.label}: allowed types are ${spec.ext.join(", ")}`)); return; }
    if (file.size > v.max_mb[kind] * 1024 * 1024) { onError(new Error(`${spec.label} is ${(file.size / 1e6).toFixed(1)} MB; the limit is ${v.max_mb[kind]} MB`)); return; }
    setPct(0);
    try { onDone(await uploadWithProgress(`${base}/upload/${kind}`, file, setPct, session)); } catch (e) { onError(e); } finally { setPct(null); }
  }
  async function remove() {
    try { onDone(await call<View>("DELETE", `${base}/files/${kind}`, undefined, session)); } catch (e) { onError(e); }
  }
  return (
    <div className={`card p-4 flex flex-col ${drag ? "ring-2 ring-brand-500" : ""}`}
      onDragOver={(e) => { e.preventDefault(); if (!disabled) setDrag(true); }} onDragLeave={() => setDrag(false)}
      onDrop={(e) => { e.preventDefault(); setDrag(false); if (!disabled && e.dataTransfer.files[0]) send(e.dataTransfer.files[0]); }}>
      <div className="flex items-center justify-between"><div className="font-semibold">{spec.label}</div>
        {v.required[kind] ? <span className="chip bg-slate-100 text-slate-700">required</span> : <span className="chip bg-slate-50 text-muted">optional</span>}</div>
      <p className="text-xs text-muted mt-1">{spec.hint}</p>
      <p className="text-xs text-muted">{spec.ext.join(" · ")} · max {v.max_mb[kind]} MB</p>
      <div className="flex-1 mt-3">
        {cur ? <div className="rounded-lg bg-emerald-50 border border-emerald-200 p-2 text-sm"><div className="font-medium truncate" title={cur.filename}>✓ {cur.filename}</div>
          <div className="text-xs text-muted">{fmtSize(cur.size_bytes)} · {fmtWhen(cur.uploaded_at)}</div>
          {cur.checks?.filter((c) => c.level !== "info").map((c, k) => <div key={k} className={`text-xs mt-1 ${c.level === "error" ? "text-rose-700" : "text-amber-700"}`}>{c.level === "error" ? "✕" : "!"} {c.message}</div>)}</div>
          : <div className="rounded-lg border-2 border-dashed border-line p-3 text-center text-xs text-muted">{disabled ? "Uploads closed" : "Drop a file here"}</div>}
      </div>
      {pct !== null && <div className="mt-2"><div className="h-2 rounded-full bg-slate-100 overflow-hidden"><div className="h-full bg-brand-500 transition-all" style={{ width: `${pct}%` }} /></div><div className="text-xs text-muted mt-0.5">Uploading… {pct}%</div></div>}
      <div className="flex gap-2 mt-3">
        <label className={`btn-ghost flex-1 justify-center ${disabled || pct !== null ? "opacity-50 pointer-events-none" : "cursor-pointer"}`}>
          {cur ? "Replace" : "Choose file"}
          <input type="file" className="hidden" accept={spec.ext.join(",")} disabled={disabled || pct !== null} onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) send(f); }} />
        </label>
        {cur && !disabled && <button className="btn-ghost" title="Remove" onClick={remove}>🗑</button>}
      </div>
    </div>
  );
}

/** Ask for the 6-digit code emailed to the team's address before any change. */
function CodeCard({ v, base, onVerified }: { v: View; base: string; onVerified: (session: string) => void }) {
  const [sentTo, setSentTo] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function send() {
    setBusy(true); setErr(null);
    try { const r = await call<{ sent_to: string }>("POST", `${base}/code`); setSentTo(r.sent_to); setCode(""); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function verify() {
    setBusy(true); setErr(null);
    try { const r = await call<{ session: string }>("POST", `${base}/code/verify`, { code }); onVerified(r.session); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <div className="card p-6 space-y-3 border-brand-300">
      <div className="font-semibold">Confirm it's your team</div>
      <p className="text-sm text-slate-600">To upload, change or submit, enter the 6-digit code we email to <b>{v.email_hint || "your team's address"}</b>.
        A code works for {v.code_minutes} minutes; after that this browser stays confirmed for the day.</p>
      {!sentTo ? <button className="btn-primary" disabled={busy} onClick={send}>{busy ? "Sending…" : "Email me a code"}</button> : (
        <div className="space-y-2">
          <div className="text-sm text-emerald-700">Code sent to {sentTo}. Check your inbox (and spam folder).</div>
          <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); verify(); }}>
            <input className="input !w-40 font-mono text-lg tracking-[0.3em] text-center" inputMode="numeric" autoComplete="one-time-code" maxLength={6}
              placeholder="000000" value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} autoFocus />
            <button className="btn-primary" disabled={busy || code.length !== 6}>{busy ? "Checking…" : "Confirm"}</button>
            <button type="button" className="text-sm text-brand-700 underline" disabled={busy} onClick={send}>Send a new code</button>
          </form>
        </div>)}
      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-sm text-rose-800">{err}</div>}
    </div>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  const theme = usePublicTheme();
  useEffect(() => { if (theme?.name) document.title = theme.name; }, [theme]);
  return <ThemedPage theme={theme} title="AI Hackathon · Final submission">{children}</ThemedPage>;
}
