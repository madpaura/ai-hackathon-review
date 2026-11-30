/**
 * Custom charts over the idea rows (Insights page and charts pinned to the Dashboard).
 * Everything is computed in the browser from /api/ideas, so a chart always reflects the grid.
 * Clicking a bar, bin, cell or point opens the Shortlisting grid filtered to those ideas.
 */
import { useMemo, useRef } from "react";
import {
  Bar, BarChart, CartesianGrid, ComposedChart, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer,
  Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis,
} from "recharts";
import { eq, FIELD_LABELS, QUICK, range, type RowFilter } from "../filters";
import type { Criterion, IdeaRow } from "../types";

export type ChartType = "histogram" | "cdf" | "bar" | "scatter" | "crosstab";
export type Agg = "count" | "avg" | "median" | "sum" | "min" | "max";
export interface RefLine { value: number | "quota"; label: string; color: string }
export interface ChartSpec {
  title: string; type: ChartType; x: string; y?: string; agg?: Agg; groupBy?: string; bin?: number;
  percent?: boolean; lines?: RefLine[]; scope?: string; diagonal?: boolean; pinned?: boolean; note?: string;
}
export interface Field { key: string; label: string; kind: "num" | "cat" }

export const PALETTE = ["#3b6cf6", "#059669", "#f59e0b", "#e11d48", "#7c3aed", "#0891b2", "#ea580c", "#65a30d", "#db2777", "#475569",
  "#14b8a6", "#a16207", "#6366f1", "#84cc16", "#f43f5e", "#0ea5e9", "#d946ef", "#78716c"];
export const LINE_COLORS = ["#16a34a", "#eab308", "#7c3aed", "#0891b2", "#0f172a", "#e11d48"];

const SCALE_100 = new Set(["ai_score", "panel_avg", "percentile", "p2_ai_score", "ai_confidence", "theme_confidence"]);
const NUM_FIELDS = ["ai_score", "panel_avg", "ai_human_gap", "percentile", "ai_confidence", "z_score", "rank_overall", "reviews_count",
  "panel_stdev", "max_similarity", "red_flags_count", "doc_count", "theme_confidence", "p2_ai_score"];
const CAT_FIELDS = ["cluster_label", "theme_secondary", "status", "final_decision", "tier", "ai_recommendation", "assigned_users", "tags",
  "team", "group", "category", "entry_status", "my_recommendation", "outlier_flag", "duplicate_flag"];

export function fieldCatalog(crits: Criterion[]): Field[] {
  return [
    ...NUM_FIELDS.map((k) => ({ key: k, label: FIELD_LABELS[k] ?? k, kind: "num" as const })),
    ...crits.map((c) => ({ key: `score_${c.key}`, label: `AI: ${c.name}`, kind: "num" as const })),
    ...CAT_FIELDS.map((k) => ({ key: k, label: FIELD_LABELS[k] ?? k, kind: "cat" as const })),
  ];
}

export const labelOf = (fields: Field[], k?: string) => (k ? fields.find((f) => f.key === k)?.label ?? k : "");

/** Built-in starting points (the two from the hackathon's own score analysis first). */
export const STARTERS: ChartSpec[] = [
  { title: "Count vs AI score", type: "histogram", x: "ai_score", bin: 5, scope: "all",
    lines: [{ value: "quota", label: "Quota cut", color: "#e11d48" }] },
  { title: "CDF of count vs AI score", type: "cdf", x: "ai_score", bin: 5, scope: "all",
    lines: [{ value: "quota", label: "Quota cut", color: "#e11d48" }] },
  { title: "Average AI score by theme", type: "bar", x: "cluster_label", y: "ai_score", agg: "avg", scope: "all" },
  { title: "Theme × decision", type: "crosstab", x: "cluster_label", groupBy: "final_decision", scope: "all" },
  { title: "AI score vs panel average", type: "scatter", x: "ai_score", y: "panel_avg", groupBy: "cluster_label", diagonal: true, scope: "all" },
  { title: "AI recommendation by theme", type: "bar", x: "cluster_label", groupBy: "ai_recommendation", agg: "count", scope: "all" },
];

