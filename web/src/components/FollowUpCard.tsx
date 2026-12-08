import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing, CalendarCheck2, CheckSquare, FileText, Loader2, Mail, Send, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, type FollowUp, type Job, type Task } from "../api";
import { senderName, when } from "../lib/format";
import { useOverview } from "./Shell";
import { SnoozePick, untilLabel } from "./Snooze";
import { Field, useToast } from "./ui";

export const FOLLOW_UP: Record<FollowUp["kind"], { hue: "inbox" | "tasks" | "today"; icon: typeof Mail; cta: string }> = {
  reply: { hue: "inbox", icon: Mail, cta: "Reply" },
  task: { hue: "tasks", icon: CheckSquare, cta: "Add task" },
  prepare: { hue: "today", icon: CalendarCheck2, cta: "Prepare" },
  chase: { hue: "tasks", icon: BellRing, cta: "Chase" },
};

export const followUpSource = (f: FollowUp) =>
  f.source === "brief" ? "From the brief" : f.source === "waiting" ? "Waiting on" : `From your email${f.email ? ` · ${senderName(f.email.from)}` : ""}`;
const from = followUpSource;

/** A follow-up from the brief or email sorting, decided in place on Today. */
export function FollowUpCard({ f }: { f: FollowUp }) {
  const qc = useQueryClient();
  const toast = useToast();
  const nav = useNavigate();
  const k = FOLLOW_UP[f.kind];
  const [to, setTo] = useState((f.draft?.to ?? []).join(", "));
  const [subject, setSubject] = useState(f.draft?.subject ?? (f.email ? `Re: ${f.email.subject}` : ""));
  const writes = (f.kind === "reply" || f.kind === "chase") && !!f.email;
  const { data: ov } = useOverview();
  const [body, setBody] = useState(f.draft?.body ?? "");
  const [owner, setOwner] = useState("");
  useEffect(() => {
    if (f.draft) { setTo(f.draft.to.join(", ")); setSubject(f.draft.subject); setBody(f.draft.body); }
  }, [f.draft]);

  const done = (text: string) => {
    toast(text, k.hue);
    qc.invalidateQueries({ queryKey: ["followups"] });
  };
  const fail = (e: Error) => toast(e.message, "danger");
  const reply = { to: to.split(",").map((x) => x.trim()).filter(Boolean), subject, body };

  const close = useMutation({ mutationFn: () => api.post(`/api/followups/${f.id}`, { action: "dismiss" }), onSuccess: () => done("Dismissed"), onError: fail });
  const snooze = useMutation({ mutationFn: (until: string) => api.post(`/api/followups/${f.id}`, { action: "snooze", until }), onSuccess: (_r, until) => done(`Snoozed until ${untilLabel(until)}`), onError: fail });
  const send = useMutation({ mutationFn: () => api.post(`/api/followups/${f.id}/send`, reply), onSuccess: () => done("Sent"), onError: fail });
  const save = useMutation({ mutationFn: () => api.post(`/api/followups/${f.id}/gmail-draft`, reply), onSuccess: () => done("Saved in Gmail drafts"), onError: fail });
  const job = useQuery({
    queryKey: ["job", "followup-draft"],
    queryFn: () => api.get<Job>("/api/jobs/followup-draft"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
    enabled: writes,
  });
  const drafting = job.data?.status === "running";
  useEffect(() => { if (job.data?.status === "done") qc.invalidateQueries({ queryKey: ["followups"] }); }, [job.data?.status, qc]);
  const redraft = useMutation({ mutationFn: () => api.post<Job>(`/api/followups/${f.id}/redraft`), onSuccess: (j) => qc.setQueryData(["job", "followup-draft"], j), onError: fail });

  const tasks = useQuery({ queryKey: ["tasks"], queryFn: () => api.get<{ today: string; tasks: Task[] }>("/api/tasks"), enabled: f.kind === "task" });
  const owners = [...new Set((tasks.data?.tasks ?? []).map((t) => t.owner).filter(Boolean))].sort();
  const addTask = useMutation({
    mutationFn: async () => {
      await api.post("/api/tasks", { title: f.title, owner: owner.trim(), notes: f.detail });
      await api.post(`/api/followups/${f.id}`, {});
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["tasks"] }); qc.invalidateQueries({ queryKey: ["overview"] }); done("Task added"); },
    onError: fail,
  });
  const prepare = useMutation({
    mutationFn: async () => {
      const r = await api.post<{ session_id?: string }>("/api/agents/chief/jobs", { text: `Prepare me for this: ${f.title}. ${f.detail}`.trim() });
      await api.post(`/api/followups/${f.id}`, {});
      return r;
    },
    onSuccess: (r) => { done("Gabe is preparing it"); if (r.session_id) nav(`/ask/${r.session_id}`); },
    onError: fail,
  });
  const chase = useMutation({
    mutationFn: async () => {
      const r = await api.post<{ session_id?: string }>("/api/agents/chief/jobs", {
        text: `${f.title}. Send them a short, friendly nudge where they made the promise.${f.link ? ` ${f.link}` : ""} ${f.detail}`.trim(),
      });
      await api.post(`/api/followups/${f.id}`, {});
      return r;
    },
    onSuccess: (r) => { done("Gabe is on it"); if (r.session_id) nav(`/ask/${r.session_id}`); },
    onError: fail,
  });
  const busy = close.isPending || send.isPending || save.isPending || addTask.isPending || prepare.isPending || chase.isPending || snooze.isPending;

  return (
    <article className="approval followup" data-area={k.hue}>
      <header className="approval-head">
        <div className="approval-icon" aria-hidden><k.icon size={20} /></div>
        <div className="grow">
          <h3>{f.title}</h3>
          <p className="faint">{from(f)} · {when(f.created)}</p>
        </div>
      </header>
      {f.detail && <div className="approval-why">{f.detail}</div>}

      {writes && (
        <div className="approval-body stack gap-12">
          {f.draft ? (
            <>
              <Field label="To"><input className="input" value={to} onChange={(e) => setTo(e.target.value)} /></Field>
              <Field label="Subject"><input className="input" value={subject} onChange={(e) => setSubject(e.target.value)} /></Field>
              <Field label={f.kind === "chase" ? "Nudge" : "Reply"}><textarea className="textarea" rows={7} value={body} onChange={(e) => setBody(e.target.value)} /></Field>
            </>
          ) : (
            <p className="muted">{drafting ? "Writing a draft…" : "No draft yet."}</p>
          )}
        </div>
      )}
      {f.kind === "task" && (
        <div className="approval-body">
          <Field label="Owner">
            <input className="input" list={`owners-${f.id}`} value={owner} onChange={(e) => setOwner(e.target.value)} placeholder="Who owns it" />
          </Field>
          <datalist id={`owners-${f.id}`}>{owners.map((o) => <option key={o} value={o} />)}</datalist>
        </div>
      )}

      <footer className="approval-foot">
        <button className="btn btn-ghost" onClick={() => close.mutate()} disabled={busy}><X size={16} /> Dismiss</button>
        {ov && <SnoozePick today={ov.today} onPick={(d) => snooze.mutate(d)} disabled={busy} />}
        <span className="grow" />
        {writes && !f.draft && (
          <button className="btn btn-primary" onClick={() => redraft.mutate()} disabled={busy || drafting}>
            {drafting ? <Loader2 size={16} className="spin" /> : <FileText size={16} />} Write a draft
          </button>
        )}
        {writes && f.draft && <>
          <button className="btn" onClick={() => save.mutate()} disabled={busy || !body.trim()}><FileText size={16} /> Save as draft</button>
          <button className="btn btn-primary" onClick={() => send.mutate()} disabled={busy || !body.trim() || !reply.to.length}>
            {send.isPending ? <Loader2 size={16} className="spin" /> : <Send size={16} />} Send
          </button>
        </>}
        {f.kind === "task" && (
          <button className="btn btn-primary" onClick={() => addTask.mutate()} disabled={busy || !owner.trim()}><CheckSquare size={16} /> Add task</button>
        )}
        {f.kind === "chase" && !f.email && (
          <button className="btn btn-primary" onClick={() => chase.mutate()} disabled={busy}><BellRing size={16} /> Ask Gabe to chase</button>
        )}
        {f.kind === "prepare" && (
          <button className="btn btn-primary" onClick={() => prepare.mutate()} disabled={busy}><CalendarCheck2 size={16} /> Ask Gabe to prepare</button>
        )}
      </footer>
    </article>
  );
}
