import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { fmtDate } from "../components/ui";

interface Ev { at: string; actor: string; action: string; target: string; idea_id: number | null; details: unknown }

export default function Audit() {
  const [ev, setEv] = useState<Ev[]>([]);
  const [q, setQ] = useState("");
  useEffect(() => { api.get<Ev[]>("/api/audit?limit=500").then(setEv); }, []);
  const rows = useMemo(() => ev.filter((e) => !q || JSON.stringify(e).toLowerCase().includes(q.toLowerCase())), [ev, q]);
  return (
    <div className="p-5 space-y-4 max-w-[1200px]">
      <div className="flex justify-between items-end"><div><h1 className="text-xl font-semibold">Audit log</h1><p className="text-sm text-muted">Every state change, decision, prompt edit, import, export and settings change.</p></div>
        <input className="input w-64" placeholder="Filter…" value={q} onChange={(e) => setQ(e.target.value)} /></div>
      <div className="card"><table className="w-full text-sm"><thead><tr className="text-left text-xs text-muted border-b border-line"><th className="p-3">When</th><th>Who</th><th>Action</th><th>Target</th><th>Details</th></tr></thead>
        <tbody>{rows.map((e, i) => <tr key={i} className="border-b border-line align-top"><td className="p-3 whitespace-nowrap text-muted">{fmtDate(e.at)}</td><td className="py-3">{e.actor}</td><td className="py-3 font-medium">{e.action}</td>
          <td className="py-3">{e.idea_id ? <Link className="text-brand-700" to={`/ideas/${e.idea_id}`}>{e.target}</Link> : e.target}</td>
          <td className="py-3 text-slate-600 text-xs max-w-md break-words">{typeof e.details === "string" ? e.details : JSON.stringify(e.details)}</td></tr>)}</tbody></table></div>
    </div>
  );
}
