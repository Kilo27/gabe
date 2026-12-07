import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Download, ExternalLink, FolderOpen, Loader2, Plug, Plus, RefreshCw, SquareTerminal, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, Navigate, NavLink, useParams } from "react-router-dom";
import { GoogleButton } from "../components/GoogleButton";
import { ThemeSwitch } from "../components/Shell";
import { api, native, type Decision, type Faq, type Job, type McpServer, type ProviderKind, type LoginItem, type ProviderRow, type Settings, type Updates } from "../api";
import { Field, Markdown, Notice, PageHeader, Segmented, SkeletonList, useToast } from "../components/ui";
import { ASK_ROWS, DECISION_WORDS, RISK, common, humanize, tool } from "../lib/tools";
import SlackWatchPage from "./SlackWatch";
import { NotesList } from "../components/NotesList";

const TABS = [
  ["company", "Company"],
  ["brief", "Daily brief"],
  ["rules", "Ask me before"],
  ["connections", "Connections"],
  ["playbooks", "Playbooks"],
  ["notes", "What Gabe knows"],
  ["advanced", "Advanced"],
] as const;
type Tab = (typeof TABS)[number][0];
/** Old tab addresses, kept working. */
const MOVED: Record<string, string> = {
  email: "/settings/connections", calendar: "/settings/connections", slack: "/settings/connections",
  model: "/settings/advanced", customize: "/settings/advanced", updates: "/settings/advanced",
  faq: "/agents/faq",
};
const DAYS = [["mon", "Mon"], ["tue", "Tue"], ["wed", "Wed"], ["thu", "Thu"], ["fri", "Fri"], ["sat", "Sat"], ["sun", "Sun"]];

