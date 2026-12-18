import type { ColDef, ICellRendererParams } from "ag-grid-community";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { ErrorNote, Modal } from "./ui";

export interface FormFieldDef {
  id: number | null; key: string; data_key: string; label: string; help: string; kind: string; options: string[];
  required: boolean; max_len: number; limit: number; builtin: boolean; role: string; show_ai: boolean; hide_blind: boolean;
  show_in_list: boolean; aliases: string[]; order: number; active: boolean; filled?: number;
  scope: "entry" | "update";  // update: asked only on the teams' idea-update page
}
export interface FormValue { key: string; data_key: string; label: string; kind: string; role: string; value: string; hidden: boolean }
export interface FieldsResp { fields: FormFieldDef[]; kinds: string[]; kind_limits: Record<string, number>; roles: { key: string; label: string }[] }

export const FORM_KIND_LABELS: Record<string, string> = {
  text: "Short text", longtext: "Long text", number: "Number", choice: "Single choice (one of a list)",
  multichoice: "Multiple choice (any of a list)", yesno: "Yes / No", link: "Link", date: "Date",
};
const OPTION_KINDS = ["choice", "multichoice"];
const QUESTION_KINDS = ["yesno", "choice", "multichoice", "text", "longtext", "number", "date", "link"];

export function useFormFields() {
  const [data, setData] = useState<FieldsResp | null>(null);
  const load = useCallback(() => api.get<FieldsResp>("/api/form/fields").then(setData).catch(() => {}), []);
  useEffect(() => { load(); }, [load]);
  return { fields: data?.fields ?? [], active: (data?.fields ?? []).filter((f) => f.active), meta: data, reload: load };
}

/** Grid columns for the entry-form questions; built-in ones keep their old column ids so saved views still work. */
export function formColumns<T>(fields: FormFieldDef[]): ColDef<T>[] {
  return fields.filter((f) => f.active).map((f) => ({
    colId: f.data_key, field: f.data_key as ColDef<T>["field"], headerName: f.label,
    initialHide: !(f.show_in_list || f.role === "problem"), headerTooltip: f.help || f.label,
    initialWidth: f.kind === "longtext" ? (f.role === "problem" ? 320 : 260) : f.kind === "number" ? 110 : 150,
    filter: f.kind === "number" ? "agNumberColumnFilter" : true,
    tooltipField: f.kind === "longtext" || f.kind === "text" ? (f.data_key as ColDef<T>["tooltipField"]) : undefined,
    cellRenderer: f.kind === "link" ? (p: ICellRendererParams<T>) => (p.value && p.value !== "•••" ? <a className="text-brand-700 underline" href={String(p.value)} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>open</a> : p.value ?? "") : undefined,
  }));
}