// ---------------- data helpers ----------------
const catValues = (r: IdeaRow, k: string): string[] => {
  const v = r[k];
  if (Array.isArray(v)) return v.length ? v.map(String) : ["(none)"];
  if (typeof v === "boolean") return [v ? "yes" : "no"];
  return [v == null || v === "" ? "(none)" : String(v)];
};
const numValue = (r: IdeaRow, k: string): number | null => {
  const v = r[k];
  if (typeof v !== "number" || Number.isNaN(v)) return null;
  return k === "ai_confidence" || k === "theme_confidence" ? Math.round(v * 1000) / 10 : v;
};
const rawNum = (k: string, shown: number) => (k === "ai_confidence" || k === "theme_confidence" ? shown / 100 : shown);

function aggregate(vals: number[], agg: Agg): number | null {
  if (agg === "count") return vals.length;
  if (!vals.length) return null;
  const s = [...vals].sort((a, b) => a - b);
  const r = agg === "sum" ? s.reduce((a, b) => a + b, 0) : agg === "min" ? s[0] : agg === "max" ? s[s.length - 1]
    : agg === "median" ? (s.length % 2 ? s[(s.length - 1) / 2] : (s[s.length / 2 - 1] + s[s.length / 2]) / 2)
    : s.reduce((a, b) => a + b, 0) / s.length;
  return Math.round(r * 10) / 10;
}

export function quotaCut(rows: IdeaRow[], quota: number): number | null {
  const s = rows.map((r) => r.ai_score).filter((v): v is number => v != null).sort((a, b) => b - a);
  return quota && s.length >= quota ? s[quota - 1] : null;
}

export function scopeRows(rows: IdeaRow[], scope?: string) {
  const q = QUICK.find((x) => x.key === (scope || "all")) ?? QUICK[0];
  return rows.filter(q.test);
}

function groupsOf(rows: IdeaRow[], k?: string, limit = 12): string[] {
  if (!k) return [];
  const c = new Map<string, number>();
  for (const r of rows) for (const g of catValues(r, k)) c.set(g, (c.get(g) ?? 0) + 1);
  return [...c.entries()].sort((a, b) => b[1] - a[1]).slice(0, limit).map(([g]) => g);
}

