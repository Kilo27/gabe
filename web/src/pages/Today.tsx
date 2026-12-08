import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowRight, BellRing, Check, Hourglass, Plus, CalendarClock, CalendarDays, CheckCircle2, Clock, FileText, Loader2, Mail, MessageCircleQuestion, OctagonAlert, RefreshCw, Send, ShieldCheck, Sparkles, Users, Video,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, native, type Approval, type FollowUp, type CalendarEvent, type CalendarStatus, type Email, type EmailStatus, type Job, type Session, type Triage, type Waiting } from "../api";
import { ApprovalCard } from "../components/ApprovalCard";
import { FOLLOW_UP, FollowUpCard } from "../components/FollowUpCard";
import { SnoozePick, untilLabel } from "../components/Snooze";
import { useOverview } from "../components/Shell";
import { Chip, Empty, Field, Markdown, Notice, PageHeader, Segmented, Skeleton, SkeletonList, useToast } from "../components/ui";
import { clock, greeting, longDate, plural, when } from "../lib/format";
import { MailReader, shortDate } from "../components/MailReader";
import { senderName } from "../lib/format";
import { humanize, tool } from "../lib/tools";

const SUGGESTIONS = ["What's overdue?", "Summarise today's email", "Find time to meet with…", "What did we decide about…"];

export function AskBox({ autoFocus, compact }: { autoFocus?: boolean; compact?: boolean }) {
  const [text, setText] = useState("");
  const nav = useNavigate();
  const toast = useToast();
  const start = useMutation({
    mutationFn: (t: string) => api.post<Session>("/api/sessions", { text: t }),
    onSuccess: (s) => nav(`/ask/${s.id}`),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const submit = () => text.trim() && start.mutate(text.trim());
  return (
    <div className="ask-box" data-area="ask">
      <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <label htmlFor="ask-input" className="sr-only">Ask Gabe</label>
        <textarea
          id="ask-input"
          className="textarea"
          rows={compact ? 2 : 3}
          autoFocus={autoFocus}
          placeholder="Ask Gabe…"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); }
          }}
        />
        <div className="row between">
          <span />
          <button className="btn btn-primary" disabled={!text.trim() || start.isPending}>
            {start.isPending ? <Loader2 size={17} className="spin" /> : <Send size={16} />} Send
          </button>
        </div>
      </form>
      {!compact && <div className="suggestions" aria-label="Ideas">
        {SUGGESTIONS.map((s) => (
          <button key={s} type="button" className="suggestion" onClick={() => setText(s)}>
            <Sparkles size={14} /> {s}
          </button>
        ))}
      </div>}
    </div>
  );
}

