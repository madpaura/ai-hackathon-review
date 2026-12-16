import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import AIModels from "./AIModels";
import Backups from "./Backups";
import FinalRoundSetup from "./FinalRoundSetup";
import { ThemeBuilder } from "../components/ThemeBuilder";
import { api } from "../api";
import { useAuth } from "../auth";
import { EmailTemplateEditor, type PlaceholderGroup } from "../components/EmailTemplateEditor";
import { JobLog } from "../components/JobLog";
import { ErrorNote, JobProgress, Modal, fmtDate } from "../components/ui";
import type { Job, User } from "../types";
import { FormFieldsEditor } from "../components/FormFields";

const ADMIN_TABS = ["ai models", "extraction", "entry form", "final round", "settings", "email", "theme", "users", "jobs", "backups"] as const;
type AdminTab = (typeof ADMIN_TABS)[number];

export default function Admin() {
  const [sp, setSp] = useSearchParams();
  const raw = (sp.get("tab") || "").replaceAll("-", " ");
  const tab = (ADMIN_TABS as readonly string[]).includes(raw) ? (raw as AdminTab) : "ai models";
  return (
    <div className="p-5 space-y-4 max-w-[1200px]">
      <h1 className="text-xl font-semibold">Admin</h1>
      <div className="border-b border-line flex gap-1">{ADMIN_TABS.map((t) => <button key={t} className={`tab capitalize ${tab === t ? "tab-active" : ""}`} onClick={() => setSp({ tab: t.replaceAll(" ", "-") })}>{t === "ai models" ? "AI models" : t}</button>)}</div>
      {tab === "ai models" && <AIModels />}
      {tab === "entry form" && <FormFieldsEditor />}
      {tab === "theme" && <ThemeBuilder eventLabel={EVENT_LABEL} />}
      {tab === "final round" && <FinalRoundSetup />}
      {tab === "settings" && <><Settings /><GithubSettings /></>}{tab === "extraction" && <ExtractionSettings />}{tab === "email" && <EmailSettings />}{tab === "users" && <Users />}{tab === "jobs" && <Jobs />}{tab === "backups" && <Backups />}
    </div>
  );
}

interface BackendStatus { ok: boolean; detail: string; label: string; in_chain: boolean }
interface TestResult { ok: boolean; error?: string; extractor?: string; notes?: string[]; chars?: number; markdown?: string; image_count?: number; images?: { location: string; source: string; width: number; height: number; skip: string }[] }

