# Production plan

How Gabe goes from a single-user desktop app (v0.2) to something a company can roll out to
its staff on its own infrastructure. Four aims shape every decision:

- **Agents first.** Work is done by agents that run on their own, on schedules and events,
  under a policy. People direct and approve; they don't drive each step.
- **Easy to use.** Nobody needs YAML, a terminal or IT help to do their job or to set up their
  own agents.
- **Customisable.** Everything company-specific stays configuration: agents, playbooks,
  policy, integrations, models. Every person keeps full control over their own agents, rules
  and settings.
- **Fits existing infrastructure.** Gabe uses the company's identity provider, mail and chat,
  secrets store, model gateway, logging and device management instead of bringing its own.

## Where Gabe is today

What already carries over to production:

- Own agent loop over a provider layer (`gabe/agent.py`, `gabe/providers/`), with a router
  across several providers and per-tier models. Local GLM via any OpenAI-compatible server.
- Policy model (`gabe/policy.py`): allow / ask / deny by risk, integration and tool, with
  per-agent ceilings that can only tighten. Standing approvals.
- Agent hierarchy (`gabe/team.py`): delegation down an org chart, per-member skills,
  freedom level and model.
- Recurring jobs, after-meeting jobs, standing duties (`gabe/schedules.py`, `gabe/meetings.py`).
- MCP client with OAuth (`gabe/integrations/mcp.py`), plug-in integrations by module path.
- Audit log of every tool call, with the delegation path.
- Resumable runs after a crash; approvals that survive a restart.
- Signed-ish desktop builds with auto-update on two channels.

What blocks production:

| Area | Today | Problem at scale |
|---|---|---|
| Storage | JSON files under `data/` (`integrations/_store.py`), `audit.jsonl` | One process, one machine, no concurrent writers, no backup, no query |
| Users | One person per install, no sign-in | No shared agents, no per-user identity in tools or audit |
| Runtime | Runs on threads inside the desktop app; approvals block a thread (`web/state.py`) | Agents stop when the laptop sleeps; runs can't move between machines |
| Scheduling | 20 s tick in the app process | Missed while the app is closed; can't run for a team |
| Mail / calendar / chat | Google Workspace and Slack only | Most corporate buyers are on Microsoft 365 and Teams |
| Secrets | OS keychain on the user's machine | No central rotation or revocation |
| Models | Anthropic API key per user, or a local server | Companies route through Bedrock / Vertex / Azure / an internal gateway |
| Ops | Local log files | No metrics, traces or alerting; audit not in the SIEM |
| Distribution | Unnotarised Mac app, unsigned Windows installer, GitHub updates | Blocked by MDM and endpoint security; IT can't pin versions |
| Security | Prompt injection handled by policy only | Email and Slack content reach agents that hold write tools |

## Target shape

One codebase, two ways to run it.

```
 Personal mode (today)                 Organisation mode (new)
 ┌──────────────────────┐              ┌───────────────── company VPC / on-prem ─────────────────┐
 │ Desktop app          │              │  Gabe Server (container)                                 │
 │  UI + server + agent │              │   API ─ auth (OIDC/SAML) ─ admin + per-user scopes        │
 │  SQLite in data/     │              │   Workers: agent runs, schedules, event triggers          │
 └──────────────────────┘              │   Postgres: tasks, memory, runs, approvals, audit         │
                                       │   Secrets: Vault / AWS SM / Azure KV / GCP SM             │
                                       │   Models: Anthropic, Bedrock, Vertex, Azure, local vLLM   │
                                       │   Telemetry: OpenTelemetry → company stack; audit → SIEM  │
                                       └──────────▲──────────────▲──────────────▲─────────────────┘
                                                  │              │              │
                                   Desktop app (thin client)   Slack / Teams   Gabe as MCP server
                                   or browser                                  (other agents call it)
```

- **Personal mode** stays: one person, one machine, no server. It moves from JSON files to
  SQLite through the same storage interface Organisation mode uses.
- **Organisation mode** is a container the company runs (Docker Compose for a pilot, a Helm
  chart for production). Agents run on workers, not on laptops. The desktop app connects to it
  and becomes a client: same screens, same controls.
- **Single-tenant by default.** Each company runs its own instance, so data stays in its
  network and on its chosen model. A hosted multi-tenant offering is a later, separate decision.

## Workstreams

### 1. Runtime and storage

1. **Storage interface.** One repository layer for tasks, notes/memory, follow-ups, waiting-on,
   schedules, sessions, approvals, usage and audit. Backends: SQLite (personal) and Postgres
   (organisation). Every row carries `org_id` and `owner_id`. Migrations with Alembic. A
   one-time importer reads an existing `data/` folder.
2. **Runs as records.** A run is a row with its conversation state, status and steps.
   An `ask` decision writes an approval row and parks the run; deciding it re-queues the run.
   No thread waits. This replaces the `threading.Event` approach in `web/state.py` and makes
   "resume after restart" the normal path rather than a recovery path.
