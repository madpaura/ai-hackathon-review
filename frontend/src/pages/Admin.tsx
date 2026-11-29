import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api";
import { ErrorNote, JobProgress, Modal, fmtDate } from "../components/ui";
import type { Job, User } from "../types";

const ADMIN_TABS = ["settings", "extraction", "email", "users", "jobs"] as const;
type AdminTab = (typeof ADMIN_TABS)[number];

export default function Admin() {
  const [sp, setSp] = useSearchParams();
  const tab = (ADMIN_TABS as readonly string[]).includes(sp.get("tab") || "") ? (sp.get("tab") as AdminTab) : "settings";
  return (
    <div className="p-5 space-y-4 max-w-[1200px]">
      <h1 className="text-xl font-semibold">Admin</h1>
      <div className="border-b border-line flex gap-1">{ADMIN_TABS.map((t) => <button key={t} className={`tab capitalize ${tab === t ? "tab-active" : ""}`} onClick={() => setSp({ tab: t })}>{t}</button>)}</div>
      {tab === "settings" && <Settings />}{tab === "extraction" && <ExtractionSettings />}{tab === "email" && <EmailSettings />}{tab === "users" && <Users />}{tab === "jobs" && <Jobs />}
    </div>
  );
}

interface BackendStatus { ok: boolean; detail: string; label: string; in_chain: boolean }
interface TestResult { ok: boolean; error?: string; extractor?: string; notes?: string[]; chars?: number; markdown?: string; image_count?: number; images?: { location: string; source: string; width: number; height: number; skip: string }[] }

