import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Copy, ExternalLink, Loader2, RefreshCw } from "lucide-react";
import { useState } from "react";
import { api, native, type SlackWatch } from "../api";
import { Chip, Field, Notice, Segmented, SkeletonList, useToast } from "../components/ui";
import { when } from "../lib/format";
import { DECISION_WORDS } from "../lib/tools";

const NEW_APP_URL = "https://api.slack.com/apps?new_app=1";

function useSlack<T>(fn: (body: T) => Promise<SlackWatch>, label?: string) {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: fn,
    onSuccess: (d) => { qc.setQueryData(["slack"], d); if (label) toast(label, "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
}

function Status({ d }: { d: SlackWatch }) {
  const st = d.status;
  if (!d.token_set) return <Chip hue="approvals">Needs token</Chip>;
  if (st.state === "error") return <Notice hue="danger" icon={AlertTriangle}>{st.error}</Notice>;
  if (st.state !== "watching") return <Chip hue="neutral">Starting</Chip>;
  return (
    <div className="row gap-8">
      <Chip hue="tasks" dot>Watching</Chip>
      <span className="faint">{st.user} · {st.workspace} · {st.conversations} conversations · {st.live ? "live" : `checked ${when(st.last_scan)}`}</span>
    </div>
  );
}

const openUrl = (url: string) => (native() ? native()!.open_url(url) : window.open(url, "_blank", "noopener"));

/** Slack's "Create an app" page with Gabe's manifest already filled in. */
function newAppUrl(manifest: string) {
  try { return `${NEW_APP_URL}&manifest_json=${encodeURIComponent(JSON.stringify(JSON.parse(manifest)))}`; }
  catch { return NEW_APP_URL; }
}

/** Gabe's Slack app in three steps: create it from the manifest, install it, paste its tokens. */
function Connect({ d }: { d: SlackWatch }) {
  const [text, setText] = useState("");
  const qc = useQueryClient();
  const toast = useToast();
  const connect = useMutation({
    mutationFn: () => api.post<SlackWatch & { saved: string[] }>("/api/slack/connect", { text }),
    onSuccess: (r) => { qc.setQueryData(["slack"], r); setText(""); toast(r.saved.length === 1 ? "Token saved" : `${r.saved.length} tokens saved`, "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const have: [string, boolean][] = [["Bot token", d.bot.bot_token_set], ["App token", d.bot.app_token_set], ["Your token", !!d.token_set]];
  return (
    <div className="stack">
      <ol className="steps">
        <li>
          <div className="grow"><strong>Create Gabe's Slack app</strong><span className="faint">Pick your workspace, then Create.</span></div>
          <button className="btn btn-sm" type="button" onClick={() => openUrl(newAppUrl(d.manifest))}><ExternalLink size={15} /> Open Slack</button>
        </li>
        <li><div className="grow"><strong>Install it to your workspace</strong><span className="faint">Install App, then Allow.</span></div></li>
        <li>
          <div className="grow stack gap-8">
            <div><strong>Paste its tokens</strong><span className="faint">Bot and user tokens: OAuth &amp; Permissions. App token: Basic Information › App-Level Tokens, with connections:write.</span></div>
            <form className="stack gap-8" onSubmit={(e) => { e.preventDefault(); if (text.trim()) connect.mutate(); }}>
              <textarea className="textarea mono" rows={3} spellCheck={false} autoComplete="off" value={text} onChange={(e) => setText(e.target.value)}
                placeholder={"xoxb-…\nxapp-…\nxoxp-…"} aria-label="Slack tokens" />
              <div><button className="btn btn-primary" disabled={!text.trim() || connect.isPending}>{connect.isPending && <Loader2 size={15} className="spin" />} Connect</button></div>
            </form>
          </div>
        </li>
      </ol>
      <div className="row gap-8">
        {have.map(([label, ok]) => <Chip key={label} hue={ok ? "tasks" : "neutral"} dot>{label}{ok ? "" : " missing"}</Chip>)}
      </div>
    </div>
  );
}

function Token({ d }: { d: SlackWatch }) {
  const [value, setValue] = useState("");
  const toast = useToast();
  const save = useSlack((body: { user_token: string }) => api.put<SlackWatch>("/api/slack/token", body), "Token saved");
  const copy = async () => {
    try { await navigator.clipboard.writeText(d.manifest); toast("Manifest copied", "settings"); }
    catch { toast("Couldn't copy", "danger"); }
  };
  return (
    <>
      <div className="row">
        <button className="btn btn-sm" type="button" onClick={copy}><Copy size={15} /> Copy app manifest</button>
      </div>
      <form className="stack" onSubmit={(e) => {
        e.preventDefault();
        if (value.trim()) save.mutate({ user_token: value.trim() }, { onSuccess: () => setValue("") });
      }}>
        <Field label="User token">
          <div className="row nowrap">
            <input className="input grow" type="password" autoComplete="off" spellCheck={false} value={value}
              onChange={(e) => setValue(e.target.value)} placeholder={d.token_set ? "Saved · replace" : "xoxp-…"} aria-label="User token" />
            {d.token_set && !value && <button className="btn btn-sm" type="button" onClick={() => confirm("Remove the user token?") && save.mutate({ user_token: "" })}>Remove</button>}
            {value.trim() && <button className="btn btn-primary btn-sm" disabled={save.isPending}>Save</button>}
          </div>
        </Field>
      </form>
    </>
  );
}

function Watch({ d }: { d: SlackWatch }) {
  const s = d.settings!;
  const [form, setForm] = useState({ ...s, channels: s.channels.join(", ") });
  const set = (p: Partial<typeof form>) => setForm((f) => ({ ...f, ...p }));
  const save = useSlack((body: unknown) => api.put<SlackWatch>("/api/slack/settings", body), "Saved");
  const scan = useSlack(() => api.post<SlackWatch>("/api/slack/scan"), "Checked");
  const missing = d.status.missing ?? [];
  return (
    <>
      <div className="form-grid">
        <Field label="Direct messages">
          <Segmented label="Direct messages" value={form.direct_messages ? "on" : "off"} onChange={(v) => set({ direct_messages: v === "on" })}
            options={[{ value: "on", label: "Watch" }, { value: "off", label: "Skip" }]} />
        </Field>
        <Field label="Note tasks">
          <Segmented label="Note tasks" value={form.note_tasks ? "on" : "off"} onChange={(v) => set({ note_tasks: v === "on" })}
            options={[{ value: "on", label: "On" }, { value: "off", label: "Off" }]} />
        </Field>
        <Field label="Channels">
          <input className="input" value={form.channels} onChange={(e) => set({ channels: e.target.value })} placeholder="#leadership, #ops" />
        </Field>
        <Field label="Check every (minutes)">
          <input className="input" type="number" min={5} value={form.every_minutes} onChange={(e) => set({ every_minutes: Number(e.target.value) })} />
        </Field>
        <Field label="Task owner">
          <input className="input" value={form.task_owner} onChange={(e) => set({ task_owner: e.target.value })} placeholder={d.status.user || "Your Slack name"} />
        </Field>
        <Field label="Model">
          <Segmented label="Model" value={form.model} onChange={(v) => set({ model: v })}
            options={[{ value: "haiku", label: "Haiku" }, { value: "sonnet", label: "Sonnet" }, { value: "opus", label: "Opus" }]} />
        </Field>
      </div>
      {missing.length > 0 && <Notice hue="approvals" icon={AlertTriangle}>Not a member of {missing.join(", ")}</Notice>}
      {form.note_tasks && d.task_rule !== "allow" && <p className="faint">New tasks: {DECISION_WORDS[d.task_rule]?.label ?? d.task_rule}</p>}
      <div className="row">
        <button className="btn btn-primary" disabled={save.isPending}
          onClick={() => save.mutate({ ...form, channels: form.channels.split(/[,\s]+/).map((x) => x.trim()).filter(Boolean) })}>
          {save.isPending && <Loader2 size={15} className="spin" />} Save
        </button>
        {d.token_set && <button className="btn" disabled={scan.isPending} onClick={() => scan.mutate(undefined)}>
          {scan.isPending ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />} Check now
        </button>}
      </div>
    </>
  );
}

function Share({ d }: { d: SlackWatch }) {
  const [share, setShare] = useState(d.chat.share ?? "");
  const save = useSlack((body: unknown) => api.put<SlackWatch>("/api/slack/chat", body), "Saved");
  return (
    <>
      <Field label="Allowed to share">
        <textarea className="textarea" rows={5} value={share} onChange={(e) => setShare(e.target.value)} aria-label="Allowed to share"
          placeholder={"Meeting times and who's attending\nProject status from #ops\nNot: email contents, pay, anything from HR"} />
      </Field>
      <div className="row">
        <button className="btn btn-primary" disabled={save.isPending || share.trim() === (d.chat.share ?? "")}
          onClick={() => save.mutate({ share: share.trim() })}>
          {save.isPending && <Loader2 size={15} className="spin" />} Save
        </button>
      </div>
    </>
  );
}

function BotStatus({ d }: { d: SlackWatch }) {
  const st = d.bot.status;
  if (!d.bot.bot_token_set || !d.bot.app_token_set) return <Chip hue="approvals">Needs tokens</Chip>;
  if (st.state === "error") return <Notice hue="danger" icon={AlertTriangle}>{st.error}</Notice>;
  if (st.state === "connected") return <div className="row gap-8"><Chip hue="tasks" dot>Connected</Chip><span className="faint">{st.workspace}</span></div>;
  if (st.state === "off") return <Chip hue="neutral">Off</Chip>;
  return <Chip hue="neutral">Connecting</Chip>;
}

function BotTokens({ d }: { d: SlackWatch }) {
  const [bot, setBot] = useState("");
  const [app, setApp] = useState("");
  const tokens = useSlack((body: Record<string, string>) => api.put<SlackWatch>("/api/slack/bot-tokens", body), "Tokens saved");
  const tokenRow = (label: string, isSet: boolean, value: string, setValue: (v: string) => void, key: string, prefix: string) => (
    <Field label={label}>
      <div className="row nowrap">
        <input className="input grow" type="password" autoComplete="off" spellCheck={false} value={value} onChange={(e) => setValue(e.target.value)}
          placeholder={isSet ? "Saved · replace" : `${prefix}…`} aria-label={label} />
        {isSet && !value && <button className="btn btn-sm" type="button" onClick={() => confirm(`Remove the ${label.toLowerCase()}?`) && tokens.mutate({ [key]: "" })}>Remove</button>}
      </div>
    </Field>
  );
  return (
    <>
      <form className="stack" onSubmit={(e) => {
        e.preventDefault();
        const body: Record<string, string> = {};
        if (bot.trim()) body.bot_token = bot.trim();
        if (app.trim()) body.app_token = app.trim();
        if (Object.keys(body).length) tokens.mutate(body, { onSuccess: () => { setBot(""); setApp(""); } });
      }}>
        <div className="form-grid">
          {tokenRow("Bot token", d.bot.bot_token_set, bot, setBot, "bot_token", "xoxb-")}
          {tokenRow("App token", d.bot.app_token_set, app, setApp, "app_token", "xapp-")}
        </div>
        {(bot.trim() || app.trim()) && <div><button className="btn btn-primary" disabled={tokens.isPending}>Save tokens</button></div>}
      </form>
    </>
  );
}

function Chat({ d }: { d: SlackWatch }) {
  const [form, setForm] = useState({ enabled: d.chat.enabled, people: d.chat.people.join(", "), channels: d.chat.channels.join(", "), approvals: d.chat.approvals });
  const set = (p: Partial<typeof form>) => setForm((f) => ({ ...f, ...p }));
  const split = (v: string) => v.split(/[,\s]+/).map((x) => x.trim()).filter(Boolean);
  const save = useSlack((body: unknown) => api.put<SlackWatch>("/api/slack/chat", body), "Saved");
  return (
    <>
      <div className="form-grid">
        <Field label="Talk to Gabe">
          <Segmented label="Talk to Gabe" value={form.enabled ? "on" : "off"} onChange={(v) => set({ enabled: v === "on" })}
            options={[{ value: "on", label: "On" }, { value: "off", label: "Off" }]} />
        </Field>
        <Field label="People (member IDs)">
          <input className="input" value={form.people} onChange={(e) => set({ people: e.target.value })}
            placeholder={d.owner ? `${d.owner} (you) and…` : "U0123ABCD"} />
        </Field>
        <Field label="Channels">
          <input className="input" value={form.channels} onChange={(e) => set({ channels: e.target.value })} placeholder="Any Gabe is in" />
        </Field>
        <Field label="Approvals in Slack">
          <Segmented label="Approvals in Slack" value={form.approvals ? "on" : "off"} onChange={(v) => set({ approvals: v === "on" })}
            options={[{ value: "on", label: "Send to me" }, { value: "off", label: "Off" }]} />
        </Field>
      </div>
      <div className="row">
        <button className="btn btn-primary" disabled={save.isPending}
          onClick={() => save.mutate({ enabled: form.enabled, people: split(form.people), channels: split(form.channels), approvals: form.approvals })}>
          {save.isPending && <Loader2 size={15} className="spin" />} Save
        </button>
      </div>
    </>
  );
}

export default function SlackWatchPage() {
  const { data: d, isLoading } = useQuery({ queryKey: ["slack"], queryFn: () => api.get<SlackWatch>("/api/slack"), refetchInterval: 20000 });
  if (isLoading || !d) return <div className="panel"><SkeletonList rows={4} /></div>;
  const ready = d.enabled && d.token_set && d.bot.bot_token_set && d.bot.app_token_set;
  return (
    <>
      <section className="panel" data-area="settings">
        <div className="panel-head"><span className="swatch" /><h2>Gabe in Slack</h2></div>
        <div className="panel-pad stack">
          {ready ? <><BotStatus d={d} /><Status d={d} /></> : <Connect d={d} />}
          {d.enabled && <Chat d={d} />}
          <details className="more">
            <summary>Tokens</summary>
            <div className="stack">
              <Token d={d} />
              <BotTokens d={d} />
            </div>
          </details>
        </div>
      </section>
      {!d.enabled ? null : <>
      <section className="panel" data-area="settings">
        <div className="panel-head"><span className="swatch" /><h2>What Gabe can share</h2></div>
        <div className="panel-pad stack"><Share d={d} /></div>
      </section>
      <section className="panel" data-area="settings">
        <div className="panel-head"><span className="swatch" /><h2>What to watch</h2></div>
        <div className="panel-pad stack"><Watch d={d} /></div>
      </section>
      {d.token_set && (
        <section className="panel" data-area="settings">
          <div className="panel-head"><span className="swatch" /><h2>Last 24 hours</h2></div>
          <div className="panel-pad stack">
            {(d.recent ?? []).length === 0 ? <p className="muted">Nothing yet.</p> : (
              <ul className="mailboxes">
                {(d.recent ?? []).map((m) => (
                  <li key={m.ts + m.where} data-area="inbox">
                    {m.mine ? <CheckCircle2 size={15} /> : null}
                    <span className="grow"><strong>{m.who}</strong> <span className="faint">{m.where}</span><br />{m.text.slice(0, 200)}</span>
                    <span className="faint">{when(new Date(Number(m.ts) * 1000).toISOString())}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>
      )}
      </>}
    </>
  );
}
