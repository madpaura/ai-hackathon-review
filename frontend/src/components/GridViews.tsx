import type { Column, GridApi, GridState, GridStateKey } from "ag-grid-community";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { ErrorNote, Modal } from "./ui";

export interface ColumnPreset { key: string; label: string; hint: string; cols: string[] | "all" }
export interface SavedView { id: number; name: string; page: string; state: { grid?: GridState; quick?: string }; shared: boolean; mine: boolean; owner: string; updated_at: string }

const IGNORE: GridStateKey[] = ["rowSelection", "focusedCell", "scroll", "pagination", "rowGroupExpansion", "cellSelection"];
const isSystemCol = (id: string) => id.startsWith("ag-Grid");

function colLabel(c: Column, gridApi?: GridApi | null) {
  return c.getColDef().headerName || gridApi?.getDisplayNameForColumn(c, null) || c.getColDef().field || c.getColId();
}
function groupLabel(c: Column) {
  return c.getOriginalParent()?.getColGroupDef()?.headerName || "Other";
}

/** Applies a preset: shows exactly its columns (plus locked ones), keeps sort/filter. */
export function applyPreset(gridApi: GridApi, preset: ColumnPreset, locked: string[]) {
  const all = (gridApi.getColumns() || []).map((c) => c.getColId()).filter((id) => !isSystemCol(id));
  if (preset.cols === "all") { gridApi.setColumnsVisible(all, true); return; }
  const want = new Set([...preset.cols, ...locked]);
  gridApi.setColumnsVisible(all.filter((id) => !want.has(id)), false);
  gridApi.setColumnsVisible(all.filter((id) => want.has(id)), true);
}

/** Popover listing every column, grouped, with checkboxes, search and presets. */
export function ColumnChooser({ gridApi, presets, locked }: { gridApi: GridApi | null; presets: ColumnPreset[]; locked: string[] }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [, force] = useState(0);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!gridApi) return;
    const fn = () => force((n) => n + 1);
    gridApi.addEventListener("columnVisible", fn);
    gridApi.addEventListener("displayedColumnsChanged", fn);
    return () => { if (!gridApi.isDestroyed()) { gridApi.removeEventListener("columnVisible", fn); gridApi.removeEventListener("displayedColumnsChanged", fn); } };
  }, [gridApi]);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);

  const cols = (gridApi?.getColumns() || []).filter((c) => !isSystemCol(c.getColId()));
  const visible = cols.filter((c) => c.isVisible()).length;
  const groups = new Map<string, Column[]>();
  for (const c of cols) {
    if (q && !colLabel(c, gridApi).toLowerCase().includes(q.toLowerCase())) continue;
    const g = groupLabel(c);
    groups.set(g, [...(groups.get(g) || []), c]);
  }
  const toggle = (ids: string[], on: boolean) => gridApi?.setColumnsVisible(ids.filter((id) => on || !locked.includes(id)), on);

  return (
    <div className="relative" ref={ref}>
      <button className={`btn-ghost ${open ? "!border-brand-500 !text-brand-700" : ""}`} onClick={() => setOpen(!open)} aria-expanded={open}>
        Columns <span className="text-xs text-muted tabular-nums">{visible}/{cols.length}</span> ▾
      </button>
      {open && gridApi && (
        <div className="absolute right-0 z-40 mt-1 w-[360px] card shadow-lg p-3 space-y-2">
          <div className="flex flex-wrap gap-1">
            {presets.map((p) => (
              <button key={p.key} title={p.hint} className="chip border border-line bg-white hover:bg-brand-50 hover:border-brand-500 px-2 py-1" onClick={() => applyPreset(gridApi, p, locked)}>{p.label}</button>
            ))}
          </div>
          <input className="input !text-xs" placeholder="Find a column…" value={q} onChange={(e) => setQ(e.target.value)} autoFocus />
          <div className="max-h-[55vh] overflow-auto pr-1 space-y-2">
            {[...groups.entries()].map(([g, list]) => {
              const on = list.filter((c) => c.isVisible()).length;
              return (
                <div key={g}>
                  <div className="flex items-center justify-between sticky top-0 bg-white py-1">
                    <span className="text-xs font-semibold uppercase tracking-wide text-muted">{g} <span className="normal-case font-normal">({on}/{list.length})</span></span>
                    <span className="text-xs space-x-2">
                      <button className="text-brand-700 hover:underline" onClick={() => toggle(list.map((c) => c.getColId()), true)}>all</button>
                      <button className="text-brand-700 hover:underline" onClick={() => toggle(list.map((c) => c.getColId()), false)}>none</button>
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-x-2">
                    {list.map((c) => {
                      const id = c.getColId(); const lock = locked.includes(id);
                      return (
                        <label key={id} className={`flex items-center gap-1.5 text-sm py-0.5 ${lock ? "text-muted" : "cursor-pointer"}`} title={lock ? "Always shown" : typeof c.getColDef().headerTooltip === "string" ? (c.getColDef().headerTooltip as string) : ""}>
                          <input type="checkbox" checked={c.isVisible()} disabled={lock} onChange={(e) => toggle([id], e.target.checked)} />
                          <span className="truncate">{colLabel(c, gridApi)}</span>
                        </label>
                      );
                    })}
                  </div>
                </div>
              );
            })}
            {groups.size === 0 && <p className="text-sm text-muted">No column matches “{q}”.</p>}
          </div>
          <p className="text-[11px] text-muted border-t border-line pt-2">Tip: drag column headers to reorder and drag edges to resize. Save the layout as a view to keep it.</p>
        </div>
      )}
    </div>
  );
}

