import { useEffect, useState } from "react";
import { Markdown } from "./ui";

/** The event theme as the teams' pages use it (see backend services/theme.py). */
export interface PageTheme {
  enabled: boolean; name: string; tagline: string; show_poster: boolean; show_band: boolean; poster_alt: string;
  primary: string; header_text: string; accent: string; background: string; surface: string; text: string; heading: string; link: string;
  radius: number; footer_md: string; font_css: string;
  /** image addresses (already resolved), or null */
  poster: string | null; logo: string | null;
}

const BASE = import.meta.env.BASE_URL.replace(/\/$/, "");

/** The public theme for the teams' pages; null until loaded or when the theme is off. */
export function usePublicTheme(): PageTheme | null {
  const [t, setT] = useState<PageTheme | null>(null);
  useEffect(() => {
    fetch(`${BASE}/api/public/theme`).then((r) => (r.ok ? r.json() : null)).then((j) => {
      if (!j?.enabled) return;
      setT({ ...j, poster: j.poster ? `${BASE}/api/public/theme/image/poster?v=${j.poster}` : null,
        logo: j.logo ? `${BASE}/api/public/theme/image/logo?v=${j.logo}` : null });
    }).catch(() => {});
  }, []);
  return t;
}

const hex = (s: string) => (/^#[0-9a-f]{6}$/i.test(s) ? s : "#000000");  // only ever put checked colours into CSS

/** Page colours and font for everything inside `.hrs-themed`. */
function ThemeStyles({ t }: { t: PageTheme }) {
  const r = Math.max(0, Math.min(24, Number(t.radius) || 0));
  const font = t.font_css.replace(/[^\w\s,'-]/g, "");
  const css = `
.hrs-themed { background:${hex(t.background)}; color:${hex(t.text)}; font-family:${font}; }
.hrs-themed .card { background:${hex(t.surface)}; border-radius:${r}px; }
.hrs-themed h1, .hrs-themed h2, .hrs-themed h3 { color:${hex(t.heading)}; }
.hrs-themed main a { color:${hex(t.link)}; }
.hrs-themed .btn-primary { background:${hex(t.primary)}; color:${hex(t.header_text)}; border-color:${hex(t.primary)}; }
.hrs-themed .btn-primary:hover { filter:brightness(1.1); }
.hrs-themed .theme-accent { background:${hex(t.accent)}; }
.hrs-themed .theme-chip { background:${hex(t.primary)}1a; color:${hex(t.heading)}; }
.hrs-themed .pub-tab-active { background:${hex(t.primary)}; color:${hex(t.header_text)}; }
.hrs-themed .task-tile-attention { border-color:${hex(t.primary)}66; background:${hex(t.primary)}0d; --tw-ring-color:${hex(t.primary)}33; }
.hrs-themed .task-icon { background:${hex(t.primary)}1a; color:${hex(t.primary)}; }`;
  return <style>{css}</style>;
}

/** Poster, header band with logo, name and tagline, accent bar: the top of a themed page. */
export function ThemeHeader({ t, fallbackName }: { t: PageTheme; fallbackName: string }) {
  const r = Math.max(0, Math.min(24, Number(t.radius) || 0));
  const name = t.name || fallbackName;
  const poster = t.show_poster && t.poster;
  return (
    <div className="overflow-hidden shadow-sm" style={{ borderRadius: r }}>
      {poster && <img src={t.poster!} alt={t.poster_alt || name || "Event poster"} className="block w-full h-auto" />}
      {t.show_band && (name || t.tagline) && (
        <div className="flex items-center gap-4 px-6 py-4" style={{ background: hex(t.primary), color: hex(t.header_text) }}>
          {t.logo && <img src={t.logo} alt="" className="h-12 w-auto max-w-[160px] object-contain" />}
          <div className="min-w-0">
            {name && <div className="text-xl font-bold leading-tight">{name}</div>}
            {t.tagline && <div className="text-sm opacity-85 mt-0.5">{t.tagline}</div>}
          </div>
        </div>)}
      <div className="theme-accent h-1" />
    </div>
  );
}

/** A team-facing page in the event theme (or the plain look when the theme is off). */
export function ThemedPage({ theme, title, children }: { theme: PageTheme | null; title: string; children: React.ReactNode }) {
  if (!theme) {
    return (
      <div className="min-h-full">
        <header className="border-b border-line bg-white"><div className="max-w-4xl mx-auto px-4 py-3 font-semibold">{title}</div></header>
        <main className="max-w-4xl mx-auto p-4 space-y-4">{children}</main>
      </div>
    );
  }
  return (
    <div className="hrs-themed min-h-full">
      <ThemeStyles t={theme} />
      <div className="max-w-4xl mx-auto px-4 pt-5"><ThemeHeader t={theme} fallbackName={title} /></div>
      <main className="max-w-4xl mx-auto p-4 space-y-4">{children}</main>
      {theme.footer_md && <footer className="max-w-4xl mx-auto px-4 pb-8 text-xs opacity-75"><Markdown>{theme.footer_md}</Markdown></footer>}
    </div>
  );
}
