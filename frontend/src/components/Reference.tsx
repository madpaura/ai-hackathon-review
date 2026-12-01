import type { ColDef, ICellRendererParams } from "ag-grid-community";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { isAdmin, useAuth } from "../auth";
import type { ReferenceField, ReferenceValue } from "../types";
import { ErrorNote, Modal, fmtDate } from "./ui";

export const KIND_LABELS: Record<string, string> = { text: "Text", longtext: "Long text", number: "Number", link: "Link", date: "Date" };

export function useReferenceFields() {
  const [fields, setFields] = useState<ReferenceField[]>([]);
  const [earlier, setEarlier] = useState<{ header: string; ideas: number }[]>([]);
  const load = useCallback(() => api.get<{ fields: ReferenceField[]; earlier_columns?: { header: string; ideas: number }[] }>("/api/reference-fields")
    .then((r) => { setFields(r.fields); setEarlier(r.earlier_columns || []); }).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);
  return { fields, earlier, reload: load };
}

/** Grid columns for reference fields (values exactly as imported, read-only). */
export function refColumns<T>(fields: ReferenceField[]): ColDef<T>[] {
  return fields.map((f) => ({
    colId: `ref_${f.key}`, field: `ref_${f.key}` as ColDef<T>["field"], headerName: f.label, initialHide: !f.show_in_list,
    initialWidth: f.kind === "longtext" ? 260 : f.kind === "number" ? 110 : 160,
    headerTooltip: `Imported from "${f.source_header}" · kept as imported`,
    filter: f.kind === "number" ? "agNumberColumnFilter" : true,
    tooltipField: f.kind === "longtext" || f.kind === "text" ? (`ref_${f.key}` as ColDef<T>["tooltipField"]) : undefined,
    cellRenderer: f.kind === "link" ? (p: ICellRendererParams<T>) => (p.value && p.value !== "•••" ? <a className="text-brand-700 underline" href={String(p.value)} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>open</a> : p.value ?? "") : undefined,
  }));
}

