import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { ErrorNote, Modal } from "../components/ui";

interface Kind { label: string; url_required: boolean; default_url: string; url_hint: string; key_env: string; default_model: string }
interface Conn {
  id: number; name: string; kind: string; kind_label: string; base_url: string; effective_url: string; api_version: string;
  json_mode: string; enabled: boolean; notes: string; key_set: boolean; env_key: boolean; used_by: string[];
}
interface ModelInfo { id: string; label: string; vision: boolean | null; embedding: boolean; chat: boolean; remote?: boolean; note?: string; context?: number | null; params?: string }
interface Role { connection_id: number | null; model: string; fast_model?: string }
interface Roles { text: Role; vision: Role; embedding: Role; effort: string }
type Probe = { ok: boolean; error?: string; models?: number; latency_ms?: number; vision_models?: number; embedding_models?: number };

const EMPTY = { name: "", kind: "openai_compatible", base_url: "", api_key: "", clear_api_key: false, api_version: "", json_mode: "auto", enabled: true, notes: "" };
const EMBED_KINDS = new Set(["openai", "openai_compatible", "azure", "ollama"]);
const NEEDS_MODEL = new Set(["ollama", "openai_compatible", "azure"]);

export default function AIModels() {
  const [kinds, setKinds] = useState<Record<string, Kind>>({});
  const [conns, setConns] = useState<Conn[]>([]);
  const [roles, setRoles] = useState<Roles | null>(null);
  const [edit, setEdit] = useState<(typeof EMPTY & { id?: number }) | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const load = useCallback(async () => {
    const [k, c, r] = await Promise.all([api.get<Record<string, Kind>>("/api/llm/kinds"), api.get<Conn[]>("/api/llm/connections"), api.get<Roles>("/api/llm/roles")]);
    setKinds(k); setConns(c); setRoles(r);
  }, []);
  useEffect(() => { load().catch((e) => setErr(e.message)); }, [load]);

  async function saveRoles() {
    if (!roles) return;
    setErr(null); setMsg("");
    try { setRoles(await api.put<Roles>("/api/llm/roles", roles)); setMsg("Saved. New AI runs use these settings."); load(); } catch (e) { setErr((e as Error).message); }
  }
  async function remove(c: Conn) {
    setErr(null);
    try { await api.del(`/api/llm/connections/${c.id}`); load(); } catch (e) { setErr((e as Error).message); }
  }
  if (!roles) return null;
  const enabled = conns.filter((c) => c.enabled);
  return (
    <div className="space-y-4">
      <div className="card p-4 space-y-3">
        <div className="flex justify-between items-start gap-3">
          <div><div className="font-semibold">Connections</div>
            <p className="text-xs text-muted">An endpoint the system can call: provider type, full base URL and API key. Add your LiteLLM proxy, a local or GPU-server Ollama, vLLM, OpenRouter, Azure, or the vendor APIs directly. Keys are stored encrypted and never shown again.</p></div>
          <button className="btn-primary whitespace-nowrap" onClick={() => setEdit({ ...EMPTY })}>+ Add connection</button>
        </div>
        <table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2">Name</th><th>Type</th><th>Base URL</th><th>Key</th><th>Used by</th><th /></tr></thead>
          <tbody>{conns.map((c) => (
            <tr key={c.id} className={`border-b border-line ${c.enabled ? "" : "opacity-50"}`}>
              <td className="py-2 font-medium">{c.name}</td>
              <td className="text-xs">{c.kind_label}</td>
              <td className="font-mono text-xs break-all max-w-[280px]">{c.effective_url || "—"}{!c.base_url && c.effective_url && <span className="text-muted font-sans"> (default)</span>}</td>
              <td className="text-xs">{c.key_set ? "saved" : c.env_key ? "from env" : <span className="text-muted">none</span>}</td>
              <td className="text-xs">{c.used_by.join(", ") || <span className="text-muted">—</span>}</td>
              <td className="text-right whitespace-nowrap py-2">
                <button className="btn-ghost" onClick={() => setEdit({ ...EMPTY, ...c, api_key: "", clear_api_key: false })}>Edit</button>
                {!c.used_by.length && <button className="btn-ghost ml-1" title="Delete connection" onClick={() => remove(c)}>🗑</button>}
              </td>
            </tr>))}</tbody></table>
      </div>

      <div className="card p-4 space-y-4">
        <div><div className="font-semibold">What each AI task uses</div>
          <p className="text-xs text-muted">Pick a connection and choose a model from the list that endpoint reports. You can also type a model name. Badges: 👁 vision · ⧉ embeddings · ☁ remote (cloud). Data sent to a ☁ model leaves your network.</p></div>
        <RoleRow title="Scoring, evaluation & Ask-AI" hint="The main reasoning model: rubric scoring, Phase 2 evaluator, Q&A." conns={enabled} role={roles.text}
          filter="chat" onChange={(r) => setRoles({ ...roles, text: r })} withFast />
        <RoleRow title="Vision: images in documents" hint="Explains diagrams, charts, screenshots and scanned pages. Blank = use the scoring connection and model." conns={enabled}
          role={roles.vision} filter="vision" allowNone noneLabel="Same as scoring" onChange={(r) => setRoles({ ...roles, vision: r })} />
        <RoleRow title="Embeddings: clustering & similarity" hint="Blank = offline TF-IDF (no AI calls). Semantic embeddings group paraphrased ideas better." conns={enabled.filter((c) => EMBED_KINDS.has(c.kind))}
          role={roles.embedding} filter="embedding" allowNone noneLabel="Local TF-IDF (offline)" onChange={(r) => setRoles({ ...roles, embedding: r })} />
        <div className="w-56"><label className="label">Reasoning effort (Claude)</label>
          <select className="input" value={roles.effort} onChange={(e) => setRoles({ ...roles, effort: e.target.value })}>{["low", "medium", "high", "xhigh", "max"].map((x) => <option key={x}>{x}</option>)}</select></div>
        <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
        <div className="flex justify-end"><button className="btn-primary" onClick={saveRoles}>Save model choices</button></div>
        <div className="border-t border-line pt-3 flex flex-wrap gap-2 items-start">
          <span className="text-xs text-muted pt-1.5">Make one real call with the saved settings:</span>
          {(["text", "vision", "embedding"] as const).map((r) => <RoleTest key={r} role={r} />)}
        </div>
      </div>

      <ParallelCard />

      <ConnectionModal edit={edit} kinds={kinds} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />
    </div>
  );
}