/** Waiting approvals and questions: the first is open to decide in place, the rest are one line each. */
function NeedsYou() {
  const { data, isLoading } = useOverview();
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: () => api.get<Approval[]>("/api/approvals"), refetchInterval: 4000 });
  const followups = useQuery({ queryKey: ["followups"], queryFn: () => api.get<FollowUp[]>("/api/followups"), refetchInterval: 15000 });
  const [openId, setOpenId] = useState<string | null>(null);
  if (isLoading || !data) return <div className="panel"><SkeletonList rows={3} /></div>;
  const t = data.tasks;
  const pending = (approvals.data ?? []).filter((a) => a.status === "pending");
  type Item = { id: string; a?: Approval; f?: FollowUp };
  const items: Item[] = [...pending.map((a) => ({ id: a.id, a })), ...(followups.data ?? []).map((f) => ({ id: f.id, f }))];
  const open = items.find((i) => i.id === openId) ?? items[0];
  const others = items.filter((i) => i !== open);
  const rows: { hue: string; icon: any; text: string; to: string; cta: string }[] = [];
  if (t.overdue) rows.push({ hue: "danger", icon: AlertTriangle, text: `${plural(t.overdue, "task")} ${t.overdue === 1 ? "is" : "are"} overdue`, to: "/tasks?due=overdue", cta: "See them" });
  if (t.due_today) rows.push({ hue: "tasks", icon: Clock, text: `${plural(t.due_today, "task")} due today`, to: "/tasks?due=today", cta: "See them" });
  if (t.blocked) rows.push({ hue: "danger", icon: OctagonAlert, text: `${plural(t.blocked, "task")} ${t.blocked === 1 ? "is" : "are"} blocked`, to: "/tasks?status=blocked", cta: "Unblock" });
  if (t.due_week) rows.push({ hue: "tasks", icon: CalendarClock, text: `${plural(t.due_week, "task")} due in the next 7 days`, to: "/tasks?due=week", cta: "Plan" });
  if (data.email.state !== "connected" && data.email.state !== "practice") rows.push({ hue: "inbox", icon: Mail, text: "Gmail isn't connected", to: "/settings/connections", cta: "Fix" });
  if (data.calendar && ["disconnected", "missing_file"].includes(data.calendar.state)) rows.push({ hue: "today", icon: CalendarDays, text: "The calendar isn't connected", to: "/settings/connections", cta: "Fix" });

  return (
    <section className="panel" aria-labelledby="needs-you">
      <div className="panel-head" data-area="approvals">
        <span className="swatch" />
        <h2 id="needs-you">Needs you</h2>
        {items.length > 0 && <span className="head-count" aria-label={`${items.length} waiting for you`}>{items.length}</span>}
      </div>
      {open && (
        <div className="needs-approvals">
          {open.a ? <ApprovalCard key={open.id} a={open.a} /> : <FollowUpCard key={open.id} f={open.f!} />}
        </div>
      )}
      {items.length === 0 && rows.length === 0 ? (
        <div className="caught-up" data-area="tasks">
          <CheckCircle2 size={22} />
          <div>
            <strong>You're all caught up.</strong>
          </div>
        </div>
      ) : (others.length > 0 || rows.length > 0) && (
        <ul className="needs">
          {others.map(({ a, f }) => {
            if (f) {
              const k = FOLLOW_UP[f.kind];
              return (
                <li key={f.id} data-area={k.hue}>
                  <button type="button" onClick={() => setOpenId(f.id)}>
                    <span className="needs-icon"><k.icon size={18} /></span>
                    <span className="grow">
                      {f.title}
                      <span className="needs-sub">{f.source === "brief" ? "From the brief" : f.source === "waiting" ? "Waiting on" : "From your email"}{f.draft ? " · Draft ready" : ""}</span>
                    </span>
                    <span className="needs-cta">{k.cta} <ArrowRight size={15} /></span>
                  </button>
                </li>
              );
            }
            if (!a) return null;
            const q = a.kind === "question";
            const who = a.agent && a.agent !== "Gabe" ? humanize(a.agent) : data.assistant;
            return (
              <li key={a.id} data-area={q ? "ask" : "approvals"}>
                <button type="button" onClick={() => setOpenId(a.id)}>
                  <span className="needs-icon">{q ? <MessageCircleQuestion size={18} /> : <ShieldCheck size={18} />}</span>
                  <span className="grow">
                    {q ? a.args.question : `${who} wants to ${tool(a.tool).ask}`}
                    <span className="needs-sub">{q ? `Question from ${who}` : a.session_title || when(a.created)}</span>
                  </span>
                  <span className="needs-cta">{q ? "Answer" : "Review"} <ArrowRight size={15} /></span>
                </button>
              </li>
            );
          })}
          {rows.map((r) => (
            <li key={r.text} data-area={r.hue}>
              <Link to={r.to}>
                <span className="needs-icon"><r.icon size={18} /></span>
                <span className="grow">{r.text}</span>
                <span className="needs-cta">{r.cta} <ArrowRight size={15} /></span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

type InboxData = { status: EmailStatus; messages: Email[]; triage: Record<string, Triage>; job?: Job | null };
type MailFilter = "reply" | "all";

/** Email that needs a reply, sorted by Inbox triage. Opens in a sheet to draft the reply. */
function EmailPanel() {
  const qc = useQueryClient();
  const toast = useToast();
  const [filter, setFilter] = useState<MailFilter>("reply");
  const [open, setOpen] = useState<Email | null>(null);
  const { data: ov } = useOverview();
  const on = ov?.email.state === "connected";
  const { data, isLoading } = useQuery({ queryKey: ["inbox"], queryFn: () => api.get<InboxData>("/api/inbox"), refetchInterval: 60000, enabled: on });
  const job = useQuery({
    queryKey: ["job", "triage"],
    queryFn: () => api.get<Job>("/api/jobs/triage"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
    enabled: on,
  });
  const sorting = job.data?.status === "running";
  useEffect(() => {
    if (job.data?.status === "done") qc.invalidateQueries({ queryKey: ["inbox"] });
  }, [job.data?.status, qc]);
  const sort = useMutation({
    mutationFn: () => api.post<Job>("/api/inbox/triage", { messages: data?.messages ?? [] }),
    onSuccess: (j) => qc.setQueryData(["job", "triage"], j),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  if (!on) return null;
  const msgs = data?.messages ?? [];
  const tri = data?.triage ?? {};
  const reply = msgs.filter((m) => tri[m.id]?.category === "reply");
  const unsorted = msgs.filter((m) => !tri[m.id]).length;
  const shown = filter === "reply" ? reply : msgs;
  const many = new Set(msgs.map((m) => m.account).filter(Boolean)).size > 1;

  return (
    <section className="panel" data-area="inbox" aria-labelledby="email-title">
      <div className="panel-head">
        <span className="swatch" />
        <h2 id="email-title">Email</h2>
        <span className="spacer" />
        {msgs.length > 0 && (
          <button className="btn btn-ghost btn-sm" onClick={() => sort.mutate()} disabled={sorting || sort.isPending}>
            {sorting ? <Loader2 size={15} className="spin" /> : <Sparkles size={15} />} {sorting ? "Sorting…" : unsorted ? `Sort ${unsorted} new` : "Sort again"}
          </button>
        )}
      </div>
      {job.data?.status === "error" && <div className="panel-pad"><Notice hue="danger" icon={AlertTriangle} title="Sorting failed">{job.data.error}</Notice></div>}
      <div className="pad-y-8">
        <Segmented<MailFilter> label="Show" value={filter} onChange={setFilter} options={[
          { value: "reply", label: "Needs reply", count: reply.length },
          { value: "all", label: "All", count: msgs.length },
        ]} />
      </div>
      {isLoading ? <SkeletonList rows={3} /> : shown.length === 0 ? (
        <p className="muted pad-y-16">{filter === "reply" ? "Nothing needs a reply." : "No email."}</p>
      ) : (
        <ul className="mail-list compact">
          {shown.map((m) => {
            const t = tri[m.id];
            return (
              <li key={m.id} data-unread={m.unread}>
                <button className="mail-row" onClick={() => setOpen(m)}>
                  <span className="mail-from">{senderName(m.from)}</span>
                  <span className="mail-main">
                    <span className="mail-subject">{m.subject || "(no subject)"}</span>
                    {t?.reason && <span className="faint mail-snippet">{t.reason}</span>}
                  </span>
                  <span className="mail-meta">
                    {filter === "all" && t && <Chip hue={MAIL_CAT[t.category].hue} dot>{MAIL_CAT[t.category].label}</Chip>}
                    {many && m.account && <span className="chip" data-area="inbox" title={m.account}>{m.account.split("@")[0]}</span>}
                    <span className="faint">{shortDate(m.date)}</span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {open && <MailReader m={open} onClose={() => setOpen(null)} />}
    </section>
  );
}

const MAIL_CAT: Record<Triage["category"], { label: string; hue: "approvals" | "inbox" | "neutral" }> = {
  reply: { label: "Needs reply", hue: "approvals" },
  fyi: { label: "FYI", hue: "inbox" },
  ignore: { label: "Ignore", hue: "neutral" },
};

/** The brief's own "# Daily Briefing: <date>" line repeats the date picker above it. */
const withoutTitle = (md: string) => md.replace(/^\s*# .*\n+/, "");

function Brief() {
  const { data: ov } = useOverview();
  const qc = useQueryClient();
  const toast = useToast();
  const [date, setDate] = useState<string | null>(null);
  const briefs = useQuery({ queryKey: ["briefs"], queryFn: () => api.get<{ date: string; title: string }[]>("/api/briefs") });
  const shown = date ?? briefs.data?.[0]?.date ?? null;
  const brief = useQuery({
    queryKey: ["brief", shown],
    queryFn: () => api.get<{ date: string; text: string }>(`/api/briefs/${shown}`),
    enabled: !!shown,
  });
  const job = useQuery({
    queryKey: ["job", "brief"],
    queryFn: () => api.get<Job>("/api/jobs/brief"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
    initialData: ov?.brief_job ?? undefined,
  });
  const running = job.data?.status === "running";
  useEffect(() => {
    if (job.data?.status === "done") {
      qc.invalidateQueries({ queryKey: ["briefs"] });
      qc.invalidateQueries({ queryKey: ["brief"] });
    }
  }, [job.data?.status, qc]);

  const write = useMutation({
    mutationFn: () => api.post<Job>("/api/briefs/run"),
    onSuccess: (j) => { qc.setQueryData(["job", "brief"], j); setDate(null); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const email = useMutation({
    mutationFn: () => api.post<{ sent_to: string[] }>(`/api/briefs/${shown}/email`),
    onSuccess: (r) => toast(`Brief emailed to ${r.sent_to.join(", ")}`, "today"),
    onError: (e: Error) => toast(e.message, "danger"),
  });

  return (
    <section className="panel brief" data-area="today" aria-labelledby="brief-title">
      <div className="panel-head">
        <span className="swatch" />
        <h2 id="brief-title">Daily brief</h2>
        <span className="spacer" />
        {shown && ov && shown !== ov.today && <Chip hue="neutral">Not today's</Chip>}
        {briefs.data && briefs.data.length === 1 && shown && <span className="faint">{longDate(shown)}</span>}
        {briefs.data && briefs.data.length > 1 && (
          <select className="select brief-pick" aria-label="Show the brief from another day" value={shown ?? ""} onChange={(e) => setDate(e.target.value)}>
            {briefs.data.map((b) => (
              <option key={b.date} value={b.date}>{longDate(b.date)}</option>
            ))}
          </select>
        )}
      </div>
      <div className="panel-pad">
        {running && (
          <div className="mb-16">
            <Notice hue="today" icon={Loader2} title="Writing a fresh brief…" />
          </div>
        )}
        {job.data?.status === "error" && (
          <div className="mb-16">
            <Notice hue="danger" icon={AlertTriangle} title="The brief couldn't be written">{job.data.error}</Notice>
          </div>
        )}
        {briefs.isLoading || (shown && brief.isLoading) ? (
          <div className="stack"><Skeleton h={24} w="55%" /><Skeleton h={14} /><Skeleton h={14} w="90%" /><Skeleton h={14} w="70%" /></div>
        ) : !shown ? (
          <Empty hue="today" icon={FileText} title="No brief yet" action={
            <button className="btn btn-primary" onClick={() => write.mutate()} disabled={running}>
              <RefreshCw size={16} /> Write today's brief
            </button>
          } />
        ) : (
          <>
            {brief.data && <Markdown text={withoutTitle(brief.data.text)} />}
          </>
        )}
      </div>
      {shown && (
        <div className="panel-foot">
          <button className="btn btn-primary btn-sm" onClick={() => write.mutate()} disabled={running || write.isPending}>
            {running ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />} {running ? "Writing…" : "Write a fresh brief"}
          </button>
          <button className="btn btn-sm" onClick={() => email.mutate()} disabled={email.isPending}>
            <Mail size={15} /> Email this brief
          </button>
          {ov?.next_brief && (
            <span className="faint">Next: {new Date(ov.next_brief).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" })}</span>
          )}
        </div>
      )}
    </section>
  );
}

function openLink(url: string) {
  if (native()) native()!.open_url(url); else window.open(url, "_blank", "noopener");
}

function Meetings() {
  const { data: ov } = useOverview();
  const on = !!ov && ["connected", "practice"].includes(ov.calendar?.state);
  const { data, isLoading } = useQuery({
    queryKey: ["calendar", ov?.today],
    queryFn: () => api.get<{ status: CalendarStatus; events: CalendarEvent[] }>("/api/calendar"),
    enabled: on,
    refetchInterval: 5 * 60_000,
  });
  if (!on) return null;
  const events = data?.events ?? [];
  const now = new Date();
  return (
    <section className="panel" data-area="today" aria-labelledby="meetings-title">
      <div className="panel-head">
        <span className="swatch" />
        <h2 id="meetings-title">Today's calendar</h2>
      </div>
      {isLoading ? <SkeletonList rows={3} /> : data?.status.state === "error" ? (
        <div className="panel-pad"><Notice hue="danger" icon={AlertTriangle}>{data.status.message}</Notice></div>
      ) : events.length === 0 ? (
        <p className="muted pad-y-16">Nothing on.</p>
      ) : (
        <ul className="agenda">
          {events.map((e) => {
            const past = !e.all_day && new Date(e.end) < now;
            const guests = (e.attendees ?? []).length;
            return (
              <li key={e.id} className={past ? "past" : undefined}>
                <span className="agenda-time">{e.all_day ? "All day" : `${clock(e.start)}–${clock(e.end)}`}</span>
                <span className="grow agenda-what">
                  <strong>{e.title}</strong>
                  {(guests > 0 || e.location || e.my_response === "needsAction") && (
                    <span className="faint agenda-meta">
                      {guests > 0 && <span><Users size={13} /> {guests}</span>}
                      {e.location && <span>{e.location}</span>}
                      {e.my_response === "needsAction" && <span className="chip">Not answered</span>}
                    </span>
                  )}
                </span>
                {e.video_link && !past && (
                  <button className="btn btn-ghost btn-icon btn-sm" aria-label={`Join ${e.title}`} onClick={() => openLink(e.video_link!)}><Video size={16} /></button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** What other people owe the person: from sent email, Slack, or noted by hand or by Gabe. */
function WaitingOn() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data: ov } = useOverview();
  const { data, isLoading } = useQuery({ queryKey: ["waiting"], queryFn: () => api.get<Waiting[]>("/api/waiting"), refetchInterval: 60000 });
  const job = useQuery({
    queryKey: ["job", "waiting"],
    queryFn: () => api.get<Job>("/api/jobs/waiting"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
  });
  const checking = job.data?.status === "running";
  useEffect(() => {
    if (job.data?.status === "done") { qc.invalidateQueries({ queryKey: ["waiting"] }); qc.invalidateQueries({ queryKey: ["followups"] }); }
  }, [job.data?.status, qc]);
  const [adding, setAdding] = useState(false);
  const [who, setWho] = useState("");
  const [what, setWhat] = useState("");
  const [due, setDue] = useState("");
  const refresh = () => { qc.invalidateQueries({ queryKey: ["waiting"] }); qc.invalidateQueries({ queryKey: ["followups"] }); };
  const fail = (e: Error) => toast(e.message, "danger");
  const check = useMutation({ mutationFn: () => api.post<Job>("/api/waiting/check"), onSuccess: (j) => qc.setQueryData(["job", "waiting"], j), onError: fail });
  const act = useMutation({
    mutationFn: ({ w, action, until }: { w: Waiting; action: string; until?: string }) => api.post(`/api/waiting/${w.id}`, { action, until }),
    onSuccess: (_r, { action, until }) => {
      refresh();
      toast(action === "chase" ? "Chase added to Needs you" : action === "snooze" ? `Snoozed until ${untilLabel(until)}` : "Done", "tasks");
    },
    onError: fail,
  });
  const add = useMutation({
    mutationFn: () => api.post("/api/waiting", { who: who.trim(), what: what.trim(), due: due || null }),
    onSuccess: () => { refresh(); setWho(""); setWhat(""); setDue(""); setAdding(false); toast("Added", "tasks"); },
    onError: fail,
  });
  const items = data ?? [];
  return (
    <section className="panel" data-area="tasks" aria-labelledby="waiting-title">
      <div className="panel-head">
        <span className="swatch" />
        <h2 id="waiting-title">Waiting on</h2>
        {items.filter((w) => !w.snoozed).length > 0 && <span className="head-count">{items.filter((w) => !w.snoozed).length}</span>}
        <span className="spacer" />
        <button className="btn btn-ghost btn-sm btn-icon" title="Check email now" aria-label="Check email now" onClick={() => check.mutate()} disabled={checking || check.isPending}>
          {checking ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />}
        </button>
        <button className="btn btn-ghost btn-sm btn-icon" title="Add" aria-label="Add something you're waiting on" aria-expanded={adding} onClick={() => setAdding((x) => !x)}><Plus size={16} /></button>
      </div>
      {adding && (
        <form className="waiting-add" onSubmit={(e) => { e.preventDefault(); if (who.trim() && what.trim()) add.mutate(); }}>
          <Field label="Who"><input className="input" value={who} onChange={(e) => setWho(e.target.value)} autoFocus required /></Field>
          <Field label="What"><input className="input" value={what} onChange={(e) => setWhat(e.target.value)} required /></Field>
          <Field label="Due"><input className="input" type="date" value={due} onChange={(e) => setDue(e.target.value)} /></Field>
          <button className="btn btn-primary" disabled={add.isPending || !who.trim() || !what.trim()}>Add</button>
        </form>
      )}
      {isLoading ? <SkeletonList rows={2} /> : items.length === 0 ? (
        <p className="muted pad-y-16">Nobody owes you anything.</p>
      ) : (
        <ul className="waiting-list">
          {items.map((w) => (
            <li key={w.id} className={w.snoozed ? "snoozed" : undefined}>
              <span className="needs-icon" aria-hidden>{w.source === "email" ? <Mail size={16} /> : <Hourglass size={16} />}</span>
              <span className="grow waiting-what">
                <span><strong>{w.who}</strong> · {w.what}</span>
                <span className="faint">
                  {w.snoozed ? `Snoozed until ${untilLabel(w.snoozed_until)}` : w.age}
                  {w.due && !w.snoozed && ` · due ${untilLabel(w.due)}`}
                  {w.link && <> · <a className="link-btn" href={w.link} target="_blank" rel="noreferrer">Open</a></>}
                </span>
              </span>
              <span className="row gap-4 nowrap">
                <button className="btn btn-ghost btn-sm" onClick={() => act.mutate({ w, action: "chase" })} disabled={act.isPending}><BellRing size={14} /> Chase</button>
                {ov && <SnoozePick today={ov.today} onPick={(d) => act.mutate({ w, action: "snooze", until: d })} disabled={act.isPending} label={`Snooze`} />}
                <button className="btn btn-ghost btn-sm btn-icon" title="Got it" aria-label={`${w.who} delivered: mark done`} onClick={() => act.mutate({ w, action: "resolve" })} disabled={act.isPending}><Check size={15} /></button>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default function Today() {
  return (
    <>
      <PageHeader area="today" title={greeting()} />
      <div className="today-grid">
        <div className="stack">
          <NeedsYou />
          <Brief />
        </div>
        <div className="stack">
          <Meetings />
          <WaitingOn />
          <EmailPanel />
        </div>
      </div>
    </>
  );
}