function ExtractionSettings() {
  const [v, setV] = useState<SettingsValues>({});
  const [status, setStatus] = useState<{ backends: Record<string, BackendStatus>; custom_http_auth_set: boolean } | null>(null);
  const [token, setToken] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [testing, setTesting] = useState(false);
  const loadStatus = useCallback(() => { api.get<typeof status>("/api/extraction/status").then(setStatus); }, []);
  useEffect(() => {
    api.get<{ values: SettingsValues }>("/api/settings").then((r) => setV(r.values));
    loadStatus();
  }, [loadStatus]);
  if (!status || !v.extractor_chain) return null;
  const chain = (v.extractor_chain as unknown as string[]) || [];
  const all = Object.keys(status.backends);
  const ordered = [...chain, ...all.filter((b) => !chain.includes(b))];
  const set = (k: string, val: unknown) => setV({ ...v, [k]: val as never });
  const setChain = (c: string[]) => set("extractor_chain", c);
  const move = (b: string, dir: -1 | 1) => { const i = chain.indexOf(b); const j = i + dir; if (i < 0 || j < 0 || j >= chain.length) return; const c = [...chain]; [c[i], c[j]] = [c[j], c[i]]; setChain(c); };
  async function save() {
    setErr(null); setMsg("");
    const keys = ["extractor_chain", "docling_ocr", "docling_serve_url", "mineru_command", "custom_command", "custom_extensions", "custom_http_url",
      "extract_timeout", "render_scanned_pages", "image_mode", "image_min_px", "image_max_per_doc"];
    const body: Record<string, unknown> = Object.fromEntries(keys.map((k) => [k, v[k]]));
    if (token) body.custom_http_auth = token;
    try { setV(await api.put("/api/settings", body)); setToken(""); setMsg("Saved. New uploads use these settings; use Admin → Jobs → Force full re-process to re-extract existing documents."); loadStatus(); }
    catch (e) { setErr((e as Error).message); }
  }
  async function tryFile(f: File) {
    setTesting(true); setTest(null);
    const fd = new FormData(); fd.append("file", f);
    try { setTest(await api.post<TestResult>("/api/extraction/test", fd)); } catch (e) { setTest({ ok: false, error: (e as Error).message }); } finally { setTesting(false); }
  }
  const field = (k: string, label: string, ph = "", hint = "") => (
    <div><label className="label">{label}</label><input className="input font-mono !text-xs" value={String(v[k] ?? "")} placeholder={ph} onChange={(e) => set(k, e.target.value)} />{hint && <p className="text-xs text-muted mt-0.5">{hint}</p>}</div>
  );
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-center"><div><div className="font-semibold">Extraction backends</div>
          <p className="text-xs text-muted">Each document is tried with the ticked backends in this order. A backend that is not installed, not configured, doesn't support the file type, or fails, hands over to the next one. Built-in is always the final fallback.</p></div>
          <button className="btn-ghost" onClick={loadStatus}>Re-check</button></div>
        <table className="w-full text-sm"><tbody>
          {ordered.map((b) => { const st = status.backends[b]; const on = chain.includes(b); return (
            <tr key={b} className="border-t border-line">
              <td className="py-2 w-8"><input type="checkbox" checked={on} onChange={(e) => setChain(e.target.checked ? [...chain, b] : chain.filter((x) => x !== b))} /></td>
              <td className="py-2 w-10 text-muted tabular-nums">{on ? chain.indexOf(b) + 1 : ""}</td>
              <td className="py-2"><b className="font-mono text-xs">{b}</b> <span className="text-muted">· {st.label}</span></td>
              <td className="py-2"><span className={`chip ${st.ok ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{st.ok ? "available" : "unavailable"}</span> <span className="text-xs text-muted">{st.detail}</span></td>
              <td className="py-2 w-20 text-right">{on && <><button className="btn-ghost !px-2" onClick={() => move(b, -1)}>↑</button><button className="btn-ghost !px-2 ml-1" onClick={() => move(b, 1)}>↓</button></>}</td>
            </tr>); })}
        </tbody></table>
        <div className="grid md:grid-cols-2 gap-3 pt-2">
          <label className="flex gap-2 items-center text-sm"><input type="checkbox" checked={!!v.docling_ocr} onChange={(e) => set("docling_ocr", e.target.checked)} /> Docling OCR (scanned pages, text inside images)</label>
          <label className="flex gap-2 items-center text-sm"><input type="checkbox" checked={!!v.render_scanned_pages} onChange={(e) => set("render_scanned_pages", e.target.checked)} /> Built-in: send pages without a text layer to the vision model</label>
          {field("docling_serve_url", "docling-serve URL", "http://docling-serve:5001", "Run: docker run -p 5001:5001 quay.io/docling-project/docling-serve")}
          {field("mineru_command", "MinerU command", "mineru -p {input} -o {output_dir} -b pipeline", "Needs MinerU installed on the server (pip install -U 'mineru[core]'). The markdown and images it writes are picked up.")}
          {field("custom_command", "Custom command", "marker_single {input} --output_dir {output_dir}", "Any tool that writes .md (+ images) into {output_dir}, or prints markdown. Runs without a shell.")}
          {field("custom_extensions", "File types for custom backends", ".pdf,.docx,.pptx")}
          {field("custom_http_url", "Custom HTTP service URL", "https://parser.internal/parse", "POST multipart 'file'. Returns markdown, or JSON with a markdown field and optional images [{name, data(base64)}].")}
          <div><label className="label">HTTP service Authorization header {status.custom_http_auth_set && <span className="normal-case text-emerald-700">· saved</span>}</label>
            <input className="input" type="password" value={token} placeholder={status.custom_http_auth_set ? "•••••• (unchanged)" : "Bearer …"} onChange={(e) => setToken(e.target.value)} autoComplete="new-password" />
            <p className="text-xs text-muted mt-0.5">Stored encrypted.</p></div>
          <div><label className="label">Timeout per document (s)</label><input className="input" type="number" value={Number(v.extract_timeout ?? 600)} onChange={(e) => set("extract_timeout", Number(e.target.value))} /></div>
        </div>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Image understanding</div>
        <p className="text-xs text-muted">Diagrams, charts, screenshots, photos and scanned pages inside documents are sent to a vision model. It explains what each image shows and why it is there, reads its text and numbers, and judges whether it is evidence. The explanation is inserted where the image appears, so the wiki and the scorer use it. Icons, logos, blank and repeated images are skipped.</p>
        <div className="grid md:grid-cols-5 gap-3">
          <div><label className="label">Mode</label><select className="input" value={String(v.image_mode ?? "vision")} onChange={(e) => set("image_mode", e.target.value)}><option value="vision">Explain images</option><option value="off">Off (text only)</option></select></div>
          <div className="md:col-span-2 text-xs text-muted pt-5">Which vision model (connection and model) is set in <a className="text-brand-700 underline" href={`${import.meta.env.BASE_URL.replace(/\/$/, "")}/admin?tab=ai-models`}>Admin → AI models</a>.</div>
          <div><label className="label">Min image size (px)</label><input className="input" type="number" value={Number(v.image_min_px ?? 80)} onChange={(e) => set("image_min_px", Number(e.target.value))} /></div>
          <div><label className="label">Max images per document</label><input className="input" type="number" value={Number(v.image_max_per_doc ?? 25)} onChange={(e) => set("image_max_per_doc", Number(e.target.value))} /></div>
        </div>
        <p className="text-xs text-muted">The prompt used for images (<code>image_describe</code>) can be edited in Prompt Studio.</p>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <div className="flex justify-end"><button className="btn-primary" onClick={save}>Save extraction settings</button></div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Try a file</div>
        <p className="text-xs text-muted">Runs the saved chain on a sample document and shows which backend handled it, the markdown and the images found. Images are not sent to the vision model here.</p>
        <input type="file" className="text-sm" onChange={(e) => e.target.files?.[0] && tryFile(e.target.files[0])} />
        {testing && <p className="text-sm text-muted">Extracting… (Docling can take a minute on the first run while it loads models)</p>}
        {test && !test.ok && <ErrorNote error={test.error || "failed"} />}
        {test?.ok && (
          <div className="space-y-2 text-sm">
            <div>Handled by <b className="font-mono">{test.extractor}</b> · {test.chars?.toLocaleString()} chars · {test.image_count} images ({test.images?.filter((i) => !i.skip).length} to analyse)</div>
            {test.notes && test.notes.length > 0 && <ul className="text-xs text-muted list-disc pl-5">{test.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}
            {test.images && test.images.length > 0 && <div className="text-xs grid md:grid-cols-3 gap-1">{test.images.map((im, i) => <div key={i} className={im.skip ? "text-muted" : ""}>#{i} {im.location} · {im.width}×{im.height}{im.source === "page_render" ? " · scanned page" : ""}{im.skip ? ` · skip: ${im.skip}` : " · ✓"}</div>)}</div>}
            <pre className="bg-slate-50 border border-line rounded p-2 text-xs max-h-96 overflow-auto whitespace-pre-wrap">{test.markdown}</pre>
          </div>
        )}
      </div>
    </div>
  );
}

interface EmailCfg {
  enabled: boolean; auto_send: boolean; events: string[]; host: string; port: number; security: string; username: string;
  password_set: boolean; from_email: string; from_name: string; reply_to: string; cc: string; cc_team_members: boolean;
  address_pattern: string; include_reason: boolean; hackathon_name: string; final_deadline: string; app_url: string; timeout: number;
}
const EVENT_LABEL: Record<string, string> = { FINAL_INVITE: "Submission link", UPDATE_INVITE: "Idea update link", UPDATE_RECEIVED: "Update received", SUBMISSION_RECEIVED: "Submission received", SHORTLISTED: "Shortlisted", REJECTED: "Rejected", ON_HOLD: "On hold", WINNER: "Winner", FINALIST: "Finalist", NOT_SELECTED: "Not selected (final)" };

function EmailSettings() {
  const [cfg, setCfg] = useState<EmailCfg | null>(null);
  const [events, setEvents] = useState<string[]>([]);
  const [catalog, setCatalog] = useState<PlaceholderGroup[]>([]);
  const [password, setPassword] = useState("");
  const [testTo, setTestTo] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.get<{ config: EmailCfg; events: string[]; catalog: PlaceholderGroup[] }>("/api/email/config").then((r) => { setCfg(r.config); setEvents(r.events); setCatalog(r.catalog); });
  }, []);
  if (!cfg) return null;
  const set = <K extends keyof EmailCfg>(k: K, v: EmailCfg[K]) => setCfg({ ...cfg, [k]: v });
  async function saveCfg() {
    setErr(null); setMsg("");
    try { const r = await api.put<EmailCfg>("/api/email/config", { ...cfg, ...(password ? { password } : {}) }); setCfg(r); setPassword(""); setMsg("Email settings saved."); return true; }
    catch (e) { setErr((e as Error).message); return false; }
  }
  async function sendTest() {
    setBusy(true); setErr(null); setMsg("");
    try { if (await saveCfg()) { await api.post("/api/email/test", { to: testTo }); setMsg(`Test email sent to ${testTo}.`); } } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const txt = (k: keyof EmailCfg, label: string, ph = "", hint = "") => (
    <div><label className="label">{label}</label><input className="input" value={String(cfg[k] ?? "")} placeholder={ph} onChange={(e) => set(k, e.target.value as never)} />{hint && <p className="text-xs text-muted mt-0.5">{hint}</p>}</div>
  );
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Notifications</div>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.enabled} onChange={(e) => set("enabled", e.target.checked)} />
          <span><b>Queue an email to the submitter when a decision is made</b><br /><span className="text-xs text-muted">Emails wait in the Email Outbox for an admin to review and send.</span></span></label>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.auto_send} onChange={(e) => set("auto_send", e.target.checked)} />
          <span><b>Send immediately (skip review)</b><br /><span className="text-xs text-muted">Each decision is emailed as soon as it is recorded. Leave this off if the panel may still change decisions.</span></span></label>
        <div><label className="label">Send for these decisions</label>
          <div className="flex flex-wrap gap-3 text-sm">{events.filter((e) => !["FINAL_INVITE", "UPDATE_INVITE", "UPDATE_RECEIVED", "SUBMISSION_RECEIVED"].includes(e)).map((e) => (
            <label key={e} className="flex items-center gap-1.5"><input type="checkbox" checked={cfg.events.includes(e)} onChange={(x) => set("events", x.target.checked ? [...cfg.events, e] : cfg.events.filter((y) => y !== e))} />{EVENT_LABEL[e] || e}</label>))}</div></div>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.include_reason} onChange={(e) => set("include_reason", e.target.checked)} />
          <span><b>Include the panel's decision reason as feedback</b><br /><span className="text-xs text-muted">Fills {"{{feedback}}"} in templates. Off by default because reasons are often written for the panel only.</span></span></label>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Recipients</div>
        <div className="grid md:grid-cols-2 gap-3">
          {txt("address_pattern", "Address pattern (fallback)", "{employee_id}@yourcompany.com", "Used when an idea has no email. Placeholders: {employee_id}, {first}, {last}, {name}. Map an Email column on import to override per idea.")}
          {txt("cc", "Always CC", "hackathon-office@yourcompany.com", "Comma separated")}
        </div>
        <label className="flex gap-2 items-center text-sm"><input type="checkbox" checked={cfg.cc_team_members} onChange={(e) => set("cc_team_members", e.target.checked)} /> CC team members (when their email can be found or built from the pattern)</label>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">SMTP server</div>
        <div className="grid md:grid-cols-4 gap-3">
          <div className="md:col-span-2">{txt("host", "Host", "smtp.office365.com")}</div>
          <div><label className="label">Port</label><input className="input" type="number" value={cfg.port} onChange={(e) => set("port", Number(e.target.value))} /></div>
          <div><label className="label">Security</label><select className="input" value={cfg.security} onChange={(e) => { const v = e.target.value; setCfg({ ...cfg, security: v, port: v === "ssl" ? 465 : v === "starttls" ? 587 : cfg.port }); }}>
            <option value="starttls">STARTTLS (587)</option><option value="ssl">SSL/TLS (465)</option><option value="none">None (25, internal relay)</option></select></div>
          {txt("username", "Username", "Leave blank for an unauthenticated relay")}
          <div><label className="label">Password {cfg.password_set && <span className="normal-case text-emerald-700">· saved</span>}</label>
            <input className="input" type="password" value={password} placeholder={cfg.password_set ? "•••••••• (unchanged)" : ""} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" />
            <p className="text-xs text-muted mt-0.5">Stored encrypted and never shown again.</p></div>
          {txt("from_email", "From address", "hackathon@yourcompany.com")}
          {txt("from_name", "From name", "AI Hackathon Panel")}
          {txt("reply_to", "Reply-to", "optional")}
          <div><label className="label">Timeout (s)</label><input className="input" type="number" value={cfg.timeout} onChange={(e) => set("timeout", Number(e.target.value))} /></div>
        </div>
        <div className="flex flex-wrap gap-2 items-center pt-1">
          <input className="input w-72" placeholder="Send a test email to…" value={testTo} onChange={(e) => setTestTo(e.target.value)} />
          <button className="btn-ghost" disabled={busy || !testTo} onClick={sendTest}>{busy ? "Sending…" : "Save & send test"}</button>
          {cfg.password_set && <button className="btn-ghost" onClick={async () => { setCfg(await api.put("/api/email/config", { clear_password: true })); setMsg("Password removed."); }}>Remove saved password</button>}
        </div>
      </div>

      <div className="card p-4 space-y-3">
        <div className="font-semibold">Template details</div>
        <div className="grid md:grid-cols-3 gap-3">
          {txt("hackathon_name", "Hackathon name")}
          {txt("final_deadline", "Final submission deadline", "e.g. 15 Dec 2026", "Shown in the shortlist email")}
          {txt("app_url", "Portal link (optional)", "https://…", "Available as {{app_url}}")}
        </div>
      </div>
      <div className="flex justify-end"><button className="btn-primary" onClick={saveCfg}>Save email settings</button></div>

      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}

      <EmailTemplateEditor events={events} eventLabel={EVENT_LABEL} catalog={catalog} />
    </div>
  );
}

type SettingsValues = Record<string, string | number | boolean | null>;

const REVIEW_KEYS = ["shortlist_quota", "min_reviews", "duplicate_threshold", "tier_top_pct", "tier_bottom_pct", "blind_mode", "coi_enforced", "normalize_reviewers"];

function Settings() {
  const [v, setV] = useState<SettingsValues>({});
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api.get<{ values: SettingsValues }>("/api/settings").then((r) => setV(r.values)); }, []);
  const set = (k: string, val: string | number | boolean) => setV({ ...v, [k]: val });
  async function save() {
    setErr(null);
    try { setV(await api.put("/api/settings", Object.fromEntries(REVIEW_KEYS.map((k) => [k, v[k]])))); setMsg("Saved."); } catch (e) { setErr((e as Error).message); }
  }
  const num = (k: string, label: string, step = 1) => <div><label className="label">{label}</label><input className="input" type="number" step={step} value={Number(v[k] ?? 0)} onChange={(e) => set(k, Number(e.target.value))} /></div>;
  const chk = (k: string, label: string, hint: string) => <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={!!v[k]} onChange={(e) => set(k, e.target.checked)} /><span><b>{label}</b><br /><span className="text-muted text-xs">{hint}</span></span></label>;
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Review process</div>
        <div className="grid md:grid-cols-5 gap-3">
          {num("shortlist_quota", "Shortlist quota")}{num("min_reviews", "Min reviews per idea")}{num("duplicate_threshold", "Duplicate similarity", 0.01)}{num("tier_top_pct", "Top tier %")}{num("tier_bottom_pct", "Bottom tier %")}
        </div>
        {chk("blind_mode", "Blind review", "Hide submitter names, IDs and teams from reviewers to reduce bias. Admins still see them.")}
        {chk("coi_enforced", "Conflict-of-interest recusal", "Block reviewers from scoring ideas where their employee ID or name appears in the team, or their team matches.")}
        {chk("normalize_reviewers", "Normalise reviewer scores", "Adjust panel averages for lenient or harsh reviewers (z-score per reviewer, needs 3 or more reviews each).")}
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <div className="flex justify-end"><button className="btn-primary" onClick={save}>Save settings</button></div>
    </div>
  );
}

interface GithubStatus { host: string; api_url: string; token_set: boolean }
interface GithubTest {
  ok: boolean; error?: string; api_url?: string; login?: string; name?: string; token_kind?: "classic" | "fine-grained";
  scopes?: string[] | null; expires?: string; rate_limit?: number | null; rate_remaining?: number | null; warnings?: string[];
  repo?: { ok: boolean; full_name?: string; private?: boolean; default_branch?: string; error?: string };
}

/** GitHub token for cloning private repositories (final round code) and downloading files from GitHub. */
function GithubSettings() {
  const [st, setSt] = useState<GithubStatus | null>(null);
  const [host, setHost] = useState("");
  const [token, setToken] = useState("");
  const [repo, setRepo] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<GithubTest | null>(null);
  const [testing, setTesting] = useState(false);
  const load = useCallback(() => api.get<GithubStatus>("/api/github/status").then((r) => { setSt(r); setHost(r.host); }).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  if (!st) return <ErrorNote error={err} />;
  async function save(body: Record<string, string>, done: string) {
    setErr(null); setMsg("");
    try { await api.put("/api/settings", body); setToken(""); setMsg(done); load(); } catch (e) { setErr((e as Error).message); }
  }
  async function runTest() {
    setTesting(true); setTest(null);
    try { setTest(await api.post<GithubTest>("/api/github/test", { token, host, repo })); }
    catch (e) { setTest({ ok: false, error: (e as Error).message }); } finally { setTesting(false); }
  }
  const unsaved = !!token || host !== st.host;
  return (
    <div className="space-y-3 mt-4">
      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-start gap-3"><div><div className="font-semibold">GitHub</div>
          <p className="text-xs text-muted">A personal access token lets the final round clone teams' <b>private</b> repositories and download files linked from GitHub. It is stored encrypted and only sent to this host; public repositories work without it.
            Use a fine-grained token with <i>Contents: read-only</i> on the repositories (or organisation), or a classic token with the <code>repo</code> scope.</p></div>
          <span className={`chip shrink-0 ${st.token_set ? "bg-emerald-100 text-emerald-800" : "bg-slate-100 text-slate-600"}`}>{st.token_set ? "token saved" : "no token"}</span></div>
        <div className="grid md:grid-cols-2 gap-3">
          <div><label className="label">Host</label><input className="input font-mono !text-xs" value={host} placeholder="github.com" onChange={(e) => setHost(e.target.value)} />
            <p className="text-xs text-muted mt-0.5">github.com, or your GitHub Enterprise Server host (e.g. github.example.com). API: <span className="font-mono">{st.api_url}</span></p></div>
          <div><label className="label">Personal access token {st.token_set && <span className="normal-case text-emerald-700">· saved</span>}</label>
            <input className="input font-mono !text-xs" type="password" value={token} placeholder={st.token_set ? "•••••• (unchanged)" : "github_pat_… or ghp_…"} onChange={(e) => setToken(e.target.value)} autoComplete="new-password" />
            <p className="text-xs text-muted mt-0.5">Leave blank to keep the saved token.</p></div>
          <div className="md:col-span-2"><label className="label">Test access to a repository (optional)</label>
            <input className="input font-mono !text-xs" value={repo} placeholder="org/repo or https://github.com/org/repo" onChange={(e) => setRepo(e.target.value)} /></div>
        </div>
        <div className="flex flex-wrap gap-2 items-center">
          <button className="btn-ghost" disabled={testing || (!token && !st.token_set)} onClick={runTest}
            title={token ? "Tests the token you typed (not saved yet)" : "Tests the saved token"}>{testing ? "Testing…" : `Test connection${token ? " (unsaved token)" : ""}`}</button>
          <button className="btn-primary" disabled={!unsaved} onClick={() => save({ github_host: host, ...(token ? { github_token: token } : {}) }, "GitHub settings saved.")}>Save GitHub settings</button>
          {st.token_set && <button className="btn-ghost text-rose-700" onClick={() => save({ github_token: "" }, "GitHub token removed.")}>Remove token</button>}
        </div>
        <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
        {test && (
          <div className={`rounded-lg border px-3 py-2 text-sm space-y-1 ${test.ok ? "border-emerald-200 bg-emerald-50" : "border-rose-200 bg-rose-50"}`}>
            {test.login && <div>✓ Connected to <span className="font-mono">{test.api_url}</span> as <b>{test.login}</b>{test.name ? ` (${test.name})` : ""}</div>}
            {test.login && <div className="text-xs text-muted">
              {test.token_kind === "classic" ? <>Classic token · scopes: {test.scopes?.length ? test.scopes.join(", ") : "none"}</> : <>Fine-grained token (repository access is set on the token)</>}
              {test.expires && <> · expires {test.expires}</>}
              {test.rate_remaining != null && <> · API calls left this hour: {test.rate_remaining}{test.rate_limit ? `/${test.rate_limit}` : ""}</>}
            </div>}
            {test.repo?.ok && <div>✓ Can read <b className="font-mono">{test.repo.full_name}</b> ({test.repo.private ? "private" : "public"}, default branch {test.repo.default_branch})</div>}
            {test.warnings?.map((w) => <div key={w} className="text-amber-800">⚠ {w}</div>)}
            {!test.ok && <div className="text-rose-800">✗ {test.error}</div>}
          </div>
        )}
      </div>
    </div>
  );
}

const EMPTY = { username: "", password: "", full_name: "", role: "reviewer", employee_id: "", team: "", active: true };

function Users() {
  const [users, setUsers] = useState<User[]>([]);
  const [edit, setEdit] = useState<(typeof EMPTY & { id?: number }) | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => { api.get<User[]>("/api/users").then(setUsers); }, []);
  useEffect(load, [load]);
  async function save() {
    if (!edit) return; setErr(null);
    try { edit.id ? await api.patch(`/api/users/${edit.id}`, edit) : await api.post("/api/users", edit); setEdit(null); load(); } catch (e) { setErr((e as Error).message); }
  }
  return (
    <div className="card p-4">
      <div className="flex justify-between mb-2"><div className="font-semibold">Panel members</div><button className="btn-primary" onClick={() => setEdit({ ...EMPTY })}>+ Add user</button></div>
      <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted"><th className="py-2">Username</th><th>Name</th><th>Role</th><th>Employee ID</th><th>Team</th><th>Active</th><th /></tr></thead>
        <tbody>{users.map((u) => <tr key={u.id} className="border-t border-line"><td className="py-2 font-medium">{u.username}</td><td>{u.full_name}</td><td className="capitalize">{u.role}</td><td>{u.employee_id}</td><td>{u.team}</td><td>{u.active ? "✓" : "–"}</td>
          <td><button className="btn-ghost" onClick={() => setEdit({ ...EMPTY, ...u, password: "" })}>Edit</button></td></tr>)}</tbody></table>
      <p className="text-xs text-muted mt-2">Employee ID, name and team are used for automatic conflict-of-interest recusal.</p>
      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit?.id ? `Edit ${edit.username}` : "Add user"}>
        {edit && <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div><label className="label">Username</label><input className="input" value={edit.username} disabled={!!edit.id} onChange={(e) => setEdit({ ...edit, username: e.target.value })} /></div>
            <div><label className="label">{edit.id ? "New password (optional)" : "Password"}</label><input className="input" type="password" value={edit.password} onChange={(e) => setEdit({ ...edit, password: e.target.value })} /></div>
            <div><label className="label">Full name</label><input className="input" value={edit.full_name} onChange={(e) => setEdit({ ...edit, full_name: e.target.value })} /></div>
            <div><label className="label">Role</label><select className="input" value={edit.role} onChange={(e) => setEdit({ ...edit, role: e.target.value })}><option value="reviewer">Reviewer</option><option value="admin">Admin (lead)</option><option value="viewer">Viewer</option></select></div>
            <div><label className="label">Employee ID</label><input className="input" value={edit.employee_id} onChange={(e) => setEdit({ ...edit, employee_id: e.target.value })} /></div>
            <div><label className="label">Hackathon team</label><input className="input" value={edit.team} onChange={(e) => setEdit({ ...edit, team: e.target.value })} /></div>
          </div>
          <label className="flex gap-2 text-sm"><input type="checkbox" checked={edit.active} onChange={(e) => setEdit({ ...edit, active: e.target.checked })} /> Active</label>
          <ErrorNote error={err} />
          <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={() => setEdit(null)}>Cancel</button><button className="btn-primary" onClick={save}>Save</button></div>
        </div>}
      </Modal>
    </div>
  );
}

/** Jobs page for reviewers and admins (the Admin page itself is admin-only). */
export function JobsPage() {
  return (
    <div className="p-5 space-y-4 max-w-[1200px]">
      <div><h1 className="text-xl font-semibold">Jobs</h1>
        <p className="text-sm text-muted">Background AI work: progress, logs, pause, resume and cancel.</p></div>
      <Jobs />
    </div>
  );
}

function JobControls({ jobs, reload }: { jobs: Job[]; reload: () => void }) {
  const { user } = useAuth();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const n = (...st: string[]) => jobs.filter((j) => st.includes(j.status)).length;
  const running = n("queued", "running"), pausing = n("pausing", "cancelling"), paused = n("paused");
  if (!running && !pausing && !paused) return <p className="text-xs text-muted">No jobs are running. It is safe to restart the server.</p>;
  const call = async (path: string) => { setBusy(true); setErr(null); try { await api.post(path); reload(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); } };
  const tone = running ? "border-brand-200 bg-brand-50" : pausing ? "border-amber-200 bg-amber-50" : "border-emerald-200 bg-emerald-50";
  return (
    <div className={`rounded-lg border px-4 py-3 text-sm space-y-1 ${tone}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{[running && `${running} running`, pausing && `${pausing} finishing items in progress`, paused && `${paused} paused`].filter(Boolean).join(" · ")}</span>
        {user?.role === "admin" && <span className="flex gap-2 ml-auto">
          {running > 0 && <button className="btn-ghost !py-1" disabled={busy} onClick={() => call("/api/jobs/pause-all")}>Pause all</button>}
          {paused > 0 && <button className="btn-primary !py-1" disabled={busy} onClick={() => call("/api/jobs/resume-all")}>Resume all</button>}
        </span>}
      </div>
      <p className="text-xs text-slate-600">
        {running ? "To deploy a new version, pause the jobs first and restart once nothing is running." :
          pausing ? "Waiting for the items already in progress to finish. Restart once this says it is safe." :
            "Safe to restart the server now. Paused jobs stay paused across a restart and continue where they stopped when resumed."}
        {" "}A job that is running when the server stops is paused automatically and can be resumed.</p>
      <ErrorNote error={err} />
    </div>
  );
}

function Jobs() {
  const [jobs, setJobs] = useState<(Job & { log_counts?: Record<string, number> })[]>([]);
  const [sp, setSp] = useSearchParams();
  const openId = Number(sp.get("job")) || null;
  const toggle = (id: number) => setSp((prev) => { const n = new URLSearchParams(prev); if (openId === id) n.delete("job"); else n.set("job", String(id)); return n; }, { replace: true });
  const load = useCallback(() => { api.get<typeof jobs>("/api/jobs").then(setJobs); }, []);
  useEffect(() => { load(); const t = setInterval(load, 3000); return () => clearInterval(t); }, [load]);
  return (
    <div className="space-y-3">
      <JobControls jobs={jobs} reload={load} />
      <div className="flex gap-2"><button className="btn-ghost" onClick={async () => { await api.post("/api/pipeline/analytics", {}); load(); }}>Recompute clusters & ranks</button>
        <button className="btn-ghost" onClick={async () => { await api.post("/api/pipeline/phase1", { force: true }); load(); }}>Force full re-process</button></div>
      {jobs.map((j) => {
        const c = j.log_counts ?? {};
        const total = (c.info ?? 0) + (c.warning ?? 0) + (c.error ?? 0);
        const active = ["queued", "running", "cancelling", "pausing"].includes(j.status);
        return (
          <div key={j.id} className="space-y-1">
            <JobProgress job={j} onChange={load} />
            <div className="text-xs text-muted flex flex-wrap items-center gap-3 px-1">
              <span>#{j.id} · {j.created_by} · {fmtDate(j.created_at)}{j.finished_at ? ` → ${fmtDate(j.finished_at)}` : ""}</span>
              <button className={`underline ${openId === j.id ? "text-brand-700 font-medium" : ""}`} onClick={() => toggle(j.id)}>
                {openId === j.id ? "Hide log" : "Show log"}{total ? ` (${total} lines` : ""}{c.warning ? `, ${c.warning} warning${c.warning === 1 ? "" : "s"}` : ""}{c.error ? `, ${c.error} error${c.error === 1 ? "" : "s"}` : ""}{total ? ")" : ""}
              </button>
              {j.status === "done" && <span className="truncate max-w-[600px]" title={JSON.stringify(j.result)}>{JSON.stringify(j.result).slice(0, 160)}</span>}
            </div>
            {openId === j.id && <JobLog jobId={j.id} active={active} />}
          </div>
        );
      })}
    </div>
  );
}