export function FormAnswer({ kind, value }: { kind: string; value: string }) {
  if (kind === "link" && /^https?:\/\//.test(value)) return <a className="text-brand-700 underline break-all" href={value} target="_blank" rel="noreferrer">{value}</a>;
  return <span className="whitespace-pre-wrap">{value}</span>;
}

type Draft = Omit<FormFieldDef, "id" | "data_key" | "limit" | "builtin" | "order" | "active" | "filled" | "scope"> & { aliasText: string; optionText: string };

function toDraft(f?: FormFieldDef, scope: "entry" | "update" = "entry"): Draft {
  return {
    key: f?.key ?? "", label: f?.label ?? "", help: f?.help ?? "", kind: f?.kind ?? (scope === "update" ? "yesno" : "longtext"), options: f?.options ?? [],
    required: f?.required ?? false, max_len: f?.max_len ?? 0, role: f?.role ?? "", show_ai: f?.show_ai ?? scope === "entry",
    hide_blind: f?.hide_blind ?? false, show_in_list: f?.show_in_list ?? false, aliases: f?.aliases ?? [],
    aliasText: (f?.aliases ?? []).join(", "), optionText: (f?.options ?? []).join("\n"),
  };
}

/** Admin > Entry form: the questions every idea answers. */
export function FormFieldsEditor() {
  const { fields: all, meta, reload } = useFormFields();
  const fields = all.filter((f) => (f.scope ?? "entry") === "entry");
  const [edit, setEdit] = useState<FormFieldDef | "new" | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState("");

  async function patch(f: FormFieldDef, p: Partial<FormFieldDef>, note?: string) {
    setErr(null); setMsg("");
    try { await api.patch(`/api/form/fields/${f.id}`, p); await reload(); if (note) setMsg(note); } catch (e) { setErr((e as Error).message); }
  }
  async function move(i: number, d: -1 | 1) {
    const ids = fields.map((f) => f.id as number);
    const j = i + d;
    if (j < 0 || j >= ids.length) return;
    [ids[i], ids[j]] = [ids[j], ids[i]];
    setErr(null); setMsg("");
    try { await api.put("/api/form/fields/order", { ids }); await reload(); setMsg(aiNote); } catch (e) { setErr((e as Error).message); }
  }
  async function remove(f: FormFieldDef) {
    setErr(null); setMsg("");
    try { await api.del(`/api/form/fields/${f.id}`); await reload(); setMsg(`"${f.label}" deleted.`); } catch (e) { setErr((e as Error).message); }
  }
  const roleLabel = Object.fromEntries((meta?.roles ?? []).map((r) => [r.key, r.label]));
  const aiNote = "The AI now reads the form differently. Existing AI results stay as they are; re-run scoring from Shortlisting when you want them to reflect the change.";

  return (
    <div className="space-y-4 max-w-[1200px]">
      <div className="card p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-3xl"><div className="font-semibold">Entry form</div>
            <p className="text-sm text-muted">The questions every idea answers. They decide the columns an import fills, what the idea page and Shortlisting show, what emails can use and, for the fields marked <b>AI</b>, what the AI reads, in this order.
              Built-in questions come from the original hackathon form and keep their answers; you can rename, reorder or switch them off, but not delete them. Answers are never deleted: a question with answers can only be switched off.</p></div>
          <button className="btn-primary" onClick={() => setEdit("new")}>+ Add question</button>
        </div>
        <ErrorNote error={err} />
        {msg && <div className="text-sm rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-emerald-800">{msg}</div>}
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted border-b border-line"><th className="py-2 w-16">Order</th><th>Question</th><th>Type</th><th>Used as</th><th>Settings</th><th className="text-right">Answers</th><th /></tr></thead>
            <tbody>{fields.map((f, i) => (
              <tr key={f.key} className={`border-b border-line align-top ${f.active ? "" : "opacity-55"}`}>
                <td className="py-2 whitespace-nowrap"><button className="btn-ghost !px-1.5 !py-0.5" disabled={i === 0} onClick={() => move(i, -1)} title="Move up">↑</button>
                  <button className="btn-ghost !px-1.5 !py-0.5" disabled={i === fields.length - 1} onClick={() => move(i, 1)} title="Move down">↓</button></td>
                <td className="py-2 pr-3 min-w-[240px]"><div className="font-medium">{f.label}{f.required && <span className="text-rose-600" title="Required"> *</span>}</div>
                  <div className="text-xs text-muted font-mono">{f.key}{f.builtin && <span className="ml-1.5 chip bg-slate-100 text-slate-600 font-sans">built-in</span>}{!f.active && <span className="ml-1.5 chip bg-amber-100 text-amber-800 font-sans">off</span>}</div>
                  {f.help && <div className="text-xs text-muted mt-0.5">{f.help}</div>}</td>
                <td className="py-2 pr-3 whitespace-nowrap">{FORM_KIND_LABELS[f.kind] ?? f.kind}{OPTION_KINDS.includes(f.kind) && <div className="text-xs text-muted">{f.options.length} options</div>}</td>
                <td className="py-2 pr-3 text-xs">{f.role ? roleLabel[f.role] ?? f.role : <span className="text-muted">—</span>}</td>
                <td className="py-2 pr-3"><div className="flex flex-wrap gap-1 text-[11px]">
                  {f.show_ai && <span className="chip bg-violet-100 text-violet-800" title="The AI reads this answer when scoring">AI</span>}
                  {f.hide_blind && <span className="chip bg-slate-200 text-slate-700" title="Hidden from reviewers in blind review">blind: hidden</span>}
                  {f.show_in_list && <span className="chip bg-sky-100 text-sky-800" title="Shown as a column in the Essential view of Shortlisting">column</span>}</div></td>
                <td className="py-2 pr-3 text-right tabular-nums">{f.filled ?? 0}</td>
                <td className="py-2 text-right whitespace-nowrap">
                  <button className="btn-ghost !py-1" onClick={() => setEdit(f)}>Edit</button>
                  <button className="btn-ghost !py-1" onClick={() => patch(f, { active: !f.active }, f.show_ai ? aiNote : undefined)}>{f.active ? "Switch off" : "Switch on"}</button>
                  {!f.builtin && !f.filled && <button className="btn-ghost !py-1 !text-rose-700" onClick={() => remove(f)}>Delete</button>}
                </td>
              </tr>))}</tbody>
          </table>
        </div>
        <p className="text-xs text-muted">Questions asked only when teams update their idea are managed in Admin → Final round → Idea updates. Imports match spreadsheet columns to these questions by their label or the extra column names set on each question. Questions switched off keep their answers and come back when switched on.</p>
      </div>
      {edit && meta && <FieldDialog field={edit === "new" ? null : edit} meta={meta} onClose={() => setEdit(null)}
        onSaved={async (note) => { setEdit(null); await reload(); setMsg(note); }} />}
    </div>
  );
}

export function FieldDialog({ field, meta, onClose, onSaved, scope = "entry" }: { field: FormFieldDef | null; meta: FieldsResp; onClose: () => void; onSaved: (note: string) => void; scope?: "entry" | "update" }) {
  const [d, setD] = useState<Draft>(toDraft(field ?? undefined, scope));
  const upd = scope === "update";
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const set = (p: Partial<Draft>) => setD((x) => ({ ...x, ...p }));
  const kinds = field?.builtin ? ["text", "longtext"] : upd ? QUESTION_KINDS.filter((k) => meta.kinds.includes(k)) : meta.kinds;
  const taken = Object.fromEntries(meta.fields.filter((f) => f.role && f.key !== field?.key).map((f) => [f.role, f.label]));

  async function save() {
    setBusy(true); setErr(null);
    const body = {
      label: d.label, help: d.help, kind: d.kind, required: d.required, max_len: Number(d.max_len) || 0, role: d.role,
      show_ai: d.show_ai, hide_blind: d.hide_blind, show_in_list: d.show_in_list,
      options: d.optionText.split("\n").map((s) => s.trim()).filter(Boolean),
      aliases: d.aliasText.split(",").map((s) => s.trim()).filter(Boolean),
    };
    try {
      if (field) await api.patch(`/api/form/fields/${field.id}`, body);
      else await api.post("/api/form/fields", { ...body, key: d.key, scope });
      if (upd) { onSaved(`"${d.label}" saved.`); return; }
      const aiChanged = !field || field.label !== d.label || field.show_ai !== d.show_ai;
      onSaved(`"${d.label}" saved.${aiChanged && d.show_ai ? " Existing AI results stay as they are; re-run scoring from Shortlisting to include this change." : ""}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  return (
    <Modal open title={field ? `Edit "${field.label}"` : upd ? "Add a question for teams" : "Add a question"} onClose={onClose}>
      <div className="space-y-3 text-sm">
        <div><label className="label">Question</label><input className="input" value={d.label} maxLength={200} onChange={(e) => set({ label: e.target.value })} placeholder="e.g. Which data sources will you use?" autoFocus /></div>
        <div><label className="label">Help text for {upd ? "teams" : "entrants"}</label><textarea className="input" rows={2} value={d.help} onChange={(e) => set({ help: e.target.value })} placeholder="Optional: what a good answer covers" /></div>
        <div className="grid grid-cols-2 gap-3">
          <div><label className="label">Type</label>
            <select className="input" value={d.kind} onChange={(e) => set({ kind: e.target.value })}>{kinds.map((k) => <option key={k} value={k}>{FORM_KIND_LABELS[k] ?? k}</option>)}</select>
            {field?.builtin && <div className="text-xs text-muted mt-1">Built-in questions are always text.</div>}</div>
          {!["yesno", "choice", "multichoice", "date"].includes(d.kind) && <div><label className="label">Maximum length</label>
            <input className="input" type="number" min={0} value={d.max_len || ""} placeholder={`${meta.kind_limits[d.kind] ?? ""} (default)`} onChange={(e) => set({ max_len: Number(e.target.value) || 0 })} /></div>}
        </div>
        {OPTION_KINDS.includes(d.kind) && <div><label className="label">Options (one per line)</label><textarea className="input" rows={4} value={d.optionText} onChange={(e) => set({ optionText: e.target.value })} />
          <div className="text-xs text-muted mt-1">{d.kind === "multichoice" ? "Teams can tick any number of these. An answer is stored as the ticked options joined by \"; \"." : "Teams pick exactly one."}{field?.filled ? " Removing or renaming an option doesn't change answers already given." : ""}</div></div>}
        {d.kind === "yesno" && <div className="text-xs text-muted">Teams answer Yes or No.</div>}
        {!field && <div><label className="label">Key</label><input className="input font-mono" value={d.key} onChange={(e) => set({ key: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "") })} placeholder="made from the question if empty" />
          <div className="text-xs text-muted mt-1">Used in emails as <code>{`{{f_${d.key || "key"}}}`}</code>. Can't be changed later.</div></div>}
        {!upd && <div><label className="label">Used as</label>
          <select className="input" value={d.role} onChange={(e) => set({ role: e.target.value })}>
            <option value="">Nothing special</option>
            {meta.roles.map((r) => <option key={r.key} value={r.key}>{r.label}{taken[r.key] ? ` (now: ${taken[r.key]})` : ""}</option>)}</select>
          <div className="text-xs text-muted mt-1">Some steps need a particular answer: the main description is the idea's title until the AI writes one and is used for themes; the final round checks the work against the expected impact and the build plan. Each role belongs to one question.</div></div>}
        <div className="space-y-1.5">
          <label className="flex items-center gap-2"><input type="checkbox" checked={d.required} onChange={(e) => set({ required: e.target.checked })} />{upd ? "Required: teams must answer before they can save any change" : "Required: an import of new ideas must have this column"}</label>
          {!upd && <label className="flex items-center gap-2"><input type="checkbox" checked={d.show_ai} onChange={(e) => set({ show_ai: e.target.checked })} />The AI reads this answer when scoring</label>}
          <label className="flex items-center gap-2"><input type="checkbox" checked={d.hide_blind} onChange={(e) => set({ hide_blind: e.target.checked })} />Hide from reviewers in blind review</label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={d.show_in_list} onChange={(e) => set({ show_in_list: e.target.checked })} />Show as a column in the Essential view of Shortlisting</label>
        </div>
        {!upd && <div><label className="label">Other spreadsheet column names</label><input className="input" value={d.aliasText} onChange={(e) => set({ aliasText: e.target.value })} placeholder="comma separated; end with * to match the start of a name" />
          <div className="text-xs text-muted mt-1">Imports match a column by the question itself or by one of these names (case and punctuation are ignored).</div></div>}
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={busy || !d.label.trim()} onClick={save}>{field ? "Save" : "Add question"}</button></div>
      </div>
    </Modal>
  );
}
