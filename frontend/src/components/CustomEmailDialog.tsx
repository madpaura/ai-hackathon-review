import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { PreviewPane, type Tpl } from "./EmailTemplateEditor";
import { ErrorNote, Modal, StatusBadge } from "./ui";

interface Recipient {
  id: number; project_id: string; title: string; status: string; submitter: string; to_email: string;
  submitted: boolean; this_email: string;
}
type Who = "selected" | "all" | "submitted" | "not_submitted";

/** Choose a custom email and the final-round participants to get it, preview it, then queue it in the Outbox. */
export function CustomEmailDialog({ selected, onClose, onDone }: {
  selected: number[]; onClose: () => void; onDone: (msg: string) => void;
}) {
  const [templates, setTemplates] = useState<Record<string, Tpl> | null>(null);
  const [key, setKey] = useState("");
  const [people, setPeople] = useState<Recipient[]>([]);
  const [who, setWho] = useState<Who>(selected.length ? "selected" : "all");
  const [skipRepeats, setSkipRepeats] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.get<Record<string, Tpl>>("/api/email/templates").then((t) => {
      setTemplates(t);
      const first = Object.keys(t).find((k) => t[k].custom);
      if (first) setKey(first);
    }).catch((e) => setErr(e.message));
  }, []);
  useEffect(() => {
    if (!key) return;
    api.get<Recipient[]>(`/api/email/custom/recipients?template=${encodeURIComponent(key)}`).then(setPeople).catch((e) => setErr(e.message));
  }, [key]);

  const customs = templates ? Object.keys(templates).filter((k) => templates[k].custom) : [];
  const sel = useMemo(() => new Set(selected), [selected]);
  const groups: Record<Who, Recipient[]> = {
    selected: people.filter((p) => sel.has(p.id)), all: people,
    submitted: people.filter((p) => p.submitted), not_submitted: people.filter((p) => !p.submitted),
  };
  const chosen = groups[who];
  const repeats = chosen.filter((p) => ["pending", "needs_address", "sending", "sent"].includes(p.this_email));
  const targets = skipRepeats ? chosen.filter((p) => !repeats.includes(p)) : chosen;
  const noAddress = targets.filter((p) => !p.to_email).length;

  async function queue() {
    setBusy(true); setErr(null);
    try {
      const r = await api.post<{ queued: number; need_address: number; skipped_repeats: number; not_final: number; auto_send_job: number | null }>(
        "/api/email/custom/queue", { template: key, idea_ids: targets.map((p) => p.id), skip_repeats: skipRepeats });
      const name = templates?.[key]?.name || "Custom email";
      onDone(`"${name}": ${r.queued} email(s) ${r.auto_send_job ? "being sent now" : "queued in the Email Outbox. Review and send them there"}`
        + `${r.need_address ? `; ${r.need_address} need an address` : ""}${r.skipped_repeats ? `; ${r.skipped_repeats} skipped (already had it)` : ""}.`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  const label: Record<Who, string> = {
    selected: `Selected teams (${groups.selected.length})`, all: `All final participants (${groups.all.length})`,
    submitted: `Submitted final work (${groups.submitted.length})`, not_submitted: `Not submitted yet (${groups.not_submitted.length})`,
  };
  return (
    <Modal open title="Send a custom email to final participants" onClose={onClose} wide>
      {!templates ? <div className="text-sm text-muted">Loading…</div> : !customs.length ? (
        <div className="space-y-3 text-sm">
          <p>There are no custom emails yet. Create one under <b>Admin &gt; Email &gt; Email templates &gt; + New custom email</b>; it can use any idea field, Markdown and its own CC.</p>
          <div className="flex justify-end gap-2"><button className="btn-ghost" onClick={onClose}>Close</button>
            <Link className="btn-primary" to="/admin?tab=email">Open email templates</Link></div>
        </div>
      ) : (
        <div className="grid lg:grid-cols-2 gap-4 items-start">
          <div className="space-y-3 min-w-0">
            <div><label className="label">Email</label>
              <select className="input" value={key} onChange={(e) => setKey(e.target.value)}>
                {customs.map((k) => <option key={k} value={k}>{templates[k].name || k}</option>)}
              </select>
              <div className="text-xs text-muted mt-1">Edit or add custom emails in <Link className="underline" to="/admin?tab=email">Admin &gt; Email templates</Link>.</div></div>
            <div><label className="label">Send to</label>
              <div className="space-y-1 text-sm">{(Object.keys(label) as Who[]).map((w) => (
                <label key={w} className={`flex items-center gap-2 ${w === "selected" && !selected.length ? "opacity-50" : ""}`}>
                  <input type="radio" name="who" checked={who === w} disabled={w === "selected" && !selected.length} onChange={() => setWho(w)} />{label[w]}
                </label>))}</div></div>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={skipRepeats} onChange={(e) => setSkipRepeats(e.target.checked)} />
              Skip teams that already have this email queued or sent{repeats.length ? ` (${repeats.length})` : ""}</label>
            <div className="border border-slate-200 rounded-lg max-h-56 overflow-auto divide-y divide-slate-100">
              {targets.map((p) => (
                <div key={p.id} className="px-3 py-1.5 text-xs flex gap-2 items-center">
                  <div className="min-w-0 flex-1"><div className="truncate font-medium">{p.project_id} · {p.title}</div>
                    <div className={p.to_email ? "text-muted" : "text-amber-700"}>{p.submitter}{" · "}{p.to_email || "no address: will wait in the Outbox"}</div></div>
                  <StatusBadge status={p.status} />
                </div>))}
              {!targets.length && <div className="px-3 py-3 text-xs text-muted">Nobody to send to with these choices.</div>}
            </div>
            <ErrorNote error={err} />
            <div className="flex flex-wrap items-center justify-end gap-2">
              <span className="text-xs text-muted mr-auto">{targets.length} email(s){noAddress ? `, ${noAddress} without an address` : ""}. Nothing is sent until you send it from the Email Outbox (unless auto-send is on).</span>
              <button className="btn-ghost" onClick={onClose}>Cancel</button>
              <button className="btn-primary" disabled={busy || !targets.length || !key} onClick={queue}>Queue {targets.length} email(s)</button>
            </div>
          </div>
          {key && templates[key] && <PreviewPane key={key} event={key} tpl={templates[key]} />}
        </div>
      )}
    </Modal>
  );
}