function snapshot(gridApi: GridApi, quick: string) {
  const s = gridApi.getState();
  return JSON.stringify({ v: s.columnVisibility?.hiddenColIds?.slice().sort(), o: s.columnOrder, z: s.columnSizing, s: s.sort, f: s.filter, quick });
}

/** View selector with save / save-as / update / share / rename / delete, remembering the last view used. */
export function ViewManager({ gridApi, page, userId, presets, defaultPreset, locked, quick, setQuick }: {
  gridApi: GridApi | null; page: string; userId: number; presets: ColumnPreset[]; defaultPreset: string; locked: string[];
  quick: string; setQuick: (q: string) => void;
}) {
  const storeKey = `hrs_view_${page}_${userId}`;
  const [views, setViews] = useState<SavedView[]>([]);
  const [current, setCurrent] = useState<string>("");   // "preset:<key>" | "view:<id>"
  const [base, setBase] = useState("");                 // snapshot right after applying
  const [now, setNow] = useState("");
  const [dialog, setDialog] = useState<null | "save" | "manage">(null);
  const [name, setName] = useState("");
  const [shared, setShared] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const reload = useCallback(async () => {
    const v = await api.get<SavedView[]>(`/api/views?page=${page}`);
    setViews(v);
    return v;
  }, [page]);

  const remember = (key: string) => { try { localStorage.setItem(storeKey, key); } catch { /* storage unavailable */ } };

  const markBase = useCallback((q: string) => {
    if (!gridApi) return;
    // let AG Grid settle (column events fire asynchronously) before taking the baseline
    setTimeout(() => { const s = snapshot(gridApi, q); setBase(s); setNow(s); }, 60);
  }, [gridApi]);

  const apply = useCallback((key: string, list: SavedView[] = views) => {
    if (!gridApi) return;
    if (key.startsWith("preset:")) {
      const p = presets.find((x) => `preset:${x.key}` === key) || presets.find((x) => x.key === defaultPreset)!;
      applyPreset(gridApi, p, locked);
      setCurrent(`preset:${p.key}`); remember(`preset:${p.key}`); markBase(quick);
      return;
    }
    const v = list.find((x) => `view:${x.id}` === key);
    if (!v) { apply(`preset:${defaultPreset}`, list); return; }
    if (v.state.grid) gridApi.setState(v.state.grid, IGNORE);
    const q = v.state.quick || "all";
    setQuick(q);
    setCurrent(key); remember(key); markBase(q);
  }, [gridApi, views, presets, defaultPreset, locked, quick, setQuick, markBase]); // eslint-disable-line react-hooks/exhaustive-deps

  // first load: restore the last view this user had open (or the default preset)
  useEffect(() => {
    if (!gridApi || loaded) return;
    if (!(gridApi.getColumns() || []).length) return;
    setLoaded(true);
    reload().then((list) => {
      let key = `preset:${defaultPreset}`;
      try { key = localStorage.getItem(storeKey) || key; } catch { /* default */ }
      apply(key, list);
    }).catch(() => apply(`preset:${defaultPreset}`, []));
  }); // runs until the grid has its columns

  // track changes against the applied baseline
  useEffect(() => {
    if (!gridApi) return;
    let t: ReturnType<typeof setTimeout> | undefined;
    const fn = () => { clearTimeout(t); t = setTimeout(() => { if (!gridApi.isDestroyed()) setNow(snapshot(gridApi, quick)); }, 120); };
    const evs = ["columnVisible", "columnMoved", "columnResized", "sortChanged", "filterChanged", "columnPinned"] as const;
    evs.forEach((e) => gridApi.addEventListener(e, fn));
    fn();
    return () => { clearTimeout(t); if (!gridApi.isDestroyed()) evs.forEach((e) => gridApi.removeEventListener(e, fn)); };
  }, [gridApi, quick]);

  const view = current.startsWith("view:") ? views.find((v) => `view:${v.id}` === current) : undefined;
  const dirty = !!base && base !== now;
  const state = () => ({ grid: gridApi!.getState(), quick });

  async function saveAs() {
    setErr(null);
    try {
      const v = await api.post<SavedView>("/api/views", { name: name.trim(), state: state(), shared, page });
      await reload();
      setDialog(null); setCurrent(`view:${v.id}`); remember(`view:${v.id}`); markBase(quick);
    } catch (e) { setErr((e as Error).message); }
  }
  async function update() {
    if (!view) return;
    await api.patch(`/api/views/${view.id}`, { state: state() });
    await reload(); markBase(quick);
  }
  async function patch(v: SavedView, body: Partial<{ name: string; shared: boolean }>) {
    setErr(null);
    try { await api.patch(`/api/views/${v.id}`, body); await reload(); } catch (e) { setErr((e as Error).message); }
  }
  async function remove(v: SavedView) {
    await api.del(`/api/views/${v.id}`);
    const list = await reload();
    if (current === `view:${v.id}`) apply(`preset:${defaultPreset}`, list);
  }

  const mine = views.filter((v) => v.mine);
  const others = views.filter((v) => !v.mine);
  const presetName = presets.find((p) => `preset:${p.key}` === current)?.label;

  return (
    <div className="flex items-center gap-2">
      <select className="input w-52" value={current} onChange={(e) => apply(e.target.value)} aria-label="View">
        <optgroup label="Built-in">{presets.map((p) => <option key={p.key} value={`preset:${p.key}`}>{p.label}</option>)}</optgroup>
        {mine.length > 0 && <optgroup label="My views">{mine.map((v) => <option key={v.id} value={`view:${v.id}`}>{v.name}{v.shared ? " (shared)" : ""}</option>)}</optgroup>}
        {others.length > 0 && <optgroup label="Shared with the panel">{others.map((v) => <option key={v.id} value={`view:${v.id}`}>{v.name} · {v.owner}</option>)}</optgroup>}
      </select>
      {dirty && <span className="text-xs text-amber-700 whitespace-nowrap" title="Columns, order, widths, sort, filters or quick filter differ from the selected view">● modified</span>}
      {dirty && view?.mine && <button className="btn-ghost" onClick={update} title={`Overwrite “${view.name}” with the current layout`}>Update view</button>}
      {dirty && current && <button className="btn-ghost !px-2" onClick={() => apply(current)} title="Discard changes">↺</button>}
      <button className="btn-ghost" onClick={() => { setName(view && !view.mine ? `${view.name} (copy)` : dirty || !view ? "" : `${view.name} (copy)`); setShared(false); setErr(null); setDialog("save"); }}>Save view…</button>
      {views.some((v) => v.mine) && <button className="btn-ghost !px-2" title="Manage my views" onClick={() => { setErr(null); setDialog("manage"); }}>⋯</button>}

      <Modal open={dialog === "save"} onClose={() => setDialog(null)} title="Save current layout as a view">
        <div className="space-y-3">
          <p className="text-sm text-muted">Saves visible columns, their order and widths, sorting, filters and the quick filter{presetName ? `. Based on “${presetName}”` : view ? `. Based on “${view.name}”` : ""}.</p>
          <div><label className="label">Name</label><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. My triage, Finance ideas, Final shortlist call" autoFocus
            onKeyDown={(e) => { if (e.key === "Enter" && name.trim()) saveAs(); }} /></div>
          <label className="flex gap-2 text-sm items-start"><input type="checkbox" className="mt-1" checked={shared} onChange={(e) => setShared(e.target.checked)} />
            <span>Share with the panel<br /><span className="text-xs text-muted">Other reviewers can use it. Only you or an admin can change or delete it.</span></span></label>
          <ErrorNote error={err} />
          <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={() => setDialog(null)}>Cancel</button><button className="btn-primary" disabled={!name.trim()} onClick={saveAs}>Save view</button></div>
        </div>
      </Modal>

      <Modal open={dialog === "manage"} onClose={() => setDialog(null)} title="My views">
        <div className="space-y-2">
          {mine.map((v) => <ViewRow key={v.id} v={v} onPatch={(b) => patch(v, b)} onDelete={() => remove(v)} />)}
          <ErrorNote error={err} />
        </div>
      </Modal>
    </div>
  );
}

function ViewRow({ v, onPatch, onDelete }: { v: SavedView; onPatch: (b: Partial<{ name: string; shared: boolean }>) => void; onDelete: () => void }) {
  const [name, setName] = useState(v.name);
  const [confirm, setConfirm] = useState(false);
  const changed = useMemo(() => name.trim() && name.trim() !== v.name, [name, v.name]);
  return (
    <div className="flex items-center gap-2 border-b border-line pb-2">
      <input className="input flex-1" value={name} onChange={(e) => setName(e.target.value)} />
      {changed && <button className="btn-ghost" onClick={() => onPatch({ name: name.trim() })}>Rename</button>}
      <label className="text-xs flex items-center gap-1 whitespace-nowrap"><input type="checkbox" checked={v.shared} onChange={(e) => onPatch({ shared: e.target.checked })} /> shared</label>
      {confirm ? <><button className="btn-danger" onClick={onDelete}>Delete</button><button className="btn-ghost" onClick={() => setConfirm(false)}>Keep</button></>
        : <button className="btn-ghost" onClick={() => setConfirm(true)} title="Delete view">🗑</button>}
    </div>
  );
}