function RoleRow({ title, hint, conns, role, filter, onChange, withFast, allowNone, noneLabel }: {
  title: string; hint: string; conns: Conn[]; role: Role; filter: "chat" | "vision" | "embedding"; onChange: (r: Role) => void;
  withFast?: boolean; allowNone?: boolean; noneLabel?: string;
}) {
  const conn = conns.find((c) => c.id === role.connection_id);
  return (
    <div className="grid md:grid-cols-[1fr_1.2fr_1.2fr] gap-3 items-start border-b border-line pb-4">
      <div><div className="font-medium text-sm">{title}</div><p className="text-xs text-muted">{hint}</p></div>
      <div><label className="label">Connection</label>
        <select className="input" value={role.connection_id ?? ""} onChange={(e) => onChange({ ...role, connection_id: e.target.value ? Number(e.target.value) : null, model: "", fast_model: "" })}>
          {allowNone && <option value="">{noneLabel}</option>}
          {!allowNone && role.connection_id == null && <option value="">Choose…</option>}
          {conns.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        {conn && <p className="text-[11px] text-muted mt-0.5 font-mono break-all">{conn.effective_url || conn.kind_label}</p>}</div>
      <div className="space-y-2">
        {conn ? <>
          <ModelPicker connId={conn.id} value={role.model} onChange={(m) => onChange({ ...role, model: m })} filter={filter}
            label={withFast ? "Model" : "Model"} required={NEEDS_MODEL.has(conn.kind)} />
          {withFast && <ModelPicker connId={conn.id} value={role.fast_model || ""} onChange={(m) => onChange({ ...role, fast_model: m })} filter="chat"
            label="Faster model for wikis & labels (optional)" placeholder="blank = same as above" />}
        </> : <p className="text-xs text-muted pt-6">{allowNone ? "No model needed." : "Choose a connection first."}</p>}
      </div>
    </div>
  );
}

function badges(m: ModelInfo) {
  return <span className="ml-1 text-[11px] whitespace-nowrap">{m.vision ? "👁" : ""}{m.embedding ? " ⧉" : ""}{m.remote ? " ☁" : ""}{m.params ? <span className="text-muted"> {m.params}</span> : null}{m.context ? <span className="text-muted"> {Math.round(m.context / 1000)}k</span> : null}</span>;
}

function ModelPicker({ connId, value, onChange, filter, label, placeholder, required }: {
  connId: number; value: string; onChange: (v: string) => void; filter: "chat" | "vision" | "embedding"; label: string; placeholder?: string; required?: boolean;
}) {
  const [models, setModels] = useState<ModelInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const fetchModels = useCallback(async (refresh = false) => {
    setBusy(true); setError(null);
    try { const r = await api.get<{ models: ModelInfo[]; error?: string }>(`/api/llm/connections/${connId}/models${refresh ? "?refresh=true" : ""}`); setModels(r.models); setError(r.error || null); }
    catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }, [connId]);
  useEffect(() => { setModels(null); fetchModels(); }, [fetchModels]);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  const fits = (m: ModelInfo) => filter === "embedding" ? m.embedding : filter === "vision" ? m.chat !== false && m.vision !== false : m.chat !== false;
  const list = useMemo(() => {
    const base = (models || []).filter((m) => showAll || fits(m));
    const q = value.toLowerCase();
    return base.filter((m) => !q || m.id.toLowerCase().includes(q) || m.id === value);
  }, [models, showAll, value]); // eslint-disable-line react-hooks/exhaustive-deps
  const current = models?.find((m) => m.id === value);
  const hidden = (models || []).length - (models || []).filter(fits).length;
  return (
    <div className="relative" ref={ref}>
      <label className="label">{label}{required && <span className="text-rose-600"> *</span>}</label>
      <div className="flex gap-1">
        <input className="input font-mono !text-xs" value={value} placeholder={placeholder || (busy ? "loading models…" : "choose or type a model")}
          onChange={(e) => { onChange(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} />
        <button className="btn-ghost !px-2" title="Reload the model list from the endpoint" onClick={() => fetchModels(true)} disabled={busy}>{busy ? "…" : "↻"}</button>
      </div>
      {current?.remote && <p className="text-[11px] text-amber-700 mt-0.5">☁ {current.note}</p>}
      {filter === "vision" && current && current.vision === false && <p className="text-[11px] text-amber-700 mt-0.5">This model doesn't report image support.</p>}
      {error && <p className="text-[11px] text-rose-700 mt-0.5">Couldn't list models: {error}. You can still type a name.</p>}
      {open && models && (
        <div className="absolute z-40 mt-1 w-full card shadow-lg max-h-72 overflow-auto py-1">
          {list.length === 0 && <div className="px-3 py-2 text-xs text-muted">No matching models{!showAll && hidden ? " for this task" : ""}.</div>}
          {list.map((m) => (
            <button key={m.id} className={`block w-full text-left px-3 py-1.5 text-xs hover:bg-brand-50 ${m.id === value ? "bg-brand-50 font-semibold" : ""}`}
              onClick={() => { onChange(m.id); setOpen(false); }} title={m.note || ""}>
              <span className="font-mono">{m.label !== m.id ? m.label : m.id}</span>{badges(m)}
            </button>
          ))}
          {hidden > 0 && <button className="block w-full text-left px-3 py-1.5 text-[11px] text-brand-700 border-t border-line" onClick={() => setShowAll(!showAll)}>
            {showAll ? "Show only suitable models" : `Show ${hidden} other model(s)`}</button>}
        </div>
      )}
    </div>
  );
}

function RoleTest({ role }: { role: "text" | "vision" | "embedding" }) {
  const [r, setR] = useState<{ ok: boolean; label?: string; error?: string; response?: unknown; ms?: number } | null>(null);
  const [busy, setBusy] = useState(false);
  const name = { text: "Test scoring model", vision: "Test vision model", embedding: "Test embeddings" }[role];
  return (
    <div className="text-xs max-w-sm">
      <button className="btn-ghost" disabled={busy} onClick={async () => { setBusy(true); setR(null); try { setR(await api.post(`/api/llm/roles/${role}/test`)); } finally { setBusy(false); } }}>
        {busy ? "Calling… (local models can take a minute)" : name}</button>
      {r && (r.ok ? <div className="text-emerald-700 mt-1">✓ {r.label} · {r.ms} ms<pre className="text-slate-600 whitespace-pre-wrap">{JSON.stringify(r.response).slice(0, 240)}</pre></div>
        : <div className="text-rose-700 mt-1">{r.error}</div>)}
    </div>
  );
}

function ConnectionModal({ edit, kinds, onClose, onSaved }: { edit: (typeof EMPTY & { id?: number; key_set?: boolean }) | null; kinds: Record<string, Kind>; onClose: () => void; onSaved: () => void }) {
  const [f, setF] = useState(edit);
  const [probe, setProbe] = useState<Probe | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setF(edit); setProbe(null); setErr(null); }, [edit]);
  if (!f) return null;
  const k = kinds[f.kind];
  const set = (p: Partial<typeof EMPTY>) => { setF({ ...f, ...p }); setProbe(null); };
  async function test() {
    if (!f) return;
    setBusy(true); setErr(null);
    try { setProbe(await api.post<Probe>("/api/llm/probe", { ...f, name: f.name || "probe" })); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function save() {
    if (!f) return;
    setErr(null);
    try { f.id ? await api.patch(`/api/llm/connections/${f.id}`, f) : await api.post("/api/llm/connections", f); onSaved(); } catch (e) { setErr((e as Error).message); }
  }
  const presets: [string, Partial<typeof EMPTY>][] = [
    ["LiteLLM proxy", { kind: "openai_compatible", name: "LiteLLM", base_url: "http://localhost:4000" }],
    ["Ollama (local)", { kind: "ollama", name: "Ollama (local)", base_url: "http://localhost:11434" }],
    ["vLLM", { kind: "openai_compatible", name: "vLLM", base_url: "http://localhost:8000/v1" }],
    ["LM Studio", { kind: "openai_compatible", name: "LM Studio", base_url: "http://localhost:1234/v1" }],
    ["OpenRouter", { kind: "openai_compatible", name: "OpenRouter", base_url: "https://openrouter.ai/api/v1" }],
    ["Anthropic", { kind: "anthropic", name: "Anthropic", base_url: "" }],
    ["OpenAI", { kind: "openai", name: "OpenAI", base_url: "" }],
  ];
  return (
    <Modal open={!!edit} onClose={onClose} title={f.id ? `Edit connection: ${edit?.name}` : "Add connection"}>
      <div className="space-y-3">
        {!f.id && <div className="flex flex-wrap gap-1">{presets.map(([label, p]) => <button key={label} className="chip border border-line bg-white hover:bg-brand-50 px-2 py-1" onClick={() => set(p)}>{label}</button>)}</div>}
        <div className="grid grid-cols-2 gap-3">
          <div><label className="label">Name</label><input className="input" value={f.name} onChange={(e) => set({ name: e.target.value })} placeholder="e.g. LiteLLM prod" /></div>
          <div><label className="label">Type</label><select className="input" value={f.kind} onChange={(e) => set({ kind: e.target.value })}>{Object.entries(kinds).map(([id, kk]) => <option key={id} value={id}>{kk.label}</option>)}</select></div>
        </div>
        {f.kind !== "mock" && <>
          <div><label className="label">Base URL {k?.url_required && <span className="text-rose-600">*</span>}</label>
            <input className="input font-mono !text-xs" value={f.base_url} onChange={(e) => set({ base_url: e.target.value })} placeholder={k?.default_url || "https://…"} />
            <p className="text-xs text-muted mt-0.5">{k?.url_hint}</p></div>
          <div><label className="label">API key {f.id && edit?.key_set && <span className="normal-case text-emerald-700">· saved</span>}</label>
            <input className="input" type="password" autoComplete="new-password" value={f.api_key} onChange={(e) => set({ api_key: e.target.value, clear_api_key: false })}
              placeholder={edit?.key_set ? "•••••• (unchanged)" : k?.key_env ? `optional: falls back to ${k.key_env}` : "optional (e.g. LiteLLM master/virtual key)"} />
            {f.id && edit?.key_set && <label className="text-xs flex gap-1.5 mt-1 text-muted"><input type="checkbox" checked={f.clear_api_key} onChange={(e) => set({ clear_api_key: e.target.checked, api_key: "" })} /> Remove saved key</label>}</div>
          {f.kind === "azure" && <div><label className="label">API version</label><input className="input" value={f.api_version} onChange={(e) => set({ api_version: e.target.value })} placeholder="2024-10-21" /></div>}
          {f.kind !== "anthropic" && <div><label className="label">Structured output</label>
            <select className="input" value={f.json_mode} onChange={(e) => set({ json_mode: e.target.value })}>
              <option value="auto">Auto: strict JSON schema, fall back to JSON mode if the endpoint rejects it</option>
              <option value="json_schema">Strict JSON schema only</option>
              <option value="json_object">JSON mode (for servers/models without schema support)</option>
            </select></div>}
        </>}
        <label className="flex gap-2 text-sm"><input type="checkbox" checked={f.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Enabled</label>
        <div className="flex items-center gap-2">
          <button className="btn-ghost" onClick={test} disabled={busy}>{busy ? "Connecting…" : "Test connection"}</button>
          {probe && (probe.ok ? <span className="text-sm text-emerald-700">✓ {probe.models} models ({probe.vision_models} vision, {probe.embedding_models} embedding) · {probe.latency_ms} ms</span>
            : <span className="text-sm text-rose-700">{probe.error}</span>)}
        </div>
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button><button className="btn-primary" disabled={!f.name.trim()} onClick={save}>Save connection</button></div>
      </div>
    </Modal>
  );
}

interface Parallel {
  values: Record<string, number>;
  limits: Record<string, { label: string; min: number; max: number }>;
  in_use: Record<"text" | "vision" | "extract", { active: number; waiting: number; limit: number }>;
  throttled_15min: Record<string, number>;
}
const PARALLEL_HINTS: Record<string, string> = {
  parallel_ideas: "Ideas a shortlisting or re-score job works on at the same time.",
  parallel_docs: "Attachments of one idea that are fetched, converted and summarised side by side.",
  llm_max_concurrent: "Calls in flight to the scoring/wiki model across the whole server. Raise this for cloud APIs and LiteLLM; keep it at 1 or 2 for a single local Ollama GPU.",
  vision_max_concurrent: "Image and diagram descriptions in flight. Kept separate so images never hold up scoring.",
  extract_max_concurrent: "Document conversions at once. CPU and RAM bound. The Docling library converts one file at a time per server; docling-serve, MinerU and custom HTTP services can run several.",
  parallel_eval: "Final submissions the Phase 2 evaluator works on at once.",
};

function ParallelCard() {
  const [st, setSt] = useState<Parallel | null>(null);
  const [draft, setDraft] = useState<Record<string, number>>({});
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const dirty = useRef(false);
  const load = useCallback(() => api.get<Parallel>("/api/llm/parallel").then((r) => { setSt(r); if (!dirty.current) setDraft(r.values); }), []);
  useEffect(() => {
    load().catch((e) => setErr(e.message));
    const t = setInterval(() => { load().catch(() => {}); }, 3000);
    return () => clearInterval(t);
  }, [load]);
  if (!st) return null;
  async function save() {
    setErr(null); setMsg("");
    try { const r = await api.put<Parallel>("/api/llm/parallel", draft); dirty.current = false; setSt(r); setDraft(r.values); setMsg("Saved. Running jobs pick this up within a few seconds."); }
    catch (e) { setErr((e as Error).message); }
  }
  const throttled = (st.throttled_15min.text || 0) + (st.throttled_15min.vision || 0);
  const Gauge = ({ name, k }: { name: string; k: "text" | "vision" | "extract" }) => {
    const u = st.in_use[k];
    return (
      <div className="flex-1 min-w-[150px]">
        <div className="flex justify-between text-xs"><span>{name}</span><span className="tabular-nums text-muted">{u.active}/{u.limit}{u.waiting ? ` · ${u.waiting} waiting` : ""}</span></div>
        <div className="h-1.5 rounded-full bg-slate-100 overflow-hidden mt-1"><div className="h-full bg-brand-500 transition-all" style={{ width: `${Math.min(100, (u.active / Math.max(1, u.limit)) * 100)}%` }} /></div>
      </div>
    );
  };
  return (
    <div className="card p-4 space-y-4">
      <div><div className="font-semibold">Parallel processing</div>
        <p className="text-xs text-muted">How much AI work runs at the same time. Higher is faster until the model endpoint or this server becomes the bottleneck. Changes apply to running jobs within a few seconds.</p></div>
      <div className="flex flex-wrap gap-4 rounded-lg bg-slate-50 border border-line p-3">
        <Gauge name="Text-model calls" k="text" /><Gauge name="Vision calls" k="vision" /><Gauge name="Conversions" k="extract" />
      </div>
      {throttled > 0 && <p className="text-xs text-amber-700">The model provider asked us to slow down {throttled}× in the last 15 minutes (rate limit / overloaded). Calls are retried automatically, but lowering the simultaneous-call limits will usually finish sooner.</p>}
      <div className="grid md:grid-cols-2 gap-x-6 gap-y-3">
        {Object.entries(st.limits).map(([k, l]) => (
          <div key={k} className="grid grid-cols-[1fr_88px] gap-3 items-start">
            <div><label className="text-sm font-medium" htmlFor={`par-${k}`}>{l.label}</label><p className="text-xs text-muted">{PARALLEL_HINTS[k]}</p></div>
            <input id={`par-${k}`} className="input tabular-nums" type="number" min={l.min} max={l.max} value={draft[k] ?? ""}
              onChange={(e) => { dirty.current = true; setDraft({ ...draft, [k]: Number(e.target.value) }); }} />
          </div>))}
      </div>
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <div className="flex justify-end"><button className="btn-primary" onClick={save}>Save parallel settings</button></div>
    </div>
  );
}
