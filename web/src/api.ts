// Small fetch wrapper. Errors carry the server's plain-English message.
export class ApiError extends Error {}

// The desktop app opens the page with a per-launch token in the URL hash; every API call sends it.
const TOKEN = (() => {
  const m = location.hash.match(/(?:^#|&)t=([^&]+)/);
  if (m) {
    try { sessionStorage.setItem("gabe-token", m[1]); } catch { /* ignore */ }
    history.replaceState(null, "", location.pathname + location.search);
    return m[1];
  }
  try { return sessionStorage.getItem("gabe-token") ?? ""; } catch { return ""; }
})();

type NativeApi = {
  save_text(filename: string, content: string): Promise<boolean>;
  open_url(url: string): Promise<void>;
  open_logs(): Promise<void>;
};
/** Native features in the desktop app; undefined in a browser. */
export const native = (): NativeApi | undefined => (window as any).pywebview?.api;

export async function getText(url: string): Promise<string> {
  const res = await fetch(url, { headers: TOKEN ? { "X-Gabe-Token": TOKEN } : undefined });
  if (!res.ok) throw new ApiError("Couldn't export. Try again.");
  return res.text();
}

async function call<T>(method: string, url: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url, {
      method,
      headers: {
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...(TOKEN ? { "X-Gabe-Token": TOKEN } : {}),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError("Can't reach Gabe. Try restarting the app.");
  }
  if (!res.ok) {
    let msg = `Something went wrong (error ${res.status}).`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") msg = data.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(msg);
  }
  return res.json() as Promise<T>;
}

export const api = {
  get: <T>(url: string) => call<T>("GET", url),
  post: <T>(url: string, body: unknown = {}) => call<T>("POST", url, body),
  put: <T>(url: string, body: unknown) => call<T>("PUT", url, body),
  patch: <T>(url: string, body: unknown) => call<T>("PATCH", url, body),
  del: <T>(url: string) => call<T>("DELETE", url),
};

// ---- Types -------------------------------------------------------------------

export type Job = { name: string; status: "idle" | "running" | "done" | "error"; error?: string | null; result?: any; started?: string; finished?: string | null };

export type Overview = {
  assistant: string;
  company: string;
  timezone: string;
  today: string;
  approvals_pending: number;
  tasks: { active: number; overdue: number; due_today: number; due_week: number; blocked: number };
  notes: number;
  latest_brief: { date: string; title: string; text: string } | null;
  next_brief: string | null;
  brief_job: Job | null;
  email: EmailStatus;
  calendar: CalendarStatus;
};

export type CalendarStatus = { state: "off" | "practice" | "missing_file" | "disconnected" | "connected" | "error"; message: string; address?: string; backend?: string };
export type CalendarEvent = {
  id: string; title: string; start: string; end: string; all_day: boolean; location?: string; video_link?: string;
  attendees?: { email: string; name?: string; response: string }[]; organizer?: string; my_response?: string;
};

export type EmailStatus = { state: "off" | "practice" | "missing_file" | "disconnected" | "connected" | "error"; message: string; address?: string; backend?: string; mailboxes?: { address: string; connected: boolean }[] };

export type Task = {
  id: string; title: string; owner: string; due: string | null; notes: string; project: string;
  status: TaskStatus; created: string; source?: string; link?: string;
  snoozed_until?: string | null; snoozed?: boolean;
  handled_by?: { agent: string; agent_id: string; session_id: string; at: string };
};
export type Schedule = {
  id: string; name: string; instruction: string; when: string; every_minutes: number | null; at: string | null;
  days: string[]; between: string | null; paused: boolean; next_run: string | null; last_run: string | null; runs: number; session_id: string | null;
  member?: string | null; member_name?: string | null;
  on_slack_message?: boolean; after_meetings?: boolean; meetings_matching?: string | null;
};
export type TaskStatus = "open" | "in_progress" | "blocked" | "done" | "cancelled";

export type Note = { id: string; topic: string; note: string; tags: string[]; created: string; edited?: string };

export type Approval = {
  kind?: "approval" | "question"; answer?: string;
  id: string; status: "pending" | "approved" | "rejected" | "expired" | "answered"; created: string; decided: string | null;
  session_id: string; session_title: string; tool: string; risk: string; integration: string; description: string;
  args: Record<string, any>; original_args?: Record<string, any>; reason: string; note: string; edited: boolean;
  decided_by?: string; live?: boolean; agent?: string;
  offer?: StandingOffer | null;
};
export type FollowUp = {
  id: string; source: "brief" | "email" | "waiting"; kind: "reply" | "task" | "prepare" | "chase"; title: string; detail: string;
  status: "open" | "done" | "dismissed"; created: string; snoozed_until?: string | null;
  waiting_id?: string; since?: string; link?: string;
  email?: { id: string; account: string; from: string; subject: string; to?: string };
  draft?: { to: string[]; subject: string; body: string };
};
export type Waiting = {
  id: string; source: "email" | "slack" | "manual"; who: string; what: string; since: string; due: string | null;
  status: "open" | "resolved" | "dismissed"; note?: string; link?: string; chased: string | null;
  snoozed_until?: string | null; snoozed: boolean; age: string;
  email?: { id: string; thread_id: string; account: string; to: string; subject: string };
};
export type StandingOffer = { agent: string; tool: string; people: string[] };
export type Standing = StandingOffer & { id: string };

export type ActivityItem =
  | { kind: "tool"; agent: string; tool: string; input: any; outcome: string; ts: string }
  | { kind: "thought"; agent: string; text: string; ts: string }
  | { kind: "approval"; approval_id: string; tool: string; ts: string }
  | { kind: "resumed"; ts: string };

export type Notice = { id: string; kind: "done" | "failed"; title: string; body: string; session_id: string | null; agent: string | null; ts: string };
export type Message = { task?: { id: string; title: string }; auto?: boolean; fix_session?: string; id: string; role: "user" | "assistant"; text: string; ts: string; status: "done" | "working" | "waiting" | "error" | "interrupted"; activity: ActivityItem[] };
export type Session = { agent?: string | null; id: string; title: string; created: string; updated: string; status: "idle" | "running"; messages: Message[]; memory_reset?: boolean };
export type SessionSummary = { agent?: string | null; id: string; title: string; updated: string; status: string; count: number; preview: string };

export type AuditRow = { ts: string; agent: string; tool: string; input: any; outcome: string; error?: boolean; message_id?: string };

export type Email = { account?: string; id: string; from: string; to: string; subject: string; date: string; unread: boolean; snippet: string };
export type Triage = { category: "reply" | "fyi" | "ignore"; owner: string; reason: string };

export type McpServer = { name: string; state: "connected" | "sign_in" | "error"; error: string | null; tools: number; transport: "stdio" | "http"; oauth?: boolean };

export type PolicyRow = { name: string; risk: string; integration: string; description: string; decision: Decision; source: string };
export type Decision = "allow" | "ask" | "deny";
export type ProviderKind = "anthropic" | "openai_compatible";
export type ProviderRow = { name: string; kind: ProviderKind; main: boolean; base_url: string; key_set: boolean | null; max_tokens_param: string };
export type Settings = {
  assistant_name: string;
  company: { name: string; timezone: string; profile: string; facts: Record<string, string> };
  briefing: { time: string; days: string[]; email_to: string[] };
  policy: { defaults: Record<string, Decision>; tools: PolicyRow[]; integrations: Record<string, Decision>; exceptions: Standing[] };
  delegates: { name: string; description: string; instructions: string; tools: string[] | null }[];
  all_tools: string[];
  provider: Record<string, any>;
  models: {
    providers: ProviderRow[];
    gabe: string;
    tiers: Record<string, string>;
    pricing: Record<string, { input: number; output: number; cache_read?: number; cache_write?: number }>;
    error?: string;
  };
  integrations: { name: string; settings: Record<string, any>; status?: EmailStatus & CalendarStatus; servers?: McpServer[] }[];
  playbooks: { name: string; text: string }[];
  usage: { date: string; input: number; output: number; cached: number; steps: number }[];
  config_path: string;
  desktop: boolean;
  claude_code: { installed: boolean; folder: string };
};

export type AgentStatus = "idle" | "working" | "waiting" | "paused";
export type AgentNow = { kind: "tool"; tool: string; input: any; outcome: string; ts: string } | { kind: "thought" | "task"; text: string; ts: string };
export type Agent = {
  id: string; name: string; log_name: string; kind: "chief" | "briefing" | "member"; role: string; instructions: string;
  tools: string[]; all_tools?: boolean; paused: boolean; held: boolean; freedom: string | null; model: string | null; model_in_use: string | null;
  rules: Record<string, Decision>; decisions: Record<string, Decision>; company?: Record<string, Decision>;
  reports_to: string; status: AgentStatus; now: AgentNow | null; handed_by: string | null; session: string | null;
  waiting: string[]; asking?: boolean; never_used?: boolean; today: { done: number; problems: number; total: number };
};
export type TimelineItem = { ts: string; minute: number; tool: string; outcome: string; input: any };
export type Proposal = { role: string; name: string; description: string; instructions: string; tools: string[]; reports_to: string; freedom: string; model: string | null };
export type FreedomLevel = { key: string; label: string; explanation: string; ceiling?: Record<string, Decision> };
export type AgentsData = { day: string; today: string; agents: Agent[]; timeline: Record<string, TimelineItem[]>; request: (Job & { result?: Proposal }) | null; freedom_levels: FreedomLevel[] };

export type FaqChannel = { id: string; name: string; private: boolean; member: boolean; members: number | null };
export type FaqDoc = { name: string; entries: number; questions: number; size: number; updated: string; error: string };
export type FaqAnswer = { outcome: "answered" | "not_covered" | "not_a_question" | "no_faq"; text: string | null; redirect: string | null; used: { id: string; question: string; source: string }[] };
export type FaqQuestion = {
  id: string; ts: string; channel: string; channel_name: string; user: string; user_name: string; text: string;
  outcome: string; reply?: string; used?: string[]; error?: string; note?: string;
  team_replies?: { user: string; user_name: string; text: string; ts: string }[];
  resolved?: { question: string; answer: string; posted: boolean; saved: boolean; document: string | null; ts: string };
};
// `enabled: false` comes with no other fields.
export type Faq = {
  enabled: boolean; model: string; tone: string; where_to_look: string; documents: FaqDoc[];
  slack: {
    enabled: boolean; channels: string[]; direct_messages: boolean; answer: "everyone" | "external"; staff: string[];
    follow_ups: boolean; per_user_per_hour: number; notify_channel: string; create_task: boolean; task_owner: string;
    say_so: boolean; holding_reply: string; bot_token_set: boolean; app_token_set: boolean;
  };
  status: { state: "off" | "missing_tokens" | "connecting" | "connected" | "error"; error?: string; workspace?: string };
  reply_rule: Decision; questions: FaqQuestion[]; manifest: string; desktop: boolean;
};

export type SlackWatch = {
  enabled: boolean; manifest: string; desktop: boolean; task_rule: Decision; token_set?: boolean;
  settings?: { direct_messages: boolean; channels: string[]; every_minutes: number; note_tasks: boolean; task_owner: string; model: string };
  status: { state: "off" | "missing_token" | "watching" | "error"; error?: string; user?: string; user_id?: string; workspace?: string; last_scan?: string;
    conversations?: number; missing?: string[]; new_messages?: number; tasks_noted?: number; next_scan?: string; live?: string | null };
  recent?: { ts: string; where: string; who: string; text: string; mine: boolean }[];
  chat: { enabled: boolean; people: string[]; channels: string[]; share: string; approvals: boolean };
  owner: string;
  bot: { status: Faq["status"]; bot_token_set: boolean; app_token_set: boolean };
};

export type Commit = { sha: string; message: string; date: string };
export type Updates = {
  state: "idle" | "current" | "available" | "installing" | "restart" | "error" | "unsupported";
  checked: string | null; error: string | null;
  kind: "mac_app" | "windows_app" | "source" | "package"; supported: boolean;
  installed: { commit: string | null; built: string | null; version: string };
  latest?: Commit & { version?: string | null }; behind?: number | null; commits?: Commit[];
  repo: string; branch: string; channel: "stable" | "beta"; auto: boolean; token: "keychain" | "env" | "gh" | null;
};

export type Setup = { checking: boolean; needs_key: boolean };

export type LoginItem = { supported: boolean; enabled: boolean };