3. **Workers and a queue.** Postgres-backed queue (`SELECT … FOR UPDATE SKIP LOCKED`) so there's
   no extra broker to run. API and workers scale separately. Each run has a lease, a heartbeat
   and the existing two-retry limit.
4. **Scheduler as a service.** One leader (Postgres advisory lock) enqueues due jobs,
   after-meeting jobs and polling scans (mail, Slack). Same rules as `claim_due` today.
5. **Event triggers.** Webhooks and push subscriptions (Gmail push, Microsoft Graph change
   notifications, Slack/Teams events) start runs directly, instead of only polling.
6. **Async agent loop.** Move `Agent` and providers to async so one worker holds many runs
   waiting on model calls. MCP sessions move from the daemon-thread loop to the worker's loop.
7. **Chat memory across restarts** (roadmap item 3) comes for free once conversation state is
   stored with the run.

### 2. Agents

1. **Portable agent definitions.** An agent is a folder: `agent.yaml` (job, manager, skills,
   freedom, model, triggers) plus playbooks as Markdown in the Agent Skills (`SKILL.md`)
   format. Export, import, copy between people and keep in git. `team.yaml` becomes a list of
   these.
2. **Personal and shared agents.** Each person has their own Gabe and team. An organisation can
   also publish shared agents (for example an IT-request triage agent or a finance close
   agent) that people add to their team, copy and change. A copy is the person's own.
3. **Acting as whom.** Every tool call records the person it's for and the agent that made it.
   Agents use delegated OAuth tokens of the person they work for; shared agents can have a
   service identity of their own. The audit row carries both.
4. **Triggers on the agent.** Schedules, after-meeting, "when an email matches", "when a Slack
   or Teams message mentions", webhook. Same UI as recurring jobs today.
5. **Budgets.** Per agent and per person: tokens/cost per day, max steps per run, max
   concurrent runs. Hitting a limit pauses the agent and shows in Needs you.
6. **Evals.** Each built-in agent ships with a small eval set (fixtures from the scripted
   provider in `tests/`). Run on every model or prompt change and before switching provider
   (roadmap item 6). Companies can add their own cases from real, approved runs.
7. **Gabe as an MCP server.** Expose tasks, notes, briefs and "give this to an agent" over MCP,
   so Claude, Copilot or a company's own agents can use Gabe, under the same policy.
8. **Agent templates.** A library of starter agents by role (EA, ops lead, recruiter
   coordinator, sales ops, IT helpdesk), each a folder as in 2.1.

### 3. Ease of use

1. **Setup in the app, end to end.** Sign in with the company account; Gabe finds the
   person's mail, calendar and chat from the identity provider; one screen to pick starter
   agents. No API key step in Organisation mode.
2. **Admin console** for whoever runs the instance: connections, model providers, org
   defaults, shared agents, usage, audit search, health. Same plain-language style as the rest
   of the app. It manages the instance; it sets no rules that bind staff.
3. **"What would happen" preview.** Before saving a policy or agent change, show which recent
   actions would now be allowed, asked or blocked.
4. **Readable failures.** A disconnected integration, an expired token or a model outage shows
   as one Needs you item with a fix button, not a log line.
5. **Clients where people already are.** Desktop app, browser (Organisation mode), Slack,
   Teams, and email replies to the brief.

### 4. Customisability

1. **Layered settings.** Organisation defaults → team defaults → person. Organisation and team
   layers only set starting values; they never limit what a person can choose. A person sees
   and can change every setting for themselves, and the layer a value came from is shown.
2. **Config as code.** The whole instance (agents, playbooks, policy, connections without
   secrets) exports to and imports from a git repo. Optional GitOps: the server applies a
   branch. The `change_gabe` Claude Code flow keeps working against that repo.
3. **Stable integration SDK.** Freeze `setup(registry, ctx)` and `Risk` as a versioned API,
   publish it as `gabe-sdk`, document it, and add a test harness. MCP stays the default for
   anything that already has a server.
4. **Model choice per agent and per task**, across any configured provider (already in the
   router); add Bedrock, Vertex and Azure as provider kinds.
5. **Branding and voice** per organisation: name, mark, email templates, writing style
   playbook.

### 5. Corporate infrastructure

