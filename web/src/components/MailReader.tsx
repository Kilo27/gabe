import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, PenLine } from "lucide-react";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, type Email } from "../api";
import { senderName } from "../lib/format";
import { Field, Sheet, SkeletonList, useToast } from "./ui";

/** One email, read in a sheet: mark it read, or have Gabe draft the reply. */
export function shortDate(d: string) {
  const t = new Date(d);
  if (isNaN(+t)) return d;
  return t.toDateString() === new Date().toDateString()
    ? t.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })
    : t.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

export function MailReader({ m, onClose }: { m: Email; onClose: () => void }) {
  const nav = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const [hint, setHint] = useState("");
  const acct = m.account ? `?account=${encodeURIComponent(m.account)}` : "";
  const full = useQuery({ queryKey: ["mail", m.id], queryFn: () => api.get<{ body: string; to: string; cc?: string }>(`/api/inbox/${m.id}${acct}`) });
  const draft = useMutation({
    mutationFn: () => api.post<{ session_id: string }>(`/api/inbox/${m.id}/draft`, { hint, subject: m.subject, from: m.from, account: m.account }),
    onSuccess: (r) => nav(`/ask/${r.session_id}`),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const read = useMutation({
    mutationFn: () => api.post(`/api/inbox/${m.id}/read${acct}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["inbox"] }); toast("Marked as read", "inbox"); onClose(); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  return (
    <Sheet title={m.subject || "(no subject)"} area="inbox" onClose={onClose} footer={
      <>
        {m.unread && <button className="btn" onClick={() => read.mutate()}><Check size={16} /> Mark read</button>}
        <button className="btn btn-primary" onClick={() => draft.mutate()} disabled={draft.isPending}>
          {draft.isPending ? <Loader2 size={16} className="spin" /> : <PenLine size={16} />} Draft a reply
        </button>
      </>
    }>
      <p><strong>{senderName(m.from)}</strong> <span className="faint">· {shortDate(m.date)}{m.account && ` · to ${m.account}`}</span></p>
      {full.isLoading ? <SkeletonList rows={3} /> : <div className="letter-body mt-12">{full.data?.body}</div>}
      <div className="mt-24">
        <Field label="What should the reply say? (optional)">
          <textarea className="textarea" rows={3} value={hint} onChange={(e) => setHint(e.target.value)} />
        </Field>
      </div>
    </Sheet>
  );
}