export function RefValue({ kind, value }: { kind: string; value: string }) {
  if (kind === "link" && /^https?:\/\//.test(value)) return <a className="text-brand-700 underline break-all" href={value} target="_blank" rel="noreferrer">{value}</a>;
  return <span className="whitespace-pre-wrap">{value}</span>;
}

/** Idea page: the imported reference data, read-only. */
export function ReferenceCard({ items }: { items: ReferenceValue[] }) {
  if (!items?.length) return null;
  return (
    <div className="card p-5 space-y-3">
      <div className="flex items-center justify-between gap-2"><div className="label !mb-0">Reference data (imported)</div>
        <span className="chip bg-slate-100 text-slate-600" title="Kept exactly as imported. Reviews, AI scoring and the final round never change these values.">🔒 read-only</span></div>
      {items.map((x) => (
        <div key={x.key}><div className="label">{x.label}</div>
          <div className="text-sm leading-relaxed">{x.hidden ? <span className="text-muted" title="Hidden in blind review">•••</span> : <RefValue kind={x.kind} value={x.value} />}</div>
          {x.source?.file && <div className="text-[11px] text-muted">from {x.source.file}{x.source.at ? `, ${fmtDate(x.source.at)}` : ""}</div>}
        </div>))}
    </div>
  );
}

/** Import page: list of reference fields and their display settings; values themselves are not editable. */
export function ReferenceFieldsCard({ refreshKey }: { refreshKey?: unknown }) {
  const { user } = useAuth();
  const admin = isAdmin(user);
  const { fields, earlier, reload } = useReferenceFields();
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const [del, setDel] = useState<ReferenceField | null>(null);
  const [typed, setTyped] = useState("");
  useEffect(() => { reload(); }, [reload, refreshKey]);
  async function patch(f: ReferenceField, p: Partial<ReferenceField>) {
    setErr(null); setMsg("");
    try { await api.patch(`/api/reference-fields/${f.id}`, p); await reload(); } catch (e) { setErr((e as Error).message); }
  }
  async function keepEarlier(header: string) {
    setErr(null); setMsg("");
    try { const r = await api.post<{ backfilled: number; label: string }>("/api/reference-fields", { source_header: header, label: header }); setMsg(`"${r.label}" kept as a reference field; ${r.backfilled} ideas filled from earlier imports.`); await reload(); }
    catch (e) { setErr((e as Error).message); }
  }
  if (!fields.length && !earlier.length) return null;
  return (
    <div className="card p-4 space-y-3">
      <div><div className="font-semibold">Reference fields</div>
        <p className="text-sm text-muted">Extra imported columns, such as another evaluation's scores and comments. They are kept exactly as imported and shown in Shortlisting, the idea page, Final round, Compare and the Excel export. Reviews and AI steps never change them; a later import only fills empty values unless an admin chooses to replace them (logged in Audit).</p></div>
      {fields.length > 0 && <div className="overflow-x-auto"><table className="w-full text-sm">
        <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2">Field</th><th>From column</th><th>Type</th><th className="text-right">Ideas</th>
          <th title="Shown as a column in Shortlisting by default">In list</th><th title="Shown as ••• to non-admins when blind review is on">Hide in blind</th>
          <th title="Only admins can see it">Admins only</th><th title="Added to the AI's shortlist scoring input. Off by default so the other evaluation does not sway the AI.">Show to AI</th><th /></tr></thead>
        <tbody>{fields.map((f) => (
          <tr key={f.id} className="border-b border-line">
            <td className="py-1.5 pr-2"><input className="input !py-1" defaultValue={f.label} onBlur={(e) => e.target.value.trim() && e.target.value !== f.label && patch(f, { label: e.target.value })} /></td>
            <td className="text-xs text-muted pr-2">{f.source_header}</td>
            <td><select className="input !w-auto !py-1" value={f.kind} onChange={(e) => patch(f, { kind: e.target.value })}>{Object.entries(KIND_LABELS).map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select></td>
            <td className="text-right tabular-nums pr-3">{f.filled}</td>
            <td className="text-center"><input type="checkbox" checked={f.show_in_list} onChange={(e) => patch(f, { show_in_list: e.target.checked })} /></td>
            <td className="text-center"><input type="checkbox" checked={f.hide_blind} onChange={(e) => patch(f, { hide_blind: e.target.checked })} /></td>
            <td className="text-center"><input type="checkbox" checked={f.admin_only} disabled={!admin} onChange={(e) => patch(f, { admin_only: e.target.checked })} /></td>
            <td className="text-center"><input type="checkbox" checked={f.show_ai} onChange={(e) => patch(f, { show_ai: e.target.checked })} /></td>
            <td className="text-right">{admin && <button className="btn-ghost !px-2 !text-rose-700" onClick={() => { setDel(f); setTyped(""); }}>Delete…</button>}</td>
          </tr>))}</tbody></table></div>}
      {earlier.length > 0 && <div className="text-sm space-y-1">
        <div className="text-xs text-muted">Columns saved by earlier imports that are not reference fields yet:</div>
        <div className="flex flex-wrap gap-2">{earlier.map((c) => <button key={c.header} className="btn-ghost !py-1" onClick={() => keepEarlier(c.header)} title="Keep as a reference field, filled from what earlier imports saved">+ {c.header} <span className="text-xs text-muted">({c.ideas})</span></button>)}</div>
      </div>}
      <ErrorNote error={err} />{msg && <div className="text-sm text-emerald-700">{msg}</div>}
      <Modal open={!!del} onClose={() => setDel(null)} title={`Delete reference field "${del?.label}"`}>
        <div className="space-y-3 text-sm">
          <p>This removes the field and its values from all {del?.filled} ideas. It cannot be undone from here; the values stay only in each idea's original import record. To hide it instead, untick <b>In list</b> or tick <b>Admins only</b>.</p>
          <p>Type <code className="bg-slate-100 px-1 rounded">DELETE {del?.label}</code> to confirm.</p>
          <input className="input" value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus />
          <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={() => setDel(null)}>Cancel</button>
            <button className="btn-danger" disabled={typed !== `DELETE ${del?.label}`} onClick={async () => {
              try { const r = await api.post<{ ideas: number }>(`/api/reference-fields/${del!.id}/delete`, { confirm: typed }); setMsg(`Deleted "${del!.label}" from ${r.ideas} ideas.`); setDel(null); await reload(); }
              catch (e) { setErr((e as Error).message); setDel(null); }
            }}>Delete field</button></div>
        </div>
      </Modal>
    </div>
  );
}