| Need | Plan |
|---|---|
| Sign-in | OIDC and SAML (Okta, Entra ID, Google Workspace). Roles: admin, member. |
| User lifecycle | SCIM: accounts created and removed from the IdP; leaving staff's agents paused and tokens revoked. |
| Mail, calendar | Microsoft 365 via Graph (Outlook mail, calendar, To Do) alongside Gmail. Shared mailboxes. |
| Chat | Microsoft Teams bot (chat with Gabe, approvals, brief) alongside Slack. |
| Docs and tickets | MCP first (SharePoint/Drive, Jira, ServiceNow, Linear); native connectors only where MCP falls short. |
| Secrets | Pluggable store: env, Vault, AWS Secrets Manager, Azure Key Vault, GCP Secret Manager. Keychain stays for Personal mode. |
| Models | Anthropic API, Amazon Bedrock, Google Vertex AI, Azure AI Foundry, OpenAI-compatible (vLLM/SGLang, internal gateways). Per-provider base URL, headers and mTLS. |
| Network | HTTP(S) proxy and custom CA support everywhere; documented egress allowlist; runs with no inbound internet (Socket Mode / outbound-only where possible). |
| Logging | OpenTelemetry traces and metrics; structured JSON logs; audit stream to SIEM (Splunk HEC, syslog, S3/Blob, webhook). |
| Data | Retention per data type, legal-hold flag, per-user export and delete, region pinning. A DLP check before `external` actions, offered as a rule each person can turn on. |
| Devices | Notarised Mac app, signed MSI for Windows, MDM config profiles (server URL, update channel, auto-update on/off) for Jamf and Intune. |
| Updates | Admin-pinned versions; server and clients declare compatible ranges. |
| Deploy | Docker Compose (pilot), Helm chart (Kubernetes), Terraform modules for AWS/Azure/GCP managed Postgres. |

### 6. Security and trust

1. **Prompt-injection controls.** Mark content from mail, Slack, web and MCP as untrusted in
   the prompt; after an agent reads untrusted content in a run, raise `external` actions to
   `ask` unless the person set otherwise. Test against an injection eval set.
2. **Least privilege by default.** OAuth scopes requested per connected feature, not all up
   front. Agent skills default to the narrowest set for the job.
3. **Isolation.** `change_gabe` and any code-running tool run in a sandboxed container in
   Organisation mode.
4. **Audit integrity.** Append-only table with hash chaining; export is tamper-evident.
5. **Programme.** Threat model, external pen test, SOC 2 Type I then II, DPA and subprocessor
   list, security page.

### 7. Quality and operations

- CI: unit tests (scripted provider, as today), Postgres integration tests, eval suite against
  each provider, UI tests with Playwright.
- Load test: 500 people, 5 agents each, hourly scans.
- Health checks, readiness probes, backups and restore drill, runbooks.
- Versioned public API (OpenAPI) for everything the UI does.

## Phases

### Phase 0 — Foundations (no user-visible change)

- Storage interface with SQLite and Postgres backends; importer from `data/`.
- Runs and approvals as records; no blocked threads.
- Queue, workers and scheduler as separate processes behind one entry point.
- Async agent loop.

**Done when:** the desktop app runs on SQLite with all current tests passing, and the same
code runs as API + worker + Postgres in Docker Compose, surviving a kill of any process
mid-run.

### Phase 1 — Team pilot (one company, 5–50 people)

- Organisation mode in Docker Compose; desktop app and browser as clients.
- OIDC sign-in, admin and member roles, per-user data and identity in tools and audit.
- Personal and shared agents; agent folders export/import.
- Budgets per agent and person.
- Audit to SIEM; OpenTelemetry.
- Proxy, custom CA, Bedrock and Vertex providers.
- Prompt-injection controls.

**Done when:** a pilot company runs it for four weeks with agents on schedules while laptops
are closed, and its admin set it up without code changes.

### Phase 2 — Organisation rollout (hundreds of people)

- Microsoft 365 (Graph) and Teams.
- SAML, SCIM.
- Secrets backends; Helm chart; Terraform modules.
- Notarised/signed builds, MSI, MDM profiles, pinned versions.
- Admin console, "what would happen" preview, layered settings.
- Config as code; `gabe-sdk` 1.0.
- Event triggers (push/webhook) replacing polling where available.
- Eval suite per built-in agent; local GLM cut-over path validated.

**Done when:** a company on Entra ID + M365 + Teams deploys from the Helm chart, provisions
users through SCIM and pushes the desktop app through Intune.

### Phase 3 — Ecosystem

- Gabe as an MCP server.
- Agent template library; sharing agents between organisations.
- SOC 2 Type II, external pen test.
- Decide on a hosted multi-tenant offering.

## Decided

- **Control stays personal.** The organisation can't restrict what a person's agents may do.
  Organisation and team settings are defaults; each person's policy, agents and rules are
  theirs to change. The per-agent `stricter()` ceilings stay as they are: a person limiting
  their own agents.

## Open decisions

1. **Microsoft 365 or more Google depth first.** Decides the Phase 1 pilot customer.
2. **Personal mode long-term.** Keep it as a full product, or treat it as a trial for
   Organisation mode.
3. **Default model route** for Organisation mode: company's cloud (Bedrock/Vertex/Azure),
   direct Anthropic API, or local GLM.
4. **Licence and pricing model.** Per seat, per instance, or open core.

## Not doing

- Rewriting the agent loop onto a hosted agent runtime: owning the loop is what keeps local
  models and on-prem possible.
- A separate message broker (Kafka, RabbitMQ) or workflow engine before Postgres stops being
  enough.
- Admin-only screens that hide agent controls from staff.
- Organisation rules that override a person's own policy.
