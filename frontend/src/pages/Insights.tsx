import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { canReview, isAdmin, useAuth } from "../auth";
import { ChartView, fieldCatalog, labelOf, LINE_COLORS, STARTERS, type Agg, type ChartSpec, type ChartType, type Field, type RefLine } from "../components/charts";
import { ErrorNote, Modal, Spinner } from "../components/ui";
import { ideasLink, QUICK, type RowFilter } from "../filters";
import type { Criterion, IdeaRow } from "../types";

export interface SavedChart { id: number; name: string; state: ChartSpec; shared: boolean; mine: boolean; owner: string }

/** Rows, fields, quota and saved charts: shared by the Insights page and the Dashboard. */
export function useInsights() {
  const [rows, setRows] = useState<IdeaRow[] | null>(null);
  const [crits, setCrits] = useState<Criterion[]>([]);
  const [quota, setQuota] = useState(0);
  const [charts, setCharts] = useState<SavedChart[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const reloadCharts = useCallback(() => api.get<SavedChart[]>("/api/views?page=insights").then(setCharts), []);
  useEffect(() => {
    Promise.all([api.get<IdeaRow[]>("/api/ideas"), api.get<Criterion[]>("/api/rubric/1"), api.get<{ values: Record<string, unknown> }>("/api/settings")])
      .then(([r, c, s]) => { setRows(r); setCrits(c.filter((x) => (x as unknown as { active: boolean }).active !== false)); setQuota(Number(s.values.shortlist_quota) || 0); })
      .catch((e) => setErr(e.message));
    reloadCharts().catch(() => {});
  }, [reloadCharts]);
  const fields = useMemo(() => fieldCatalog(crits), [crits]);
  return { rows, fields, quota, charts, reloadCharts, err };
}

export function useDrill() {
  const nav = useNavigate();
  return {
    onDrill: (fs: RowFilter[], scope?: string) => nav(ideasLink(fs, scope && scope !== "all" ? scope : undefined)),
    onOpenIdea: (id: number) => nav(`/ideas/${id}`),
  };
}

export default function Insights() {
  const { user } = useAuth();
  const { rows, fields, quota, charts, reloadCharts, err } = useInsights();
  const drill = useDrill();
  const [edit, setEdit] = useState<{ id?: number; spec: ChartSpec; shared: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (err) return <div className="p-6"><ErrorNote error={err} /></div>;
  if (!rows) return <Spinner />;

  async function togglePin(c: SavedChart) {
    try { await api.patch(`/api/views/${c.id}`, { state: { ...c.state, pinned: !c.state.pinned } }); reloadCharts(); } catch (e) { setError((e as Error).message); }
  }
  async function remove(c: SavedChart) {
    try { await api.del(`/api/views/${c.id}`); reloadCharts(); } catch (e) { setError((e as Error).message); }
  }

  return (
    <div className="p-5 space-y-4 max-w-[1500px]">
      <div className="flex items-end justify-between gap-3 flex-wrap">
        <div><h1 className="text-xl font-semibold">Insights</h1>
          <p className="text-sm text-muted">Build your own charts over all {rows.length} ideas. Click a bar, bin or cell to open exactly those ideas in Shortlisting; click a dot to open the idea. Pin a chart to show it on the Dashboard.</p></div>
        <button className="btn-primary" onClick={() => setEdit({ spec: { title: "New chart", type: "histogram", x: "ai_score", bin: 5, scope: "all", lines: [] }, shared: false })}>+ New chart</button>
      </div>
      <ErrorNote error={error} />

      {charts.length > 0 && <>
        <div className="label !mb-0">Saved charts</div>
        <div className="grid xl:grid-cols-2 gap-4">
          {charts.map((c) => (
            <ChartCard key={c.id} spec={c.state} rows={rows} fields={fields} quota={quota} {...drill}
              badge={<>{c.state.pinned && <span className="chip bg-brand-50 text-brand-700">on dashboard</span>}{c.shared && <span className="chip bg-slate-100 text-slate-600">shared{c.mine ? "" : ` by ${c.owner}`}</span>}</>}
              actions={<>
                <button className="btn-ghost !py-0.5 !text-xs" onClick={() => togglePin(c)} disabled={!c.mine && !isAdmin(user)}>{c.state.pinned ? "Unpin" : "Pin to dashboard"}</button>
                {(c.mine || isAdmin(user)) && <button className="btn-ghost !py-0.5 !text-xs" onClick={() => setEdit({ id: c.id, spec: c.state, shared: c.shared })}>Edit</button>}
                {!c.mine && !isAdmin(user) && <button className="btn-ghost !py-0.5 !text-xs" onClick={() => setEdit({ spec: { ...c.state, title: `${c.state.title} (copy)`, pinned: false }, shared: false })}>Copy</button>}
                {(c.mine || isAdmin(user)) && <button className="btn-ghost !py-0.5 !text-xs !text-rose-700" onClick={() => remove(c)}>Delete</button>}
              </>} />))}
        </div>
      </>}

      <div className="label !mb-0">Starter charts <span className="normal-case font-normal text-muted">· customise any of these and save your own version</span></div>
      <div className="grid xl:grid-cols-2 gap-4">
        {STARTERS.map((s) => (
          <ChartCard key={s.title} spec={s} rows={rows} fields={fields} quota={quota} {...drill}
            actions={<button className="btn-ghost !py-0.5 !text-xs" onClick={() => setEdit({ spec: { ...s }, shared: false })}>Customise</button>} />))}
      </div>

      {edit && <ChartBuilder initial={edit} rows={rows} fields={fields} quota={quota} canShare={canReview(user)}
        onClose={() => setEdit(null)} onSaved={() => { setEdit(null); reloadCharts(); }} />}
    </div>
  );
}

export function ChartCard({ spec, rows, fields, quota, actions, badge, onDrill, onOpenIdea, height }: {
  spec: ChartSpec; rows: IdeaRow[]; fields: Field[]; quota: number; actions?: React.ReactNode; badge?: React.ReactNode; height?: number;
  onDrill?: (fs: RowFilter[], scope?: string) => void; onOpenIdea?: (id: number) => void;
}) {
  const scope = QUICK.find((q) => q.key === (spec.scope || "all"));
  return (
    <div className="card p-4 min-w-0">
      <div className="flex items-start justify-between gap-2 mb-1">
        <div className="min-w-0"><div className="font-medium text-sm truncate">{spec.title}</div>
          <div className="text-xs text-muted flex gap-1.5 flex-wrap items-center">{describeSpec(spec, fields)}{scope && scope.key !== "all" && <span>· {scope.label}</span>}{badge}</div></div>
        <div className="flex gap-1 shrink-0">{actions}</div>
      </div>
      {spec.note && <p className="text-xs text-slate-600 mb-1">{spec.note}</p>}
      <ChartView spec={spec} rows={rows} fields={fields} quota={quota} height={height ?? 260} onDrill={onDrill} onOpenIdea={onOpenIdea} />
    </div>
  );
}

function describeSpec(s: ChartSpec, f: Field[]) {
  const x = labelOf(f, s.x), y = labelOf(f, s.y), g = s.groupBy ? ` by ${labelOf(f, s.groupBy)}` : "";
  switch (s.type) {
    case "histogram": return `Histogram of ${x}, bins of ${s.bin ?? 5}${g}`;
    case "cdf": return `Cumulative ${s.percent || s.groupBy ? "%" : "count"} of ${x}${g}`;
    case "bar": return `${(s.agg ?? "count") === "count" ? "Count" : `${s.agg} ${y}`} per ${x}${g}`;
    case "scatter": return `${y} vs ${x}${g}`;
    default: return `${x} × ${labelOf(f, s.groupBy)}${(s.agg ?? "count") !== "count" ? ` (${s.agg} ${y})` : ""}`;
  }
}

const TYPES: { key: ChartType; label: string; hint: string }[] = [
  { key: "histogram", label: "Histogram", hint: "How a number is distributed (e.g. count vs AI score)" },
  { key: "cdf", label: "Cumulative (CDF)", hint: "How many ideas are at or below each value; good for picking a cut-off" },
  { key: "bar", label: "Bar", hint: "Count or average of a number per category" },
  { key: "scatter", label: "Scatter", hint: "Two numbers against each other, one dot per idea" },
  { key: "crosstab", label: "Cross-tab heatmap", hint: "Category × category counts" },
];

function ChartBuilder({ initial, rows, fields, quota, canShare, onClose, onSaved }: {
  initial: { id?: number; spec: ChartSpec; shared: boolean }; rows: IdeaRow[]; fields: Field[]; quota: number; canShare: boolean;
  onClose: () => void; onSaved: () => void;
}) {
  const [s, setS] = useState<ChartSpec>(initial.spec);
  const [shared, setShared] = useState(initial.shared);
  const [err, setErr] = useState<string | null>(null);
  const set = (p: Partial<ChartSpec>) => setS({ ...s, ...p });
  const num = fields.filter((f) => f.kind === "num"), cat = fields.filter((f) => f.kind === "cat");
  const xFields = s.type === "bar" || s.type === "crosstab" ? cat : num;
  const changeType = (t: ChartType) => {
    const needCat = t === "bar" || t === "crosstab";
    const xOk = fields.find((f) => f.key === s.x)?.kind === (needCat ? "cat" : "num");
    setS({ ...s, type: t, x: xOk ? s.x : needCat ? "cluster_label" : "ai_score",
      y: t === "scatter" ? s.y ?? "panel_avg" : s.y, groupBy: t === "crosstab" ? s.groupBy ?? "final_decision" : s.groupBy });
  };
  const lines = s.lines ?? [];
  const setLine = (i: number, p: Partial<RefLine>) => set({ lines: lines.map((l, j) => (j === i ? { ...l, ...p } : l)) });

  async function save(asNew: boolean) {
    setErr(null);
    const body = { name: s.title.trim() || "Chart", state: s, shared, page: "insights" };
    try {
      if (initial.id && !asNew) await api.patch(`/api/views/${initial.id}`, { name: body.name, state: s, shared });
      else await api.post("/api/views", body);
      onSaved();
    } catch (e) { setErr((e as Error).message); }
  }

  const Sel = ({ label, value, onChange, opts, blank }: { label: string; value?: string; onChange: (v: string | undefined) => void; opts: Field[]; blank?: string }) => (
    <div><label className="label">{label}</label>
      <select className="input" value={value ?? ""} onChange={(e) => onChange(e.target.value || undefined)}>
        {blank && <option value="">{blank}</option>}
        {opts.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
      </select></div>
  );

  return (
    <Modal open onClose={onClose} title={initial.id ? "Edit chart" : "New chart"} wide>
      <div className="grid lg:grid-cols-[320px_1fr] gap-5">
        <div className="space-y-3">
          <div><label className="label">Title</label><input className="input" value={s.title} onChange={(e) => set({ title: e.target.value })} /></div>
          <div><label className="label">Chart type</label>
            <div className="grid grid-cols-1 gap-1">{TYPES.map((t) => (
              <label key={t.key} className={`flex items-start gap-2 rounded-md border px-2 py-1.5 text-sm cursor-pointer ${s.type === t.key ? "border-brand-400 bg-brand-50/50" : "border-line"}`}>
                <input type="radio" className="mt-1" checked={s.type === t.key} onChange={() => changeType(t.key)} />
                <span><b className="font-medium">{t.label}</b><span className="block text-xs text-muted">{t.hint}</span></span></label>))}</div></div>
          <div><label className="label">Which ideas</label>
            <select className="input" value={s.scope ?? "all"} onChange={(e) => set({ scope: e.target.value })}>
              {QUICK.map((q) => <option key={q.key} value={q.key}>{q.label}</option>)}</select></div>
          <Sel label={s.type === "bar" || s.type === "crosstab" ? "Category (rows)" : "X: number"} value={s.x} onChange={(v) => v && set({ x: v })} opts={xFields} />
          {(s.type === "bar" || s.type === "crosstab") && <div className="grid grid-cols-2 gap-2">
            <div><label className="label">Value</label>
              <select className="input" value={s.agg ?? "count"} onChange={(e) => set({ agg: e.target.value as Agg, y: e.target.value === "count" ? s.y : s.y ?? "ai_score" })}>
                {["count", "avg", "median", "sum", "min", "max"].map((a) => <option key={a}>{a}</option>)}</select></div>
            {(s.agg ?? "count") !== "count" && <Sel label="of" value={s.y} onChange={(v) => set({ y: v })} opts={num} />}
          </div>}
          {s.type === "scatter" && <Sel label="Y: number" value={s.y} onChange={(v) => set({ y: v })} opts={num} />}
          <Sel label={s.type === "crosstab" ? "Columns" : "Split / colour by"} value={s.groupBy} onChange={(v) => set({ groupBy: v })} opts={cat} blank={s.type === "crosstab" ? undefined : "(none)"} />
          {(s.type === "histogram" || s.type === "cdf") && <div className="grid grid-cols-2 gap-2 items-end">
            <div><label className="label">Bin width</label><input className="input" type="number" min={0.1} step={0.5} value={s.bin ?? 5} onChange={(e) => set({ bin: Number(e.target.value) || 5 })} /></div>
            {s.type === "cdf" && <label className="flex gap-2 text-sm pb-2"><input type="checkbox" checked={!!s.percent} onChange={(e) => set({ percent: e.target.checked })} /> Show as %</label>}
          </div>}
          {s.type === "scatter" && <label className="flex gap-2 text-sm"><input type="checkbox" checked={!!s.diagonal} onChange={(e) => set({ diagonal: e.target.checked })} /> Draw y = x line</label>}
          {s.type !== "crosstab" && <div>
            <div className="flex justify-between items-end"><label className="label">Threshold lines</label>
              <span className="text-xs space-x-2">
                {s.x === "ai_score" || s.type === "bar" ? <button className="underline" onClick={() => set({ lines: [...lines, { value: "quota", label: "Quota cut", color: "#e11d48" }] })}>+ quota cut</button> : null}
                <button className="underline" onClick={() => set({ lines: [...lines, { value: 50, label: "Line", color: LINE_COLORS[lines.length % LINE_COLORS.length] }] })}>+ line</button></span></div>
            {lines.map((l, i) => (
              <div key={i} className="flex gap-1.5 mb-1 items-center">
                {l.value === "quota" ? <span className="input !w-20 text-xs text-muted" title="The score of the last idea inside the shortlist quota">quota</span>
                  : <input className="input !w-20" type="number" value={l.value} onChange={(e) => setLine(i, { value: Number(e.target.value) })} />}
                <input className="input flex-1" value={l.label} onChange={(e) => setLine(i, { label: e.target.value })} />
                <input type="color" className="h-8 w-8 rounded border border-line" value={l.color} onChange={(e) => setLine(i, { color: e.target.value })} />
                <button className="btn-ghost !px-1.5" onClick={() => set({ lines: lines.filter((_, j) => j !== i) })}>✕</button>
              </div>))}
          </div>}
          <div><label className="label">Note (optional)</label><input className="input" value={s.note ?? ""} onChange={(e) => set({ note: e.target.value })} placeholder="What should readers look for?" /></div>
          <div className="space-y-1">
            <label className="flex gap-2 text-sm"><input type="checkbox" checked={!!s.pinned} onChange={(e) => set({ pinned: e.target.checked })} /> Show on my Dashboard</label>
            {canShare && <label className="flex gap-2 text-sm"><input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} /> Share with all reviewers{s.pinned ? " (also on their Dashboard)" : ""}</label>}
          </div>
        </div>
        <div className="min-w-0 space-y-3">
          <div className="text-xs text-muted">Live preview · {labelOf(fields, s.x)}{s.y && (s.type === "scatter" || (s.agg ?? "count") !== "count") ? ` / ${labelOf(fields, s.y)}` : ""}</div>
          <div className="border border-line rounded-lg p-3"><ChartView spec={s} rows={rows} fields={fields} quota={quota} height={360} /></div>
          <ErrorNote error={err} />
          <div className="flex justify-end gap-2">
            <button className="btn-ghost" onClick={onClose}>Cancel</button>
            {initial.id && <button className="btn-ghost" onClick={() => save(true)}>Save as new</button>}
            <button className="btn-primary" onClick={() => save(false)}>{initial.id ? "Save changes" : "Save chart"}</button>
          </div>
        </div>
      </div>
    </Modal>
  );
}