function useSave(url: string, label = "Saved") {
  const qc = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (body: unknown) => api.put<Settings>(url, body),
    onSuccess: (s) => { qc.setQueryData(["settings"], s); qc.invalidateQueries({ queryKey: ["overview"] }); toast(label, "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
}

function Section({ title, children, foot }: { title: string; children: ReactNode; foot?: ReactNode }) {
  return (
    <section className="panel" data-area="settings">
      <div className="panel-head"><span className="swatch" /><h2>{title}</h2></div>
      <div className="panel-pad stack">{children}</div>
      {foot && <div className="panel-foot">{foot}</div>}
    </section>
  );
}

function SaveBtn({ m, onClick }: { m: { isPending: boolean }; onClick: () => void }) {
  return <button className="btn btn-primary" onClick={onClick} disabled={m.isPending}>{m.isPending && <Loader2 size={15} className="spin" />} Save</button>;
}

function Company({ s }: { s: Settings }) {
  const [f, setF] = useState(s.company);
  const [name, setName] = useState(s.assistant_name);
  // Shown as "Working hours"; saved under the original key (working_hours) unless renamed.
  const [facts, setFacts] = useState(() => Object.entries(s.company.facts).map(([k, v]) => [humanize(k), v, k]));
  const factKey = ([label, , orig]: string[]) => (orig && humanize(orig) === label ? orig : label.trim().toLowerCase().replace(/\s+/g, "_"));
  const save = useSave("/api/settings/company");
  return (
    <Section title="Company" foot={<SaveBtn m={save} onClick={() => save.mutate({ ...f, assistant_name: name, facts: Object.fromEntries(facts.filter((f) => f[0].trim()).map((f) => [factKey(f), f[1]])) })} />}>
      <div className="form-grid">
        <Field label="Company name"><input className="input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Time zone"><input className="input" value={f.timezone} onChange={(e) => setF({ ...f, timezone: e.target.value })} placeholder="Europe/Dublin" /></Field>
        <Field label="Assistant name"><input className="input" value={name} onChange={(e) => setName(e.target.value)} /></Field>
      </div>
      <Field label="About the company" hint="People, roles, regular meetings.">
        <textarea className="textarea" rows={5} value={f.profile} onChange={(e) => setF({ ...f, profile: e.target.value })} />
      </Field>
      <div className="field">
        <span>Other facts</span>
        {facts.map(([k, v], i) => (
          <div className="row nowrap" key={i} >
            <input className="input fact-key" value={k} aria-label="Fact name" onChange={(e) => setFacts(facts.map((x, j) => (j === i ? [e.target.value, x[1], x[2]] : x)))} />
            <input className="input grow" value={v} aria-label="Fact value" onChange={(e) => setFacts(facts.map((x, j) => (j === i ? [x[0], e.target.value, x[2]] : x)))} />
            <button className="btn btn-ghost btn-icon btn-danger" aria-label="Remove fact" onClick={() => setFacts(facts.filter((_, j) => j !== i))}><Trash2 size={16} /></button>
          </div>
        ))}
        <div><button className="btn btn-sm" onClick={() => setFacts([...facts, ["", "", ""]])}><Plus size={15} /> Add fact</button></div>
      </div>
    </Section>
  );
}

function Brief({ s }: { s: Settings }) {
  const [time, setTime] = useState(s.briefing.time);
  const [days, setDays] = useState(s.briefing.days);
  const [to, setTo] = useState<string[]>(s.briefing.email_to.length ? s.briefing.email_to : [""]);
  const save = useSave("/api/settings/briefing");
  return (
    <Section title="Daily brief" foot={<SaveBtn m={save} onClick={() => save.mutate({ time, days, email_to: to.map((x) => x.trim()).filter(Boolean) })} />}>
      <div className="form-grid">
        <Field label="Time"><input className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} /></Field>
      </div>
      <div className="field">
        <span>Send to</span>
        {to.map((addr, i) => (
          <div className="row nowrap" key={i} >
            <input className="input grow" type={addr.trim().toLowerCase() === "me" ? "text" : "email"} value={addr} aria-label={`Recipient ${i + 1}`}
              placeholder="name@company.com" onChange={(e) => setTo(to.map((x, j) => (j === i ? e.target.value : x)))} />
            <button className="btn btn-ghost btn-icon btn-danger" aria-label="Remove recipient" onClick={() => setTo(to.length > 1 ? to.filter((_, j) => j !== i) : [""])}><Trash2 size={16} /></button>
          </div>
        ))}
        <small>“me” sends to the main connected mailbox.</small>
        <div><button className="btn btn-sm" onClick={() => setTo([...to, ""])}><Plus size={15} /> Add recipient</button></div>
      </div>
      <div className="field">
        <span>Days</span>
        <div className="day-picks">
          {DAYS.map(([d, l]) => (
            <button key={d} type="button" aria-pressed={days.includes(d)} onClick={() => setDays(days.includes(d) ? days.filter((x) => x !== d) : [...days, d])}>{l}</button>
          ))}
        </div>
      </div>
    </Section>
  );
}

function DecisionPick({ value, onChange, inherit, label = "Rule" }: { value: Decision | ""; onChange: (v: Decision | "") => void; inherit?: Decision; label?: string }) {
  const opts: { value: Decision | ""; label: ReactNode }[] = (["allow", "ask", "deny"] as Decision[]).map((d) => ({
    value: d,
    label: <><span className="dot" data-area={DECISION_WORDS[d].area} /> {DECISION_WORDS[d].label}</>,
  }));
  if (inherit) opts.unshift({ value: "", label: `Default (${DECISION_WORDS[inherit].label})` });
  return <Segmented label={label} value={value} onChange={onChange} options={opts} />;
}

function Rules({ s }: { s: Settings }) {
  const [defaults, setDefaults] = useState(s.policy.defaults);
  const [tools, setTools] = useState<Record<string, Decision>>(() =>
    Object.fromEntries(s.policy.tools.filter((t) => t.source === "tool").map((t) => [t.name, t.decision])),
  );
  const save = useSave("/api/settings/policy");
  const qc = useQueryClient();
  const toast = useToast();
  const unstand = useMutation({
    mutationFn: (id: string) => api.del<Settings>(`/api/settings/exceptions/${id}`),
    onSuccess: (r) => { qc.setQueryData(["settings"], r); toast("Removed", "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const rows = new Map(s.policy.tools.map((t) => [t.name, t]));
  // What an action does when it has no rule of its own, with the type defaults as edited here.
  const inherited = (name: string): Decision => {
    const t = rows.get(name)!;
    if (t.source === "integration" || (t.source === "default" && defaults[t.risk] === s.policy.defaults[t.risk])) return t.decision;
    return defaults[t.risk];
  };
  const effective = (name: string) => tools[name] ?? inherited(name);
  const commit = (d: Record<string, Decision>, t: Record<string, Decision>) => {
    setDefaults(d);
    setTools(t);
    save.mutate({ defaults: d, tools: t });
  };
  const setGroup = (names: string[], v: Decision) => {
    const next = { ...tools };
    for (const n of names) {
      delete next[n];
      if (inherited(n) !== v) next[n] = v;
    }
    commit(defaults, next);
  };

  return (
    <>
      <Section title="Ask me before Gabe">
        {ASK_ROWS.map((r) => {
          const names = r.tools.filter((n) => rows.has(n));
          if (!names.length) return null;
          const value = common(names.map(effective));
          return (
            <div className="rule-row" key={r.label}>
              <span className="dot" data-area={r.area} aria-hidden="true" />
              <div className="grow"><strong>{r.label}</strong>{!value && <div className="faint">Mixed. Set each action below.</div>}</div>
              <DecisionPick label={r.label} value={value} onChange={(v) => v && setGroup(names, v)} />
            </div>
          );
        })}
      </Section>
      {s.policy.exceptions.length > 0 && (
        <Section title="Stopped asking">
          {s.policy.exceptions.map((e) => (
            <div className="rule-row" key={e.id}>
              <div className="grow">
                <strong>{e.agent} can {tool(e.tool).ask} without asking</strong>
                <div className="faint">For {e.people.join(", ")}</div>
              </div>
              <button className="btn btn-sm" onClick={() => unstand.mutate(e.id)} disabled={unstand.isPending}>Ask again</button>
            </div>
          ))}
        </Section>
      )}
      <Section title="By type of action">
        {(["read", "write", "external"] as const).map((r) => (
          <div className="rule-row" key={r}>
            <div className="grow">
              <strong>{RISK[r].label}</strong>
              <div className="faint">{RISK[r].help}</div>
            </div>
            <DecisionPick label={RISK[r].label} value={defaults[r]} onChange={(v) => commit({ ...defaults, [r]: v as Decision }, tools)} />
          </div>
        ))}
      </Section>
      <Section title="Every action">
        {s.policy.tools.map((t) => (
          <div className="rule-row" key={t.name}>
            <div className="grow">
              <strong>{tool(t.name).label}</strong>
            </div>
            <DecisionPick
              label={tool(t.name).label}
              value={tools[t.name] ?? ""}
              inherit={inherited(t.name)}
              onChange={(v) => {
                const next = { ...tools };
                if (v) next[t.name] = v; else delete next[t.name];
                commit(defaults, next);
              }}
            />
          </div>
        ))}
      </Section>
    </>
  );
}

function Email({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const toast = useToast();
  const email = s.integrations.find((i) => i.name === "email");
  const st = email?.status;
  const mode = useSave("/api/settings/email-mode");
  const job = useQuery({
    queryKey: ["job", "gmail"],
    queryFn: () => api.get<Job>("/api/jobs/gmail"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
  });
  useEffect(() => {
    if (job.data?.status === "done") qc.invalidateQueries({ queryKey: ["settings"] });
  }, [job.data?.status, qc]);
  const connect = useMutation({
    mutationFn: () => api.post<Job>("/api/settings/gmail/connect"),
    onSuccess: (j) => qc.setQueryData(["job", "gmail"], j),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const disconnect = useMutation({
    mutationFn: (address: string) => api.post("/api/settings/gmail/disconnect", { address }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings"] }); toast("Gmail disconnected", "inbox"); },
  });
  const backend = st?.backend ?? email?.settings.backend ?? "outbox";
  return (
    <Section title="Email">
      <div className="field">
        <span>Mode</span>
        <Segmented label="Email mode" value={backend} onChange={(v) => mode.mutate({ backend: v })} options={[
          { value: "gmail", label: "Gmail" },
          { value: "outbox", label: "Practice (nothing is sent)" },
        ]} />
      </div>
      {st && backend !== "gmail" && <Notice hue="inbox" icon={AlertTriangle}>{st.message}</Notice>}
      {st && backend === "gmail" && (
        <div className="field">
          <span>Mailboxes</span>
          {st.state === "missing_file" && <Notice hue="danger" icon={AlertTriangle}>{st.message}</Notice>}
          {(st.mailboxes ?? []).length > 0 && (
            <ul className="mailboxes">
              {(st.mailboxes ?? []).map((m, i) => (
                <li key={m.address || i} data-area="inbox">
                  <CheckCircle2 size={17} />
                  <span className="grow">{m.address || "Connected mailbox"}{i === 0 && (st.mailboxes ?? []).length > 1 && <span className="faint"> · main</span>}</span>
                  {!m.connected && <span className="faint">Needs sign-in</span>}
                  <button className="btn btn-ghost btn-sm" onClick={() => confirm(`Disconnect ${m.address || "this mailbox"}?`) && disconnect.mutate(m.address)}>Disconnect</button>
                </li>
              ))}
            </ul>
          )}
          {st.state !== "missing_file" && (
            <div className="row">
              <GoogleButton onClick={() => connect.mutate()} disabled={job.data?.status === "running"}
                label={(st.mailboxes ?? []).length ? "Add another Google account" : "Sign in with Google"} />
              {job.data?.status === "running" && <span className="faint row gap-8"><Loader2 size={14} className="spin" /> Finish in your browser</span>}
            </div>
          )}
        </div>
      )}
      {job.data?.status === "done" && job.data.result?.address && <p className="faint">Connected {job.data.result.address}.</p>}
      {job.data?.status === "error" && <Notice hue="danger" icon={AlertTriangle}>{job.data.error}</Notice>}
    </Section>
  );
}

function Calendar({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const toast = useToast();
  const st = s.integrations.find((i) => i.name === "calendar")?.status;
  const mode = useSave("/api/settings/calendar-mode");
  const job = useQuery({
    queryKey: ["job", "calendar"],
    queryFn: () => api.get<Job>("/api/jobs/calendar"),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
  });
  useEffect(() => {
    if (job.data?.status === "done") { qc.invalidateQueries({ queryKey: ["settings"] }); qc.invalidateQueries({ queryKey: ["calendar"] }); }
  }, [job.data?.status, qc]);
  const connect = useMutation({
    mutationFn: () => api.post<Job>("/api/settings/calendar/connect"),
    onSuccess: (j) => qc.setQueryData(["job", "calendar"], j),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const disconnect = useMutation({
    mutationFn: () => api.post("/api/settings/calendar/disconnect"),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings"] }); qc.invalidateQueries({ queryKey: ["calendar"] }); toast("Calendar disconnected", "today"); },
  });
  const backend = st?.backend ?? "off";
  return (
    <Section title="Calendar">
      <div className="field">
        <span>Mode</span>
        <Segmented label="Calendar mode" value={backend} onChange={(v) => mode.mutate({ backend: v })} options={[
          { value: "google", label: "Google Calendar" },
          { value: "local", label: "Practice (nobody is invited)" },
          { value: "off", label: "Off" },
        ]} />
      </div>
      {st?.state === "missing_file" && <Notice hue="danger" icon={AlertTriangle}>{st.message}</Notice>}
      {backend === "google" && st?.state === "connected" && (
        <ul className="mailboxes">
          <li data-area="today">
            <CheckCircle2 size={17} />
            <span className="grow">{st.address || "Connected calendar"}</span>
            <button className="btn btn-ghost btn-sm" onClick={() => confirm("Disconnect the calendar?") && disconnect.mutate()}>Disconnect</button>
          </li>
        </ul>
      )}
      {backend === "google" && st?.state === "disconnected" && (
        <div className="row">
          <GoogleButton onClick={() => connect.mutate()} disabled={job.data?.status === "running"} />
          {job.data?.status === "running" && <span className="faint row gap-8"><Loader2 size={14} className="spin" /> Finish in your browser</span>}
        </div>
      )}
      {job.data?.status === "error" && <Notice hue="danger" icon={AlertTriangle}>{job.data.error}</Notice>}
    </Section>
  );
}

function Connections({ s }: { s: Settings }) {
  const servers = s.integrations.find((i) => i.name === "mcp")?.servers ?? [];
  const rows: McpServer[] = servers.some((m) => m.name === "granola") ? servers
    : [...servers, { name: "granola", state: "sign_in", error: null, tools: 0, transport: "http", oauth: true }];
  return (
    <Section title="Other services">
      <ul className="mailboxes">
        {rows.map((m) => <ServerRow key={m.name} m={m} />)}
      </ul>
    </Section>
  );
}

function ServerRow({ m }: { m: McpServer }) {
  const qc = useQueryClient();
  const toast = useToast();
  const jobName = `mcp-${m.name}`;
  const job = useQuery({
    queryKey: ["job", jobName],
    queryFn: () => api.get<Job>(`/api/jobs/${jobName}`),
    enabled: !!m.oauth,
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
  });
  useEffect(() => {
    if (job.data?.status === "done") qc.invalidateQueries({ queryKey: ["settings"] });
  }, [job.data?.status, qc]);
  const signIn = useMutation({
    mutationFn: () => api.post<Job>(`/api/settings/mcp/${m.name}/sign-in`),
    onSuccess: (j) => qc.setQueryData(["job", jobName], j),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const signOut = useMutation({
    mutationFn: () => api.post(`/api/settings/mcp/${m.name}/sign-out`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings"] }); toast(`${humanize(m.name)} disconnected`, "inbox"); },
  });
  const ok = m.state === "connected";
  const running = job.data?.status === "running";
  return (
    <li data-area={ok ? "inbox" : m.state === "sign_in" ? undefined : "danger"}>
      {ok ? <CheckCircle2 size={17} /> : m.state === "sign_in" ? <Plug size={17} /> : <AlertTriangle size={17} />}
      <span className="grow">{humanize(m.name)}</span>
      {running ? <span className="faint row gap-8"><Loader2 size={14} className="spin" /> Finish in your browser</span>
        : job.data?.status === "error" && !ok ? <span className="faint">{job.data.error}</span>
        : <span className="faint">{ok ? `${m.tools} ${m.tools === 1 ? "action" : "actions"}` : m.state === "sign_in" ? "" : m.error}</span>}
      {m.oauth && !ok && !running && <button className="btn btn-sm" onClick={() => signIn.mutate()}>Connect</button>}
      {m.oauth && ok && <button className="btn btn-ghost btn-sm" onClick={() => confirm(`Disconnect ${humanize(m.name)}?`) && signOut.mutate()}>Disconnect</button>}
    </li>
  );
}

const CLAUDE_CODE_URL = "https://claude.com/claude-code";

function Customize({ s }: { s: Settings }) {
  const toast = useToast();
  const open = useMutation({
    mutationFn: () => api.post("/api/claude-code/open"),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const get = () => (native() ? native()!.open_url(CLAUDE_CODE_URL) : window.open(CLAUDE_CODE_URL, "_blank", "noopener"));
  return (
    <Section title="Claude Code">
      {s.claude_code.installed ? (
        <div>
          <button className="btn btn-primary" onClick={() => open.mutate()} disabled={open.isPending} title={s.claude_code.folder}>
            <SquareTerminal size={15} /> Open in Claude Code
          </button>
        </div>
      ) : (
        <Notice hue="settings" icon={AlertTriangle} title="Claude Code isn't installed" action={
          <button className="btn btn-sm" onClick={get}><ExternalLink size={15} /> Get Claude Code</button>
        } />
      )}
    </Section>
  );
}

function Playbooks({ s }: { s: Settings }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [sel, setSel] = useState<string | null>(s.playbooks[0]?.name ?? null);
  const current = s.playbooks.find((p) => p.name === sel);
  const [name, setName] = useState(current?.name ?? "");
  const [text, setText] = useState(current?.text ?? "");
  const [preview, setPreview] = useState(false);
  useEffect(() => { setName(current?.name ?? ""); setText(current?.text ?? ""); setPreview(false); }, [sel, current?.name, current?.text]);
  const save = useMutation({
    mutationFn: () => api.put(`/api/playbooks/${encodeURIComponent(name)}`, { text, rename_from: sel && sel !== name ? sel : undefined }),
    onSuccess: (r: any) => { qc.invalidateQueries({ queryKey: ["settings"] }); setSel(r.name); toast("Playbook saved", "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const del = useMutation({
    mutationFn: () => api.del(`/api/playbooks/${encodeURIComponent(sel!)}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["settings"] }); setSel(null); toast("Playbook deleted", "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  return (
    <div className="split">
      <nav className="panel sublist" aria-label="Playbooks" data-area="settings">
        <ul>
          {s.playbooks.map((p) => (
            <li key={p.name}><button aria-current={sel === p.name} onClick={() => setSel(p.name)}>{humanize(p.name)}</button></li>
          ))}
        </ul>
        <div className="pad-12"><button className="btn btn-sm w-full" onClick={() => { setSel(null); setName(""); setText(""); }}><Plus size={15} /> New playbook</button></div>
      </nav>
      <Section title={sel ? humanize(sel) : "New playbook"} foot={
        <>
          {sel && <button className="btn btn-ghost btn-danger" onClick={() => confirm("Delete this playbook?") && del.mutate()}><Trash2 size={15} /> Delete</button>}
          <span className="grow" />
          <SaveBtn m={save} onClick={() => save.mutate()} />
        </>
      }>
        <Field label="Name"><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. client-onboarding" /></Field>
        <div className="field">
          <div className="row between">
            <span>Instructions</span>
            <Segmented label="Mode" value={preview ? "p" : "e"} onChange={(v) => setPreview(v === "p")} options={[{ value: "e", label: "Write" }, { value: "p", label: "Preview" }]} />
          </div>
          {preview ? <div className="panel panel-pad"><Markdown text={text || "_Empty_"} /></div> : (
            <textarea className="textarea" rows={16} value={text} onChange={(e) => setText(e.target.value)} />
          )}
        </div>
      </Section>
    </div>
  );
}

const PRESETS: { id: string; label: string; kind: ProviderKind; base_url: string; key: boolean; completion?: boolean }[] = [
  { id: "openai", label: "OpenAI", kind: "openai_compatible", base_url: "https://api.openai.com/v1", key: true, completion: true },
  { id: "openrouter", label: "OpenRouter", kind: "openai_compatible", base_url: "https://openrouter.ai/api/v1", key: true },
  { id: "gemini", label: "Google Gemini", kind: "openai_compatible", base_url: "https://generativelanguage.googleapis.com/v1beta/openai", key: true },
  { id: "zai", label: "Z.ai (GLM)", kind: "openai_compatible", base_url: "https://api.z.ai/api/paas/v4", key: true },
  { id: "deepseek", label: "DeepSeek", kind: "openai_compatible", base_url: "https://api.deepseek.com/v1", key: true },
  { id: "local", label: "Local server", kind: "openai_compatible", base_url: "http://localhost:8000/v1", key: false },
  { id: "anthropic2", label: "Anthropic (another key)", kind: "anthropic", base_url: "", key: true },
  { id: "custom", label: "Other (OpenAI-compatible)", kind: "openai_compatible", base_url: "", key: true },
];
const TIER_ROWS = [["haiku", "Haiku"], ["sonnet", "Sonnet"], ["opus", "Opus"]] as const;

const splitRef = (ref: string, names: string[], main: string): [string, string] => {
  const i = ref.indexOf(":");
  return i > 0 && names.includes(ref.slice(0, i)) ? [ref.slice(0, i), ref.slice(i + 1)] : [main, ref];
};

function useModelsSave() {
  const qc = useQueryClient();
  const toast = useToast();
  return (label: string) => ({
    onSuccess: (s: Settings) => { qc.setQueryData(["settings"], s); toast(label, "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
}

function ProviderRow({ p, s, onModels }: { p: ProviderRow; s: Settings; onModels: (name: string, ids: string[]) => void }) {
  const toast = useToast();
  const done = useModelsSave();
  const [key, setKey] = useState("");
  const body = { kind: p.kind, base_url: p.base_url, needs_key: p.key_set !== null, max_tokens_param: p.max_tokens_param };
  const save = useMutation({ mutationFn: (k: string) => api.put<Settings>(`/api/settings/providers/${p.name}`, { ...body, key: k }), ...done("Key saved") });
  const remove = useMutation({ mutationFn: () => api.del<Settings>(`/api/settings/providers/${p.name}`), ...done("Removed") });
  const check = useMutation({
    mutationFn: () => api.get<{ models: string[] }>(`/api/settings/providers/${p.name}/models`),
    onSuccess: (r) => { onModels(p.name, r.models); toast(`${p.name}: ${r.models.length} models`, "settings"); },
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const keyEditable = !p.main || (p.kind === "anthropic" && !p.base_url);
  return (
    <div className="stack gap-8">
      <div className="row nowrap">
        <strong>{p.name}</strong>
        <span className="muted mono grow ellipsis">{p.base_url || (p.kind === "anthropic" ? "Anthropic" : "")}</span>
        {p.key_set === false && <span className="chip" data-area="danger">No key</span>}
        <button className="btn btn-sm" onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />} Check
        </button>
        {!p.main && <button className="btn btn-ghost btn-icon btn-danger" aria-label={`Remove ${p.name}`} onClick={() => confirm(`Remove ${p.name}?`) && remove.mutate()}><Trash2 size={16} /></button>}
      </div>
      {keyEditable && p.key_set !== null && (
        <form className="row nowrap" onSubmit={(e) => { e.preventDefault(); if (key.trim()) { save.mutate(key.trim()); setKey(""); } }}>
          <input className="input grow" type="password" autoComplete="off" spellCheck={false} placeholder={p.key_set ? "Replace key" : "API key"} value={key} onChange={(e) => setKey(e.target.value)} aria-label={`${p.name} API key`} />
          <button className="btn" disabled={!key.trim() || save.isPending}>Save</button>
          {p.key_set && p.main && <button type="button" className="btn btn-ghost" onClick={() => confirm("Remove the API key?") && save.mutate("")}>Remove</button>}
        </form>
      )}
      {s.desktop && p.key_set && p.main && <small className="muted">Saved in your keychain</small>}
    </div>
  );
}

function AddProvider({ taken }: { taken: string[] }) {
  const done = useModelsSave();
  const [preset, setPreset] = useState(PRESETS[0]);
  const [name, setName] = useState(PRESETS[0].id);
  const [url, setUrl] = useState(PRESETS[0].base_url);
  const [key, setKey] = useState("");
  const pick = (id: string) => {
    const p = PRESETS.find((x) => x.id === id)!;
    setPreset(p); setUrl(p.base_url);
    let n = p.id === "anthropic2" ? "anthropic2" : p.id, i = 2;
    while (taken.includes(n)) n = `${p.id}${i++}`;
    setName(n);
  };
  const add = useMutation({
    mutationFn: () => api.put<Settings>(`/api/settings/providers/${name.trim()}`, {
      kind: preset.kind, base_url: url.trim(), key: preset.key ? key.trim() : undefined, needs_key: preset.key,
      max_tokens_param: preset.completion ? "max_completion_tokens" : "max_tokens",
    }),
    ...done("Provider added"),
  });
  const ok = name.trim() && !taken.includes(name.trim()) && (preset.kind === "anthropic" || url.trim()) && (!preset.key || key.trim());
  return (
    <form className="stack" onSubmit={(e) => { e.preventDefault(); if (ok) add.mutate(undefined, { onSuccess: () => { setKey(""); pick(preset.id); } }); }}>
      <div className="form-grid">
        <Field label="Provider">
          <select className="select" value={preset.id} onChange={(e) => pick(e.target.value)}>
            {PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
        </Field>
        <Field label="Name"><input className="input" value={name} onChange={(e) => setName(e.target.value.toLowerCase())} /></Field>
        {preset.kind !== "anthropic" && <Field label="Address"><input className="input mono" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…/v1" /></Field>}
        {preset.key && <Field label="API key"><input className="input" type="password" autoComplete="off" spellCheck={false} value={key} onChange={(e) => setKey(e.target.value)} /></Field>}
      </div>
      <div><button className="btn" disabled={!ok || add.isPending}>{add.isPending ? <Loader2 size={15} className="spin" /> : <Plus size={15} />} Add provider</button></div>
    </form>
  );
}

function price(s: Settings, provider: string, model: string) {
  const p = s.models.pricing[`${provider}:${model}`] ?? s.models.pricing[model];
  return p ? `$${p.input} / $${p.output}` : "";
}

function ModelChoice({ value, onChange, s, found, label }: { value: [string, string]; onChange: (v: [string, string]) => void; s: Settings; found: Record<string, string[]>; label: string }) {
  const [prov, model] = value;
  const list = `models-${label}`;
  return (
    <tr>
      <td><strong>{label}</strong></td>
      <td>
        <select className="select" aria-label={`${label} provider`} value={prov} onChange={(e) => onChange([e.target.value, model])}>
          {s.models.providers.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
        </select>
      </td>
      <td>
        <input className="input mono" aria-label={`${label} model`} list={list} value={model} onChange={(e) => onChange([prov, e.target.value])} />
        <datalist id={list}>{(found[prov] ?? []).map((m) => <option key={m} value={m} />)}</datalist>
      </td>
      <td className="muted mono nobreak">{price(s, prov, model)}</td>
    </tr>
  );
}

function Models({ s, found }: { s: Settings; found: Record<string, string[]> }) {
  const names = s.models.providers.map((p) => p.name);
  const main = s.models.providers.find((p) => p.main)?.name ?? names[0];
  const init = () => ({
    gabe: splitRef(s.models.gabe, names, main),
    ...Object.fromEntries(TIER_ROWS.map(([t]) => [t, splitRef(s.models.tiers[t] ?? "", names, main)])),
  }) as Record<string, [string, string]>;
  const [f, setF] = useState(init);
  useEffect(() => setF(init()), [JSON.stringify(s.models)]); // eslint-disable-line react-hooks/exhaustive-deps
  const done = useModelsSave();
  const save = useMutation({
    mutationFn: () => api.put<Settings>("/api/settings/models", {
      gabe: f.gabe.join(":"),
      tiers: Object.fromEntries(TIER_ROWS.map(([t]) => [t, f[t][1].trim() ? f[t].join(":") : ""])),
    }),
    ...done("Saved"),
  });
  return (
    <Section title="Models" foot={<SaveBtn m={save} onClick={() => save.mutate()} />}>
      <div className="table-wrap">
        <table className="table">
          <thead><tr><th /><th>Provider</th><th>Model</th><th>$/M in / out</th></tr></thead>
          <tbody>
            <ModelChoice label={s.assistant_name} value={f.gabe} onChange={(v) => setF({ ...f, gabe: v })} s={s} found={found} />
            {TIER_ROWS.map(([t, label]) => <ModelChoice key={t} label={label} value={f[t]} onChange={(v) => setF({ ...f, [t]: v })} s={s} found={found} />)}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function Model({ s }: { s: Settings }) {
  const total = s.usage.reduce((a, d) => ({ input: a.input + d.input, output: a.output + d.output }), { input: 0, output: 0 });
  const [found, setFound] = useState<Record<string, string[]>>({});
  return (
    <>
      {s.models.error && <Notice hue="danger" icon={AlertTriangle} title={s.models.error} />}
      <Section title="Providers">
        {s.models.providers.map((p) => <ProviderRow key={p.name} p={p} s={s} onModels={(n, ids) => setFound({ ...found, [n]: ids })} />)}
        <hr className="divider" />
        <AddProvider taken={s.models.providers.map((p) => p.name)} />
      </Section>
      {s.models.providers.length > 0 && <Models s={s} found={found} />}
      <Section title="Usage (last 30 days)">
        {s.usage.length === 0 ? <p className="muted">No usage recorded yet.</p> : (
          <>
            <p><strong>{(total.input / 1000).toFixed(0)}k</strong> tokens in · <strong>{(total.output / 1000).toFixed(0)}k</strong> tokens out</p>
            <table className="table">
              <thead><tr><th>Day</th><th>In</th><th>Out</th><th>Cached</th></tr></thead>
              <tbody>{s.usage.map((d) => <tr key={d.date}><td>{d.date}</td><td>{d.input.toLocaleString()}</td><td>{d.output.toLocaleString()}</td><td>{d.cached.toLocaleString()}</td></tr>)}</tbody>
            </table>
          </>
        )}
      </Section>
    </>
  );
}

const short = (sha?: string | null) => (sha ? sha.slice(0, 7) : "unknown");
const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");

function UpdatesTab() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data: u } = useQuery({
    queryKey: ["updates"],
    queryFn: () => api.get<Updates>("/api/updates"),
    refetchInterval: (q) => (q.state.data?.state === "installing" ? 3000 : false),
  });
  const set = (d: Updates) => qc.setQueryData(["updates"], d);
  const onError = (e: Error) => toast(e.message, "danger");
  const check = useMutation({ mutationFn: () => api.post<Updates>("/api/updates/check"), onSuccess: set, onError });
  const install = useMutation({ mutationFn: () => api.post<Updates>("/api/updates/install"), onSuccess: set, onError });
  const auto = useMutation({ mutationFn: (v: boolean) => api.put<Updates>("/api/updates/settings", { auto: v }), onSuccess: set, onError });
  const channel = useMutation({ mutationFn: (v: Updates["channel"]) => api.put<Updates>("/api/updates/settings", { channel: v }), onSuccess: set, onError });
  const [token, setToken] = useState("");
  const saveToken = useMutation({
    mutationFn: (t: string) => api.put<Updates>("/api/updates/token", { token: t }),
    onSuccess: (d) => { setToken(""); set(d); toast("Token saved", "settings"); },
    onError,
  });
  useEffect(() => { if (u && !u.checked && u.supported) check.mutate(); }, [u?.checked]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!u) return <div className="panel"><SkeletonList rows={3} /></div>;
  const busy = u.state === "installing" || install.isPending;
  return (
    <>
      <Section title="Version" foot={u.supported && (
        <>
          <button className="btn" onClick={() => check.mutate()} disabled={check.isPending || busy}>
            <RefreshCw size={15} className={check.isPending ? "spin" : undefined} /> Check now
          </button>
          <span className="grow" />
          {(u.state === "available" || busy) && (
            <button className="btn btn-primary" onClick={() => install.mutate()} disabled={busy}>
              {busy ? <Loader2 size={15} className="spin" /> : <Download size={15} />} {busy ? "Installing" : "Update now"}
            </button>
          )}
        </>
      )}>
        <table className="table">
          <tbody>
            <tr><th>Installed</th><td>Gabe {u.installed.version} <span className="faint"><code>{short(u.installed.commit)}</code> {when(u.installed.built)}</span></td></tr>
            {u.latest && <tr><th>Latest</th><td>{u.latest.version ? `Gabe ${u.latest.version}` : <code>{short(u.latest.sha)}</code>} {u.latest.message} <span className="faint">{when(u.latest.date)}</span></td></tr>}
            <tr><th>Source</th><td><code>{u.repo}</code> · <code>{u.kind === "source" ? u.branch : u.channel}</code></td></tr>
          </tbody>
        </table>
        {!u.supported && <Notice hue="settings" icon={AlertTriangle}>This copy can't update itself.</Notice>}
        {u.state === "current" && <Notice hue="tasks" icon={CheckCircle2} title="Up to date" />}
        {u.state === "restart" && <Notice hue="tasks" icon={CheckCircle2} title="Restart Gabe to finish" />}
        {u.state === "installing" && <Notice hue="settings" icon={Loader2} title="Installing. Gabe will reopen." />}
        {u.error && <Notice hue="danger" icon={AlertTriangle}>{u.error}</Notice>}
        {u.state === "available" && (u.commits?.length ?? 0) > 0 && (
          <div className="field">
            <span>{u.behind} new</span>
            <ul className="stack gap-4">
              {u.commits!.map((c) => <li key={c.sha}><code className="faint">{short(c.sha)}</code> {c.message}</li>)}
            </ul>
          </div>
        )}
      </Section>
      {u.supported && u.kind !== "source" && (
        <Section title="Automatic updates">
          <div className="row">
            <Segmented label="Update channel" value={u.channel} onChange={(v) => channel.mutate(v)} options={[
              { value: "stable", label: "Stable" },
              { value: "beta", label: "Beta" },
            ]} />
            <Segmented label="Automatic updates" value={u.auto ? "on" : "off"} onChange={(v) => auto.mutate(v === "on")} options={[
              { value: "on", label: "Install when idle" },
              { value: "off", label: "Ask first" },
            ]} />
          </div>
        </Section>
      )}
      {u.supported && u.token && (
        <Section title="GitHub token">
          {u.token && <Notice hue="tasks" icon={CheckCircle2} title={{ keychain: "Saved in your keychain", env: "From the environment", gh: "From the GitHub CLI" }[u.token]} action={
            u.token === "keychain" && <button className="btn btn-sm" onClick={() => confirm("Remove the GitHub token?") && saveToken.mutate("")}>Remove</button>
          } />}
          <form className="row nowrap" onSubmit={(e) => { e.preventDefault(); if (token.trim()) saveToken.mutate(token.trim()); }}>
            <input className="input grow" type="password" autoComplete="off" spellCheck={false} placeholder={u.token ? "Replace token" : "github_pat_…"} value={token} onChange={(e) => setToken(e.target.value)} aria-label="GitHub token" />
            <button className="btn btn-primary" disabled={!token.trim() || saveToken.isPending}>Save</button>
          </form>
        </Section>
      )}
    </>
  );
}

const FAQ_STATE: Record<Faq["status"]["state"], string> = { off: "Off", missing_tokens: "Needs tokens", connecting: "Connecting", connected: "Connected", error: "Can't connect" };

/** The FAQ bot is its own Slack app, set up on its own page. */
function FaqBotSlack() {
  const { data: f } = useQuery({ queryKey: ["faq"], queryFn: () => api.get<Faq>("/api/faq") });
  if (!f) return null;
  const st = f.enabled ? f.status?.state ?? "off" : "off";
  return (
    <Section title="FAQ bot in Slack">
      <div className="row gap-8">
        <span className="grow">{FAQ_STATE[st] ?? "Off"}{f.enabled && f.status?.workspace ? ` · ${f.status.workspace}` : ""}</span>
        <Link className="btn btn-sm" to="/agents/faq">Open</Link>
      </div>
    </Section>
  );
}

function ConnectionsTab({ s }: { s: Settings }) {
  return <><Email s={s} /><Calendar s={s} /><SlackWatchPage /><FaqBotSlack /><Connections s={s} /></>;
}

function NotesTab(_: { s: Settings }) {
  return <NotesList />;
}

function ThisComputer() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data: li } = useQuery({ queryKey: ["login-item"], queryFn: () => api.get<LoginItem>("/api/settings/login-item") });
  const save = useMutation({
    mutationFn: (enabled: boolean) => api.put<LoginItem>("/api/settings/login-item", { enabled }),
    onSuccess: (d) => qc.setQueryData(["login-item"], d),
    onError: (e: Error) => toast(e.message, "danger"),
  });
  const nat = native();
  if (!li?.supported && !nat) return null;
  return (
    <Section title="This computer">
      <div className="row">
        {li?.supported && (
          <Segmented label="Open at sign-in" value={li.enabled ? "on" : "off"} onChange={(v) => save.mutate(v === "on")} options={[
            { value: "on", label: "Open at sign-in" },
            { value: "off", label: "Only when I open it" },
          ]} />
        )}
        <span className="grow" />
        {nat && <button className="btn" onClick={() => nat.open_logs()}><FolderOpen size={15} /> Logs</button>}
      </div>
    </Section>
  );
}

function Advanced({ s }: { s: Settings }) {
  return <><Model s={s} /><Customize s={s} /><UpdatesTab /><ThisComputer /></>;
}

export default function SettingsPage() {
  const { tab = "company" } = useParams<{ tab: string }>();
  const { data, isLoading, error } = useQuery({ queryKey: ["settings"], queryFn: () => api.get<Settings>("/api/settings") });
  const tabs = useRef<HTMLElement>(null);
  useEffect(() => { tabs.current?.querySelector(".active")?.scrollIntoView({ block: "nearest", inline: "nearest" }); }, [tab]);
  if (MOVED[tab]) return <Navigate to={MOVED[tab]} replace />;
  const Body = { company: Company, brief: Brief, rules: Rules, connections: ConnectionsTab, playbooks: Playbooks, notes: NotesTab, advanced: Advanced }[tab as Tab] ?? Company;
  return (
    <>
      <PageHeader area="settings" actions={<ThemeSwitch />} />
      <div className="settings">
        <nav ref={tabs} className="settings-tabs" aria-label="Settings sections" data-area="settings">
          {TABS.map(([id, label]) => <NavLink key={id} to={`/settings/${id}`} className={tab === id ? "active" : undefined}>{label}</NavLink>)}
        </nav>
        <div className="grow">
          {isLoading ? <div className="panel"><SkeletonList rows={4} /></div>
            : error ? <Notice hue="danger" icon={AlertTriangle}>{(error as Error).message}</Notice>
            : data && <Body key={tab + JSON.stringify(data).length} s={data} />}
        </div>
      </div>
    </>
  );
}