// ---------------- view ----------------
export function ChartView({ spec, rows: all, fields, quota, height = 280, onDrill, onOpenIdea }: {
  spec: ChartSpec; rows: IdeaRow[]; fields: Field[]; quota: number; height?: number;
  onDrill?: (filters: RowFilter[], scope?: string) => void; onOpenIdea?: (id: number) => void;
}) {
  const rows = useMemo(() => scopeRows(all, spec.scope), [all, spec.scope]);
  // Recharts re-renders the hovered bar between mouse-down and mouse-up, so per-bar onClick never fires for real
  // clicks. Remember what is under the pointer on hover and act on the chart-level click instead.
  const hover = useRef<{ series?: string; idea?: number; handled?: boolean }>({});
  // A bar's own click runs first; the chart-level click (bubbling from the same event) then skips.
  const once = (fn: () => void) => { if (hover.current.handled) { hover.current.handled = false; return; } fn(); };
  const mark = (fn: () => void) => { hover.current.handled = true; fn(); };
  const idx = (st: { activeTooltipIndex?: unknown; activeIndex?: unknown } | null | undefined) => {
    const i = Number(st?.activeTooltipIndex ?? st?.activeIndex);
    return Number.isInteger(i) && i >= 0 ? i : null;
  };
  const cut = useMemo(() => quotaCut(all, quota), [all, quota]);
  const lines = (spec.lines ?? []).map((l) => ({ ...l, v: l.value === "quota" ? cut : l.value }))
    .filter((l): l is RefLine & { v: number } => typeof l.v === "number");
  const drill = (fs: RowFilter[]) => onDrill?.(fs, spec.scope);
  const xl = labelOf(fields, spec.x), yl = labelOf(fields, spec.y);
  if (!rows.length) return <Empty h={height} text="No ideas match this chart's scope." />;

  if (spec.type === "histogram" || spec.type === "cdf") {
    const vals = rows.map((r) => ({ r, v: numValue(r, spec.x) })).filter((x): x is { r: IdeaRow; v: number } => x.v != null);
    if (!vals.length) return <Empty h={height} text={`No values for ${xl} yet.`} />;
    const bin = spec.bin && spec.bin > 0 ? spec.bin : 5;
    const pctScale = SCALE_100.has(spec.x) && vals.every((x) => x.v >= 0 && x.v <= 100);
    const lo0 = pctScale ? 0 : Math.floor(Math.min(...vals.map((x) => x.v)) / bin) * bin;
    const hiMax = pctScale ? 100 : Math.max(...vals.map((x) => x.v));
    // 0-100 scores: the last bin includes 100 itself (e.g. 95-100), like a spreadsheet's top bucket
    const n = Math.max(1, pctScale ? Math.ceil(100 / bin) : Math.floor((hiMax - lo0) / bin) + 1);
    const groups = groupsOf(rows, spec.groupBy, 8);
    const data = Array.from({ length: n }, (_, k) => ({ x: lo0 + k * bin, lo: lo0 + k * bin, hi: pctScale && k === n - 1 ? 100.001 : lo0 + (k + 1) * bin, count: 0 } as Record<string, number>));
    for (const { r, v } of vals) {
      const k = Math.min(n - 1, Math.floor((v - lo0) / bin));
      data[k].count += 1;
      if (spec.groupBy) for (const g of catValues(r, spec.groupBy)) if (groups.includes(g)) data[k][g] = (data[k][g] ?? 0) + 1;
    }
    const total = vals.length;
    const keys = spec.groupBy ? groups : ["count"];
    if (spec.type === "cdf") {
      const totals: Record<string, number> = Object.fromEntries(keys.map((g) => [g, g === "count" ? total : data.reduce((a, d) => a + (d[g] ?? 0), 0)]));
      const run: Record<string, number> = {};
      const cdf = data.map((d) => {
        const o: Record<string, number> = { x: Math.min(d.hi, pctScale ? 100 : d.hi) };
        for (const g of keys) {
          run[g] = (run[g] ?? 0) + (d[g] ?? 0);
          o[g] = spec.percent || spec.groupBy ? Math.round((1000 * run[g]) / Math.max(1, totals[g])) / 10 : run[g];
        }
        return o;
      });
      const pct = spec.percent || !!spec.groupBy;
      return (
        <ResponsiveContainer width="100%" height={height}>
          <LineChart data={[{ ...Object.fromEntries(keys.map((g) => [g, 0])), x: lo0 }, ...cdf]} margin={{ top: 20, right: 16, bottom: 18, left: 4 }}
            onClick={(e) => { const x = Number(e?.activeLabel); if (!Number.isNaN(x)) drill([range(spec.x, null, rawNum(spec.x, x))]); }}>
            <CartesianGrid strokeDasharray="3 3" /><XAxis dataKey="x" type="number" domain={[lo0, "dataMax"]} tick={{ fontSize: 11 }} label={{ value: xl, position: "insideBottom", offset: -10, fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} width={40} unit={pct ? "%" : ""} label={{ value: pct ? "Cumulative %" : "Cumulative count", angle: -90, position: "insideLeft", fontSize: 11, dy: 50 }} />
            <Tooltip formatter={(v) => (pct ? `${v}%` : v)} labelFormatter={(x) => `${xl} < ${x}`} />
            {keys.map((g, k) => <Line key={g} dataKey={g} name={g === "count" ? "Ideas" : g} stroke={PALETTE[k % PALETTE.length]} strokeWidth={2} dot={{ r: 2.5 }} isAnimationActive={false} />)}
            {spec.groupBy && <Legend verticalAlign="top" wrapperStyle={{ fontSize: 11, paddingBottom: 4 }} />}
            {lines.map((l, k) => <ReferenceLine key={k} x={l.v} stroke={l.color} strokeDasharray="4 3" strokeWidth={2} label={{ value: `${l.label} ${round(l.v)}`, position: "top", fontSize: 10, fill: l.color }} />)}
          </LineChart>
        </ResponsiveContainer>
      );
    }
    const histDrill = (d: Record<string, number>, g?: string) =>
      drill([range(spec.x, rawNum(spec.x, d.lo), rawNum(spec.x, d.hi)), ...(g && g !== "count" && spec.groupBy ? [eq(spec.groupBy, g === "(none)" ? "" : g)] : [])]);
    const histClick = (st: Parameters<typeof idx>[0]) => once(() => { const i = idx(st); if (i != null && data[i]) histDrill(data[i], hover.current.series); });
    return (
      <ResponsiveContainer width="100%" height={height}>
        <ComposedChart data={data.map((d) => ({ ...d, x: d.lo + bin / 2 }))} margin={{ top: 20, right: 16, bottom: 18, left: 4 }} barCategoryGap={1}
          onClick={histClick} onMouseLeave={() => { hover.current = {}; }} style={{ cursor: "pointer" }}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="x" type="number" domain={[lo0, pctScale ? 100 : lo0 + n * bin]} ticks={data.map((d) => d.lo).concat(pctScale ? 100 : lo0 + n * bin)} tick={{ fontSize: 11 }} interval={n > 24 ? 1 : 0}
            label={{ value: xl, position: "insideBottom", offset: -10, fontSize: 11 }} />
          <YAxis allowDecimals={false} tick={{ fontSize: 11 }} width={34} label={{ value: "Count", angle: -90, position: "insideLeft", fontSize: 11, dy: 20 }} />
          <Tooltip labelFormatter={(x) => { const lo = Number(x) - bin / 2; return `${xl} ${round(lo)}–${round(Math.min(lo + bin, pctScale ? 100 : Infinity))}`; }} />
          {keys.map((g, k) => (
            <Bar key={g} dataKey={g} name={g === "count" ? "Ideas" : g} stackId="h" fill={PALETTE[k % PALETTE.length]} isAnimationActive={false} cursor="pointer"
              onMouseEnter={() => { hover.current.series = g; }}
              onClick={(d: { payload?: Record<string, number> }) => d?.payload && mark(() => histDrill(d.payload!, g))} />
          ))}
          {spec.groupBy && <Legend verticalAlign="top" wrapperStyle={{ fontSize: 11, paddingBottom: 4 }} />}
          {lines.map((l, k) => <ReferenceLine key={k} x={l.v} stroke={l.color} strokeDasharray="4 3" strokeWidth={2} label={{ value: `${l.label} ${round(l.v)}`, position: "top", fontSize: 10, fill: l.color }} />)}
        </ComposedChart>
      </ResponsiveContainer>
    );
  }

  if (spec.type === "bar") {
    const agg: Agg = spec.agg ?? "count";
    const valueKey = agg === "count" ? undefined : spec.y;
    const cats = groupsOf(rows, spec.x, 40);
    const groups = groupsOf(rows, spec.groupBy, 10);
    const data = cats.map((c) => {
      const inCat = rows.filter((r) => catValues(r, spec.x).includes(c));
      const o: Record<string, string | number | null> = { c, value: aggregate(valueKey ? inCat.map((r) => numValue(r, valueKey)).filter((v): v is number => v != null) : inCat.map(() => 1), agg), n: inCat.length };
      for (const g of groups) {
        const inG = inCat.filter((r) => catValues(r, spec.groupBy!).includes(g));
        o[g] = aggregate(valueKey ? inG.map((r) => numValue(r, valueKey)).filter((v): v is number => v != null) : inG.map(() => 1), agg);
      }
      return o;
    }).sort((a, b) => Number(b.value ?? -1) - Number(a.value ?? -1));
    const horizontal = data.length > 6 || data.some((d) => String(d.c).length > 14);
    const stacked = agg === "count" || agg === "sum";
    const keys = spec.groupBy ? groups : ["value"];
    const valueLabel = agg === "count" ? "Ideas" : `${agg} of ${yl}`;
    const barDrill = (c: string, g?: string) =>
      drill([eq(spec.x, c === "(none)" ? "" : c), ...(g && g !== "value" && spec.groupBy ? [eq(spec.groupBy, g === "(none)" ? "" : g)] : [])]);
    const click = (st: Parameters<typeof idx>[0]) => once(() => {
      const i = idx(st); const c = i == null ? undefined : (data[i]?.c as string | undefined);
      if (c != null) barDrill(c, hover.current.series);
    });
    const h = horizontal ? Math.max(height, data.length * (spec.groupBy && !stacked ? 12 * keys.length : 24) + 50) : height;
    return (
      <ResponsiveContainer width="100%" height={h}>
        <BarChart data={data} layout={horizontal ? "vertical" : "horizontal"} margin={{ top: 8, right: 16, bottom: horizontal ? 8 : 18, left: 4 }}
          onClick={click} onMouseLeave={() => { hover.current = {}; }} style={{ cursor: "pointer" }}>
          <CartesianGrid strokeDasharray="3 3" vertical={!horizontal} horizontal={horizontal ? false : true} />
          {horizontal ? <>
            <XAxis type="number" tick={{ fontSize: 11 }} allowDecimals={agg !== "count"} />
            <YAxis type="category" dataKey="c" width={230} tick={{ fontSize: 11 }} interval={0} />
          </> : <>
            <XAxis dataKey="c" tick={{ fontSize: 11 }} interval={0} label={{ value: xl, position: "insideBottom", offset: -10, fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} width={40} allowDecimals={agg !== "count"} />
          </>}
          <Tooltip formatter={(v, name) => [v, name === "value" ? valueLabel : name]} />
          {keys.map((g, k) => (
            <Bar key={g} dataKey={g} name={g === "value" ? valueLabel : g} stackId={stacked && spec.groupBy ? "s" : undefined} fill={PALETTE[k % PALETTE.length]}
              radius={stacked && spec.groupBy ? 0 : horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0]} isAnimationActive={false} cursor="pointer" onMouseEnter={() => { hover.current.series = g; }}
              onClick={(d: { payload?: Record<string, unknown> }) => d?.payload?.c != null && mark(() => barDrill(String(d.payload!.c), g))} />
          ))}
          {spec.groupBy && <Legend verticalAlign="top" wrapperStyle={{ fontSize: 11, paddingBottom: 4 }} />}
          {lines.map((l, k) => horizontal
            ? <ReferenceLine key={k} x={l.v} stroke={l.color} strokeDasharray="4 3" strokeWidth={2} label={{ value: l.label, position: "top", fontSize: 10, fill: l.color }} />
            : <ReferenceLine key={k} y={l.v} stroke={l.color} strokeDasharray="4 3" strokeWidth={2} label={{ value: l.label, position: "right", fontSize: 10, fill: l.color }} />)}
        </BarChart>
      </ResponsiveContainer>
    );
  }

  if (spec.type === "scatter") {
    if (!spec.y) return <Empty h={height} text="Pick a Y field." />;
    const pts = rows.map((r) => ({ r, x: numValue(r, spec.x), y: numValue(r, spec.y!) }))
      .filter((p): p is { r: IdeaRow; x: number; y: number } => p.x != null && p.y != null);
    if (!pts.length) return <Empty h={height} text={`No ideas have both ${xl} and ${yl} yet.`} />;
    const groups = groupsOf(rows, spec.groupBy, 12);
    const series = spec.groupBy
      ? groups.map((g) => ({ g, data: pts.filter((p) => catValues(p.r, spec.groupBy!)[0] === g) }))
      : [{ g: "Ideas", data: pts }];
    const all = pts.flatMap((p) => [p.x, p.y]);
    const lo = Math.min(...all), hi = Math.max(...all);
    return (
      <ResponsiveContainer width="100%" height={height}>
        <ScatterChart margin={{ top: 8, right: 16, bottom: 18, left: 4 }} onClick={() => once(() => { if (hover.current.idea) onOpenIdea?.(hover.current.idea); })}>
          <CartesianGrid strokeDasharray="3 3" />
          <XAxis type="number" dataKey="x" name={xl} tick={{ fontSize: 11 }} domain={["auto", "auto"]} label={{ value: xl, position: "insideBottom", offset: -10, fontSize: 11 }} />
          <YAxis type="number" dataKey="y" name={yl} tick={{ fontSize: 11 }} width={40} domain={["auto", "auto"]} label={{ value: yl, angle: -90, position: "insideLeft", fontSize: 11, dy: 30 }} />
          <ZAxis range={[36, 36]} />
          <Tooltip cursor={{ strokeDasharray: "3 3" }} content={({ payload }) => {
            const p = payload?.[0]?.payload as { r: IdeaRow; x: number; y: number } | undefined;
            return p ? <div className="card px-2 py-1 text-xs shadow"><b>{p.r.title}</b><div>{xl}: {p.x} · {yl}: {p.y}</div>{spec.groupBy && <div className="text-muted">{catValues(p.r, spec.groupBy).join(", ")}</div>}</div> : null;
          }} />
          {series.map((s, k) => <Scatter key={s.g} name={s.g} data={s.data} fill={PALETTE[k % PALETTE.length]} isAnimationActive={false} cursor="pointer"
            onMouseEnter={(d: { payload?: { r: IdeaRow } }) => { hover.current.idea = d?.payload?.r.id; }} onMouseLeave={() => { hover.current.idea = undefined; }}
            onClick={(d: { payload?: { r: IdeaRow } }) => d?.payload && mark(() => onOpenIdea?.(d.payload!.r.id))} />)}
          {spec.groupBy && <Legend verticalAlign="top" wrapperStyle={{ fontSize: 11, paddingBottom: 4 }} />}
          {spec.diagonal && <ReferenceLine segment={[{ x: lo, y: lo }, { x: hi, y: hi }]} stroke="#94a3b8" strokeDasharray="4 4" />}
          {lines.map((l, k) => <ReferenceLine key={k} x={l.v} stroke={l.color} strokeDasharray="4 3" strokeWidth={2} label={{ value: l.label, position: "top", fontSize: 10, fill: l.color }} />)}
        </ScatterChart>
      </ResponsiveContainer>
    );
  }

  // crosstab
  const colKey = spec.groupBy;
  if (!colKey) return <Empty h={height} text="Pick a column field (Split by)." />;
  const agg: Agg = spec.agg ?? "count";
  const valueKey = agg === "count" ? undefined : spec.y;
  const rowCats = groupsOf(rows, spec.x, 40), colCats = groupsOf(rows, colKey, 12);
  const cell = (a: string, b: string) => {
    const inCell = rows.filter((r) => catValues(r, spec.x).includes(a) && catValues(r, colKey).includes(b));
    return aggregate(valueKey ? inCell.map((r) => numValue(r, valueKey)).filter((v): v is number => v != null) : inCell.map(() => 1), agg);
  };
  const grid = rowCats.map((a) => colCats.map((b) => cell(a, b)));
  const flat = grid.flat().filter((v): v is number => v != null);
  const mx = Math.max(1, ...flat), mn = Math.min(0, ...flat);
  return (
    <div className="overflow-auto" style={{ maxHeight: Math.max(height, 200) + 120 }}>
      <table className="text-xs w-full border-collapse">
        <thead><tr><th className="text-left p-1.5 sticky top-0 bg-white">{xl} \ {labelOf(fields, colKey)}</th>
          {colCats.map((b) => <th key={b} className="p-1.5 sticky top-0 bg-white font-medium text-center">{b}</th>)}<th className="p-1.5 sticky top-0 bg-white">Total</th></tr></thead>
        <tbody>{rowCats.map((a, i) => (
          <tr key={a} className="border-t border-line">
            <td className="p-1.5 whitespace-nowrap">{a}</td>
            {grid[i].map((v, j) => {
              const t = v == null ? 0 : (v - mn) / (mx - mn || 1);
              return <td key={j} className="p-1.5 text-center tabular-nums cursor-pointer hover:outline hover:outline-1 hover:outline-brand-500"
                style={{ background: v ? `rgba(59,108,246,${0.08 + t * 0.62})` : undefined, color: t > 0.6 ? "white" : undefined }}
                title={`${a} × ${colCats[j]}`} onClick={() => drill([eq(spec.x, a === "(none)" ? "" : a), eq(colKey, colCats[j] === "(none)" ? "" : colCats[j])])}>{v ?? ""}</td>;
            })}
            <td className="p-1.5 text-center tabular-nums text-muted">{agg === "count" ? rows.filter((r) => catValues(r, spec.x).includes(a)).length : ""}</td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

const round = (v: number) => (Number.isInteger(v) ? v : Math.round(v * 10) / 10);

function Empty({ h, text }: { h: number; text: string }) {
  return <div className="flex items-center justify-center text-sm text-muted" style={{ height: h }}>{text}</div>;
}

