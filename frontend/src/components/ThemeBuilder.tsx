import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { EmailFrame } from "./EmailTemplateEditor";
import { ThemedPage, type PageTheme } from "./Theme";
import { ErrorNote } from "./ui";

interface Theme {
  enabled: boolean; name: string; tagline: string; show_poster: boolean; show_band: boolean; poster_alt: string;
  font: string; radius: number; button_links: boolean; email_full_bg: boolean; email_width: number; footer_md: string;
  primary: string; header_text: string; accent: string; background: string; surface: string; text: string; heading: string; link: string;
}
interface ImgMeta { mime: string; w: number; h: number; size: number; hash: string }
interface Resp {
  theme: Theme; images: Record<string, ImgMeta>; warnings: string[]; hackathon_name: string;
  presets: Record<string, Record<string, string>>; fonts: Record<string, { label: string; css: string }>;
}
type ColorKey = "primary" | "header_text" | "accent" | "background" | "surface" | "text" | "heading" | "link";
const COLOR_FIELDS: [ColorKey, string, string][] = [
  ["primary", "Main colour", "Header band and buttons"], ["header_text", "On main colour", "Text on the header band and buttons"],
  ["accent", "Accent", "The thin bar under the header, quote marks"], ["background", "Background", "Around the team page (and the email, if filled)"],
  ["surface", "Card", "Behind the text"], ["text", "Text", "Body text"], ["heading", "Headings", "Titles in the message"], ["link", "Links", "Links in the text"],
];
const HEX = /^#[0-9a-f]{6}$/i;
const kb = (n: number) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} KB`);

/** Admin → Theme: the look of every email and of the teams' pages, with live previews. */
export function ThemeBuilder({ eventLabel }: { eventLabel: Record<string, string> }) {
  const [r, setR] = useState<Resp | null>(null);
  const [t, setT] = useState<Theme | null>(null);
  const [urls, setUrls] = useState<Record<string, string>>({});
  const [events, setEvents] = useState<string[]>([]);
  const [event, setEvent] = useState("");
  const [view, setView] = useState<"email" | "page">("email");
  const [mobile, setMobile] = useState(false);
  const [pv, setPv] = useState<{ html: string; subject: string; warnings: string[] } | null>(null);
  const [testTo, setTestTo] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState("");

  useEffect(() => {
    api.get<Resp>("/api/theme").then((x) => { setR(x); setT(x.theme); }).catch((e) => setErr(e.message));
    api.get<{ events: string[] }>("/api/email/config").then((x) => setEvents(x.events)).catch(() => {});
  }, []);
  // images are shown from the admin endpoint (the public one only serves them while the theme is on)
  const imgKey = JSON.stringify(r?.images ?? {});
  useEffect(() => {
    if (!r) return;
    const made: string[] = [];
    Promise.all(Object.keys(r.images).map(async (k) => {
      const blob = await api.get<Blob>(`/api/theme/image/${k}?v=${r.images[k].hash}`);
      const u = URL.createObjectURL(blob); made.push(u); return [k, u] as const;
    })).then((pairs) => setUrls(Object.fromEntries(pairs))).catch(() => {});
    return () => made.forEach((u) => URL.revokeObjectURL(u));
  }, [imgKey]); // eslint-disable-line react-hooks/exhaustive-deps
  // live email preview of the unsaved theme
  useEffect(() => {
    if (!t || view !== "email") return;
    const h = setTimeout(() => {
      api.post<{ html: string; subject: string; warnings: string[] }>("/api/theme/preview", { theme: t, event })
        .then(setPv).catch((e) => setErr(e.message));
    }, 300);
    return () => clearTimeout(h);
  }, [t, event, view, imgKey]);

  const pageTheme = useMemo<PageTheme | null>(() => (t && r ? {
    ...t, enabled: true, name: t.name || r.hackathon_name, font_css: r.fonts[t.font]?.css ?? "Arial,sans-serif",
    poster: urls.poster ?? null, logo: urls.logo ?? null,
  } : null), [t, r, urls]);

  if (!r || !t) return <ErrorNote error={err} />;
  const set = (p: Partial<Theme>) => { setT({ ...t, ...p }); setMsg(""); };
  const dirty = JSON.stringify(t) !== JSON.stringify(r.theme);
  const warnings = pv?.warnings ?? r.warnings;

  async function save(extra: Partial<Theme> = {}) {
    setErr(null); setMsg("");
    try { const x = await api.put<Resp>("/api/theme", { ...t, ...extra }); setR(x); setT(x.theme); setMsg("Theme saved."); return true; }
    catch (e) { setErr((e as Error).message); return false; }
  }
  async function upload(kind: string, f: File) {
    setBusy(kind); setErr(null);
    try {
      const fd = new FormData(); fd.append("file", f);
      const x = await api.post<{ images: Record<string, ImgMeta> }>(`/api/theme/image/${kind}`, fd);
      setR({ ...r!, images: x.images });
    } catch (e) { setErr((e as Error).message); } finally { setBusy(""); }
  }
  async function removeImage(kind: string) {
    try { const x = await api.del<{ images: Record<string, ImgMeta> }>(`/api/theme/image/${kind}`); setR({ ...r!, images: x.images }); }
    catch (e) { setErr((e as Error).message); }
  }
  async function sendTest() {
    setBusy("test"); setErr(null); setMsg("");
    try { if (await save()) { await api.post("/api/email/test", { to: testTo }); setMsg(`Test email sent to ${testTo}.`); } }
    catch (e) { setErr((e as Error).message); } finally { setBusy(""); }
  }

  return (
    <div className="space-y-4">
      <div className={`card p-4 flex flex-wrap items-center justify-between gap-3 ${t.enabled ? "border-emerald-300" : ""}`}>
        <div>
          <div className="font-semibold">Theme is {r.theme.enabled ? <span className="text-emerald-700">ON</span> : <span className="text-slate-500">OFF</span>}</div>
          <p className="text-xs text-muted">When on, every email (decisions, links, codes, confirmations, custom emails) and the teams' pages use this look.
            When off, emails are plain, as before. Previews on this page always show the theme.</p>
        </div>
        <button className={r.theme.enabled ? "btn-danger" : "btn-success"} onClick={() => save({ enabled: !r.theme.enabled })}>
          {r.theme.enabled ? "Turn theme off" : dirty ? "Save and turn on" : "Turn theme on"}</button>
      </div>

      <div className="grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.15fr)] gap-4 items-start">
        <div className="space-y-4">
          <Section title="Start from a palette">
            <div className="flex flex-wrap gap-2">{Object.entries(r.presets).map(([k, p]) => (
              <button key={k} className="border border-line rounded-lg px-2.5 py-1.5 text-sm flex items-center gap-2 hover:border-brand-500"
                onClick={() => set(Object.fromEntries(COLOR_FIELDS.map(([c]) => [c, p[c]])) as Partial<Theme>)}>
                <span className="flex">{(["primary", "accent", "background"] as const).map((c) => <span key={c} className="w-4 h-4 rounded-full border border-white -ml-1 first:ml-0" style={{ background: p[c] }} />)}</span>{p.label}</button>))}</div>
          </Section>

          <Section title="Header">
            <div className="grid sm:grid-cols-2 gap-3">
              <div><label className="label">Event name</label><input className="input" value={t.name} placeholder={r.hackathon_name} onChange={(e) => set({ name: e.target.value })} /></div>
              <div><label className="label">Tagline</label><input className="input" value={t.tagline} placeholder="Build what matters" onChange={(e) => set({ tagline: e.target.value })} /></div>
            </div>
            <div className="flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2"><input type="checkbox" checked={t.show_poster} onChange={(e) => set({ show_poster: e.target.checked })} /> Show the poster</label>
              <label className="flex items-center gap-2"><input type="checkbox" checked={t.show_band} onChange={(e) => set({ show_band: e.target.checked })} /> Show the name band (with logo)</label>
            </div>
            <ImagePick kind="poster" label="Poster" hint="Shown across the top of every email, at the email width. A wide image (about 3:1, e.g. 1200 × 400) works best. Resized and compressed for you."
              meta={r.images.poster} url={urls.poster} busy={busy === "poster"} onPick={(f) => upload("poster", f)} onRemove={() => removeImage("poster")} />
            {r.images.poster && <div><label className="label">Poster text for readers whose images are off</label>
              <input className="input" value={t.poster_alt} placeholder={t.name || r.hackathon_name} onChange={(e) => set({ poster_alt: e.target.value })} /></div>}
            <ImagePick kind="logo" label="Logo" hint="Shown in the name band, 48 px high. PNG with a transparent background looks best."
              meta={r.images.logo} url={urls.logo} busy={busy === "logo"} onPick={(f) => upload("logo", f)} onRemove={() => removeImage("logo")} />
          </Section>

          <Section title="Colours">
            <div className="grid sm:grid-cols-2 gap-x-4 gap-y-2">{COLOR_FIELDS.map(([k, label, hint]) => (
              <ColorInput key={k} label={label} hint={hint} value={t[k]} onChange={(v) => set({ [k]: v } as Partial<Theme>)} />))}</div>
            {warnings.length > 0 ? <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900 space-y-0.5">{warnings.map((w) => <div key={w}>⚠ {w}</div>)}</div>
              : <div className="text-xs text-emerald-700">✓ All text is easy to read on its background.</div>}
          </Section>

          <Section title="Text & shape">
            <div className="grid sm:grid-cols-2 gap-3">
              <div><label className="label">Font</label>
                <select className="input" value={t.font} onChange={(e) => set({ font: e.target.value })}>
                  {Object.entries(r.fonts).map(([k, f]) => <option key={k} value={k}>{f.label}</option>)}</select>
                <p className="text-xs text-muted mt-0.5" style={{ fontFamily: r.fonts[t.font]?.css }}>Fonts every mail app has, so emails look the same everywhere.</p></div>
              <div><label className="label">Rounded corners: {t.radius}px</label>
                <input type="range" min={0} max={24} value={t.radius} className="w-full" onChange={(e) => set({ radius: Number(e.target.value) })} /></div>
            </div>
            <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={t.button_links} onChange={(e) => set({ button_links: e.target.checked })} />
              <span>Show a link alone on its line as a button<br /><span className="text-xs text-muted">e.g. the submission link. The address is still shown under the button, to copy.</span></span></label>
            <div><label className="label">Email width: {t.email_width}px{t.email_width === 600 ? " (classic)" : t.email_width <= 680 ? "" : " (wide)"}</label>
              <input type="range" min={560} max={760} step={10} value={t.email_width} className="w-full" onChange={(e) => set({ email_width: Number(e.target.value) })} />
              <p className="text-xs text-muted">600 px fits every mail app. Up to about 680 px still fits Outlook's reading pane; wider emails may scroll sideways there. Phones shrink the email to fit either way.</p></div>
            <label className="flex gap-2 items-start text-sm"><input type="checkbox" className="mt-1" checked={t.email_full_bg} onChange={(e) => set({ email_full_bg: e.target.checked })} />
              <span>Fill the whole email width with the background colour<br /><span className="text-xs text-muted">Off: the email is just the poster-wide card, centred on the reader's own mail background.</span></span></label>
            <div><label className="label">Footer (Markdown)</label>
              <textarea className="input" rows={3} value={t.footer_md} placeholder={"Organised by the AI Office · [Hackathon site](https://…)\nQuestions? hackathon@yourcompany.com"} onChange={(e) => set({ footer_md: e.target.value })} /></div>
          </Section>

          <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
          <div className="flex flex-wrap items-center justify-end gap-2">
            {dirty && <span className="text-xs text-amber-700 mr-auto">Unsaved changes</span>}
            <input className="input !w-56" placeholder="test@yourcompany.com" value={testTo} onChange={(e) => setTestTo(e.target.value)} />
            <button className="btn-ghost" disabled={!testTo || busy === "test"} title="Saves the theme, then sends a test email (with the theme if it is on)" onClick={sendTest}>{busy === "test" ? "Sending…" : "Send test email"}</button>
            <button className="btn-primary" disabled={!dirty} onClick={() => save()}>Save theme</button>
          </div>
        </div>

        <div className="card p-3 space-y-2 lg:sticky lg:top-4">
          <div className="flex flex-wrap items-center gap-1">
            <button className={`tab ${view === "email" ? "tab-active" : ""}`} onClick={() => setView("email")}>Email</button>
            <button className={`tab ${view === "page" ? "tab-active" : ""}`} onClick={() => setView("page")}>Team page</button>
            <span className="ml-auto flex gap-1">
              <button className={`tab ${!mobile ? "tab-active" : ""}`} onClick={() => setMobile(false)}>Desktop</button>
              <button className={`tab ${mobile ? "tab-active" : ""}`} onClick={() => setMobile(true)}>Phone</button></span>
          </div>
          {view === "email" ? <>
            <div className="flex items-center gap-2">
              <select className="input !py-1 text-sm" value={event} onChange={(e) => setEvent(e.target.value)}>
                <option value="">Sample message</option>
                {events.map((e) => <option key={e} value={e}>{eventLabel[e] || e} (your template)</option>)}</select>
            </div>
            {pv && <div className="text-xs text-muted truncate">Subject: <span className="text-slate-700">{pv.subject}</span></div>}
            <div className={`mx-auto border border-line rounded-lg overflow-hidden ${mobile ? "w-[375px] max-w-full" : "w-full"}`}>
              {pv ? <EmailFrame html={pv.html} className="h-[40rem]" /> : <div className="h-[40rem]" />}</div>
          </> : pageTheme && (
            <div className={`mx-auto border border-line rounded-lg overflow-auto h-[44rem] ${mobile ? "w-[375px] max-w-full" : "w-full"}`}>
              <ThemedPage theme={pageTheme} title="AI Hackathon">
                <div className="card p-6"><div className="text-xs opacity-60 font-mono">HACK-1001 · Team Support</div>
                  <h1 className="text-xl font-semibold mt-1">Review your idea</h1>
                  <p className="text-sm opacity-80 mt-1">Hi Asha! Please check the details of <b>Smart ticket routing</b> and update anything that has changed.</p></div>
                <div className="card p-6 space-y-3"><div className="font-semibold text-lg">Your idea</div>
                  <div><div className="label">Team members</div><textarea className="input" rows={2} readOnly value={"Isabel Cruz (E1001)\nFarid Khan (E1002)"} /></div>
                  <div><div className="label">Problem statement</div><div className="text-sm">Support agents read and route 3,000 tickets a day by hand.</div></div>
                  <p className="text-sm">Questions? <a href="#preview" onClick={(e) => e.preventDefault()}>Contact the organisers</a></p>
                  <div className="flex justify-end"><button className="btn-primary" type="button">Save changes</button></div></div>
              </ThemedPage>
            </div>)}
          <p className="text-[11px] text-muted">Emails use a {t.email_width} px table layout with inline styles and solid colours, so they look right in Outlook, Gmail and phone mail apps. The poster and logo travel inside each email, so they show without "download images".</p>
        </div>
      </div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return <div className="card p-4 space-y-3"><div className="font-semibold">{title}</div>{children}</div>;
}

function ColorInput({ label, hint, value, onChange }: { label: string; hint: string; value: string; onChange: (v: string) => void }) {
  const [txt, setTxt] = useState(value);
  useEffect(() => setTxt(value), [value]);
  return (
    <div className="flex items-center gap-2" title={hint}>
      <input type="color" className="h-8 w-10 rounded border border-line cursor-pointer bg-white p-0.5" value={HEX.test(value) ? value : "#000000"} onChange={(e) => onChange(e.target.value)} />
      <input className="input !w-24 font-mono !text-xs !py-1" value={txt} maxLength={7}
        onChange={(e) => { setTxt(e.target.value); if (HEX.test(e.target.value)) onChange(e.target.value.toLowerCase()); }} />
      <div className="min-w-0"><div className="text-sm leading-tight">{label}</div><div className="text-[11px] text-muted leading-tight truncate">{hint}</div></div>
    </div>
  );
}

function ImagePick({ kind, label, hint, meta, url, busy, onPick, onRemove }: {
  kind: string; label: string; hint: string; meta?: ImgMeta; url?: string; busy: boolean; onPick: (f: File) => void; onRemove: () => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <div className="flex items-start gap-3">
      <div className={`shrink-0 border border-line rounded-lg bg-slate-50 flex items-center justify-center overflow-hidden ${kind === "poster" ? "w-40 h-20" : "w-20 h-20"}`}>
        {url ? <img src={url} alt="" className="max-w-full max-h-full object-contain" /> : <span className="text-xs text-muted">No {label.toLowerCase()}</span>}</div>
      <div className="min-w-0 flex-1 space-y-1">
        <div className="text-sm font-medium">{label}</div>
        <p className="text-xs text-muted">{hint}</p>
        {meta && <p className="text-xs text-muted">{meta.w} × {meta.h} px · {kb(meta.size)}{meta.size > 400_000 ? <span className="text-amber-700"> · large: some mail servers limit message size</span> : ""}</p>}
        <div className="flex gap-2">
          <button className="btn-ghost !py-1" disabled={busy} onClick={() => ref.current?.click()}>{busy ? "Uploading…" : meta ? "Replace" : "Upload"}</button>
          {meta && <button className="btn-ghost !py-1" onClick={onRemove}>Remove</button>}
          <input ref={ref} type="file" className="hidden" accept="image/png,image/jpeg,image/webp,image/gif" onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) onPick(f); }} />
        </div>
      </div>
    </div>
  );
}