function ExtractionSettings() {
  const [v, setV] = useState<SettingsValues>({});
  const [providers, setProviders] = useState<string[]>([]);
  const [status, setStatus] = useState<{ backends: Record<string, BackendStatus>; custom_http_auth_set: boolean } | null>(null);
  const [token, setToken] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<TestResult | null>(null);
  const [testing, setTesting] = useState(false);
  const loadStatus = useCallback(() => { api.get<typeof status>("/api/extraction/status").then(setStatus); }, []);
  useEffect(() => {
    api.get<{ values: SettingsValues; providers: string[] }>("/api/settings").then((r) => { setV(r.values); setProviders(r.providers); });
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
      "extract_timeout", "render_scanned_pages", "image_mode", "vision_provider", "vision_model", "image_min_px", "image_max_per_doc"];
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
          <div><label className="label">Vision provider</label><select className="input" value={String(v.vision_provider ?? "")} onChange={(e) => set("vision_provider", e.target.value)}>
            <option value="">Same as text ({String(v.llm_provider)})</option>{providers.map((p) => <option key={p}>{p}</option>)}</select></div>
          {field("vision_model", "Vision model", "blank = provider default", "e.g. claude-opus-5-5, gpt-4.1, llava")}
          <div><label className="label">Min image size (px)</label><input className="input" type="number" value={Number(v.image_min_px ?? 80)} onChange={(e) => set("image_min_px", Number(e.target.value))} /></div>
          <div><label className="label">Max images per document</label><input className="input" type="number" value={Number(v.image_max_per_doc ?? 25)} onChange={(e) => set("image_max_per_doc", Number(e.target.value))} /></div>
        </div>
        {(v.vision_provider || v.llm_provider) === "mock" && <p className="text-xs text-amber-700">The mock provider only produces placeholder descriptions. Choose a vision-capable provider (Anthropic, OpenAI, Azure, or Ollama with a vision model) for real image understanding.</p>}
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
const EVENT_LABEL: Record<string, string> = { SHORTLISTED: "Shortlisted", REJECTED: "Rejected", ON_HOLD: "On hold", WINNER: "Winner", FINALIST: "Finalist", NOT_SELECTED: "Not selected (final)" };

function EmailSettings() {
  const [cfg, setCfg] = useState<EmailCfg | null>(null);
  const [events, setEvents] = useState<string[]>([]);
  const [placeholders, setPlaceholders] = useState<string[]>([]);
  const [password, setPassword] = useState("");
  const [templates, setTemplates] = useState<Record<string, { subject: string; body: string }>>({});
  const [tplEvent, setTplEvent] = useState("SHORTLISTED");
  const [testTo, setTestTo] = useState("");
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    api.get<{ config: EmailCfg; events: string[]; placeholders: string[] }>("/api/email/config").then((r) => { setCfg(r.config); setEvents(r.events); setPlaceholders(r.placeholders); });
    api.get<typeof templates>("/api/email/templates").then(setTemplates);
  }, []);
  if (!cfg) return null;
  const set = <K extends keyof EmailCfg>(k: K, v: EmailCfg[K]) => setCfg({ ...cfg, [k]: v });
  async function saveCfg() {
    setErr(null); setMsg("");
    try { const r = await api.put<EmailCfg>("/api/email/config", { ...cfg, ...(password ? { password } : {}) }); setCfg(r); setPassword(""); setMsg("Email settings saved."); return true; }
    catch (e) { setErr((e as Error).message); return false; }
  }
  async function saveTemplates() {
    setErr(null); setMsg("");
    try { setTemplates(await api.put("/api/email/templates", templates)); setMsg("Templates saved. New emails use them; already-queued emails keep their text."); } catch (e) { setErr((e as Error).message); }
  }
  async function sendTest() {
    setBusy(true); setErr(null); setMsg("");
    try { if (await saveCfg()) { await api.post("/api/email/test", { to: testTo }); setMsg(`Test email sent to ${testTo}.`); } } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  const txt = (k: keyof EmailCfg, label: string, ph = "", hint = "") => (
    <div><label className="label">{label}</label><input className="input" value={String(cfg[k] ?? "")} placeholder={ph} onChange={(e) => set(k, e.target.value as never)} />{hint && <p className="text-xs text-muted mt-0.5">{hint}</p>}</div>
  );
  const tpl = templates[tplEvent] || { subject: "", body: "" };
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="font-semibold">Notifications</div>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.enabled} onChange={(e) => set("enabled", e.target.checked)} />
          <span><b>Queue an email to the submitter when a decision is made</b><br /><span className="text-xs text-muted">Emails wait in the Email Outbox for an admin to review and send.</span></span></label>
        <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={cfg.auto_send} onChange={(e) => set("auto_send", e.target.checked)} />
          <span><b>Send immediately (skip review)</b><br /><span className="text-xs text-muted">Each decision is emailed as soon as it is recorded. Leave this off if the panel may still change decisions.</span></span></label>
        <div><label className="label">Send for these decisions</label>
          <div className="flex flex-wrap gap-3 text-sm">{events.map((e) => (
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

      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-center"><div className="font-semibold">Email templates</div>
          <div className="flex gap-1">{events.map((e) => <button key={e} className={`tab ${tplEvent === e ? "tab-active" : ""}`} onClick={() => setTplEvent(e)}>{EVENT_LABEL[e] || e}</button>)}</div></div>
        <p className="text-xs text-muted">Placeholders: {placeholders.map((p) => <code key={p} className="bg-slate-100 rounded px-1 mr-1">{`{{${p}}}`}</code>)}</p>
        <div><label className="label">Subject</label><input className="input" value={tpl.subject} onChange={(e) => setTemplates({ ...templates, [tplEvent]: { ...tpl, subject: e.target.value } })} /></div>
        <div><label className="label">Body (plain text; an HTML version is generated automatically)</label><textarea className="input font-mono !text-xs" rows={14} value={tpl.body} onChange={(e) => setTemplates({ ...templates, [tplEvent]: { ...tpl, body: e.target.value } })} /></div>
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" onClick={async () => setTemplates(await api.post(`/api/email/templates/${tplEvent}/reset`))}>Reset to default</button>
          <button className="btn-primary" onClick={saveTemplates}>Save templates</button>
        </div>
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
    </div>
  );
}

type SettingsValues = Record<string, string | number | boolean | null>;

function Settings() {
  const [v, setV] = useState<SettingsValues>({});
  const [providers, setProviders] = useState<string[]>([]);
  const [docling, setDocling] = useState(false);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [test, setTest] = useState<{ ok: boolean; provider?: string; model?: string; error?: string } | null>(null);
  useEffect(() => { api.get<{ values: SettingsValues; providers: string[]; docling: boolean }>("/api/settings").then((r) => { setV(r.values); setProviders(r.providers); setDocling(r.docling); }); }, []);
  const set = (k: string, val: string | number | boolean) => setV({ ...v, [k]: val });
  async function save() { setErr(null); try { setV(await api.put("/api/settings", v)); setMsg("Saved."); } catch (e) { setErr((e as Error).message); } }
  const txt = (k: string, label: string, hint?: string) => <div><label className="label">{label}</label><input className="input" value={String(v[k] ?? "")} onChange={(e) => set(k, e.target.value)} />{hint && <p className="text-xs text-muted mt-0.5">{hint}</p>}</div>;
  const num = (k: string, label: string, step = 1) => <div><label className="label">{label}</label><input className="input" type="number" step={step} value={Number(v[k] ?? 0)} onChange={(e) => set(k, Number(e.target.value))} /></div>;
  const chk = (k: string, label: string, hint: string) => <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={!!v[k]} onChange={(e) => set(k, e.target.checked)} /><span><b>{label}</b><br /><span className="text-muted text-xs">{hint}</span></span></label>;
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="font-semibold">AI provider</div>
        <div className="grid md:grid-cols-4 gap-3">
          <div><label className="label">Provider</label><select className="input" value={String(v.llm_provider ?? "mock")} onChange={(e) => set("llm_provider", e.target.value)}>{providers.map((p) => <option key={p}>{p}</option>)}</select></div>
          {txt("llm_model", "Model (scoring / evaluation)", "Blank = provider default (anthropic: claude-opus-5-5). Azure: deployment name.")}
          {txt("llm_model_fast", "Model for wikis & labels", "Blank = same as above. E.g. claude-haiku-5-5 to cut cost.")}
          <div><label className="label">Effort (Claude)</label><select className="input" value={String(v.llm_effort ?? "medium")} onChange={(e) => set("llm_effort", e.target.value)}>{["low", "medium", "high", "xhigh", "max"].map((x) => <option key={x}>{x}</option>)}</select></div>
          <div><label className="label">Embeddings</label><select className="input" value={String(v.embedding_provider ?? "local")} onChange={(e) => set("embedding_provider", e.target.value)}>{["local", "openai", "azure", "ollama"].map((x) => <option key={x}>{x}</option>)}</select></div>
          {txt("embedding_model", "Embedding model", "Blank = provider default")}
        </div>
        <p className="text-xs text-muted">API keys come from server environment variables (ANTHROPIC_API_KEY, OPENAI_API_KEY, AZURE_OPENAI_API_KEY + HRS_AZURE_ENDPOINT, HRS_OLLAMA_BASE_URL). Docling extraction: {docling ? "installed" : "not installed (using lightweight extractors)"}.</p>
        <div className="flex gap-2 items-center"><button className="btn-ghost" onClick={async () => { await save(); setTest(await api.post("/api/settings/test-llm")); }}>Save & test connection</button>
          {test && (test.ok ? <span className="text-sm text-emerald-700">✓ {test.provider} · {test.model}</span> : <span className="text-sm text-rose-700">{test.error}</span>)}</div>
      </div>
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

function Jobs() {
  const [jobs, setJobs] = useState<Job[]>([]);
  const load = useCallback(() => { api.get<Job[]>("/api/jobs").then(setJobs); }, []);
  useEffect(() => { load(); const t = setInterval(load, 3000); return () => clearInterval(t); }, [load]);
  return (
    <div className="space-y-3">
      <div className="flex gap-2"><button className="btn-ghost" onClick={async () => { await api.post("/api/pipeline/analytics", {}); load(); }}>Recompute clusters & ranks</button>
        <button className="btn-ghost" onClick={async () => { await api.post("/api/pipeline/phase1", { force: true }); load(); }}>Force full re-process</button></div>
      {jobs.map((j) => (
        <div key={j.id} className="space-y-1">
          <JobProgress job={j} />
          <div className="text-xs text-muted flex gap-3 px-1">#{j.id} · {j.created_by} · {fmtDate(j.created_at)}
            {["queued", "running"].includes(j.status) && <button className="text-rose-700 underline" onClick={async () => { await api.post(`/api/jobs/${j.id}/cancel`); load(); }}>Cancel</button>}
            {j.status === "done" && <span className="truncate">{JSON.stringify(j.result).slice(0, 200)}</span>}</div>
        </div>
      ))}
    </div>
  );
}
