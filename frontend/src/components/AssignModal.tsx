import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { IdeaRow } from "../types";
import { ErrorNote, Modal } from "./ui";

interface UserLite { id: number; username: string; full_name: string; role: string; active: boolean }
interface AssignResult {
  created: number; per_reviewer: Record<string, number>; conflicts: number; conflicts_skipped: { idea: string; reviewer: string }[];
  under_assigned_count: number; under_assigned: string[];
}

/** Assign the selected ideas to reviewers: everyone gets every idea, or spread N reviewers per idea evenly. */
export function AssignModal({ open, ideas, onClose, onDone }: {
  open: boolean; ideas: IdeaRow[]; onClose: () => void; onDone: (message: string) => void;
}) {
  const [users, setUsers] = useState<UserLite[]>([]);
  const [pick, setPick] = useState<number[]>([]);
  const [mode, setMode] = useState<"spread" | "each">("spread");
  const [perIdea, setPerIdea] = useState(2);
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!open) return;
    setErr(null);
    api.get<UserLite[]>("/api/users").then((u) => setUsers(u.filter((x) => x.active && (x.role === "reviewer" || x.role === "admin")))).catch((e) => setErr(e.message));
  }, [open]);
  const load = useMemo(() => {
    const m: Record<string, number> = {};
    for (const i of ideas) for (const u of (i.assigned_users as string[] | undefined) ?? []) m[u] = (m[u] ?? 0) + 1;
    return m;
  }, [ideas]);
  const already = ideas.filter((i) => ((i.assigned_users as string[] | undefined) ?? []).length > 0).length;
  const n = ideas.length;
  const estimate = mode === "each" ? n * pick.length : n * Math.min(perIdea, pick.length);
  const perHead = pick.length ? Math.ceil(estimate / pick.length) : 0;

  async function submit() {
    setBusy(true); setErr(null);
    try {
      const r = await api.post<AssignResult>("/api/assignments", { idea_ids: ideas.map((i) => i.id), user_ids: pick, mode, per_idea: perIdea, replace });
      const parts = [`${r.created} assignment${r.created === 1 ? "" : "s"} made`];
      const per = Object.entries(r.per_reviewer).map(([u, k]) => `${u} ${k}`).join(", ");
      if (per) parts.push(`(${per})`);
      if (r.conflicts) parts.push(`· ${r.conflicts} skipped for conflict of interest`);
      if (r.under_assigned_count) parts.push(`· ${r.under_assigned_count} idea(s) got fewer than ${perIdea} reviewers (not enough eligible reviewers)`);
      onDone(parts.join(" "));
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  async function unassign(all: boolean) {
    setBusy(true); setErr(null);
    try {
      const r = await api.post<{ removed: number }>("/api/assignments/remove", { idea_ids: ideas.map((i) => i.id), user_ids: all ? null : pick });
      onDone(`${r.removed} assignment${r.removed === 1 ? "" : "s"} removed.`);
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <Modal open={open} onClose={onClose} title={`Assign ${n} idea${n === 1 ? "" : "s"} to reviewers`} wide>
      <div className="space-y-4">
        <div>
          <div className="flex justify-between items-end"><label className="label">Reviewers</label>
            <span className="text-xs space-x-2"><button className="underline" onClick={() => setPick(users.map((u) => u.id))}>all</button><button className="underline" onClick={() => setPick([])}>none</button></span></div>
          <div className="grid sm:grid-cols-2 md:grid-cols-3 gap-1.5 max-h-56 overflow-auto border border-line rounded-lg p-2">
            {users.map((u) => (
              <label key={u.id} className={`flex items-center gap-2 text-sm rounded px-2 py-1 ${pick.includes(u.id) ? "bg-brand-50" : "hover:bg-slate-50"}`}>
                <input type="checkbox" checked={pick.includes(u.id)} onChange={(e) => setPick(e.target.checked ? [...pick, u.id] : pick.filter((x) => x !== u.id))} />
                <span className="truncate">{u.full_name || u.username}</span>
                {load[u.username] ? <span className="ml-auto text-[11px] text-muted" title="Already assigned among the selected ideas">{load[u.username]}</span> : null}
              </label>))}
            {users.length === 0 && <p className="text-sm text-muted">No active reviewers. Add them in Admin → Users.</p>}
          </div>
        </div>
        <div className="grid md:grid-cols-2 gap-3">
          <label className={`border rounded-lg p-3 cursor-pointer ${mode === "spread" ? "border-brand-400 bg-brand-50/40" : "border-line"}`}>
            <div className="flex items-center gap-2 font-medium text-sm"><input type="radio" checked={mode === "spread"} onChange={() => setMode("spread")} /> Spread evenly</div>
            <p className="text-xs text-muted mt-1">Each idea gets
              <input type="number" min={1} max={20} value={perIdea} onChange={(e) => setPerIdea(Math.max(1, Number(e.target.value)))} className="input !w-14 !py-0.5 mx-1 inline-block" onClick={() => setMode("spread")} />
              reviewer(s) from the ones ticked, giving work to whoever has the fewest assignments. Ideas that already have enough reviewers are left alone.</p>
          </label>
          <label className={`border rounded-lg p-3 cursor-pointer ${mode === "each" ? "border-brand-400 bg-brand-50/40" : "border-line"}`}>
            <div className="flex items-center gap-2 font-medium text-sm"><input type="radio" checked={mode === "each"} onChange={() => setMode("each")} /> Every ticked reviewer gets every idea</div>
            <p className="text-xs text-muted mt-1">Use this to give a whole set to one person or a sub-panel.</p>
          </label>
        </div>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
          Replace existing assignments of these ideas{already ? ` (${already} already have reviewers)` : ""}</label>
        <p className="text-xs text-muted">Reviewers with a conflict of interest (their own or their team's idea) are skipped automatically.
          {pick.length > 0 && <> Up to <b>{estimate}</b> assignments, about <b>{perHead}</b> per reviewer.</>}</p>
        <ErrorNote error={err} />
        <div className="flex flex-wrap justify-between gap-2">
          <div className="flex gap-2">
            <button className="btn-ghost !text-rose-700" disabled={busy || !pick.length} onClick={() => unassign(false)} title="Remove only the ticked reviewers from these ideas">Unassign ticked</button>
            <button className="btn-ghost !text-rose-700" disabled={busy} onClick={() => unassign(true)}>Unassign everyone</button>
          </div>
          <div className="flex gap-2">
            <button className="btn-ghost" onClick={onClose}>Cancel</button>
            <button className="btn-primary" disabled={busy || !pick.length} onClick={submit}>{busy ? "Assigning…" : "Assign"}</button>
          </div>
        </div>
      </div>
    </Modal>
  );
}
