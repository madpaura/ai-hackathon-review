import { useEffect, useState } from "react";
import { ErrorNote, Modal } from "./ui";

export interface DeleteResult { deleted: number; remaining: number; backup: string | null; analytics_job?: number }

/** Typed-confirmation dialog for permanently deleting ideas. */
export function DeleteConfirm({ open, title, count, phrase, onClose, onConfirm }: {
  open: boolean; title: string; count: number; phrase: string; onClose: () => void; onConfirm: () => Promise<DeleteResult>;
}) {
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { if (open) { setTyped(""); setErr(null); } }, [open]);
  async function go() {
    setBusy(true); setErr(null);
    try { await onConfirm(); onClose(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <Modal open={open} onClose={onClose} title={title}>
      <div className="space-y-3 text-sm">
        <p><b>{count} idea{count === 1 ? "" : "s"}</b> will be permanently deleted, together with their attachments and files, extracted images, AI assessments, reviews, comments, emails and submission links (including any final-round uploads).</p>
        <p className="text-muted">Users, prompts, rubric, AI connections, settings and saved views are kept. A database backup is taken first (in <code>data/backups/</code>), and the deletion is recorded in the audit log.</p>
        <div><label className="label">Type <span className="font-mono normal-case text-rose-700">{phrase}</span> to confirm</label>
          <input className="input font-mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoFocus
            onKeyDown={(e) => { if (e.key === "Enter" && typed.trim() === phrase && !busy) go(); }} /></div>
        <ErrorNote error={err} />
        <div className="flex justify-end gap-2">
          <button className="btn-ghost" onClick={onClose}>Cancel</button>
          <button className="btn-danger" disabled={typed.trim() !== phrase || busy} onClick={go}>{busy ? "Deleting…" : `Delete ${count} permanently`}</button>
        </div>
      </div>
    </Modal>
  );
}

export function deletedMessage(r: DeleteResult) {
  return `Deleted ${r.deleted} idea${r.deleted === 1 ? "" : "s"}.${r.remaining ? ` ${r.remaining} remain; ranks and clusters are being recomputed.` : ""}${r.backup ? ` Backup: ${r.backup.split("/").slice(-2).join("/")}` : ""}`;
}
