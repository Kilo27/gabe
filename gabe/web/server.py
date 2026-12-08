"""HTTP API for the Gabe web app, plus the built front end.

Run with `gabe web`. Everything is local JSON files for now; see docs/UI_PLAN.md.
"""

from __future__ import annotations

import csv
import io
import logging
import time
import threading
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from gabe import schedules, waiting
from gabe.snooze import is_snoozed, until as snooze_end
from gabe.app import team_skills
from gabe.followups import FollowUps, email_item, from_brief, write_draft
from gabe.briefing import DAYS, BriefingSettings, build_briefer, company_tz, email_briefing, next_run, run_briefing
from gabe.claude_code import find_claude, open_in_terminal
from gabe.faq.slack import BOT_NAME as FAQ_BOT, REPLY_TOOL, SlackService
from gabe.slack_approvals import SlackApprovals
from gabe.slack_chat import ChatBridge, ChatSettings, SlackChat, SlackChatService
from gabe.slack_watch import WATCHER as SLACK_WATCHER, SlackWatchService, WatchSettings as _WatchSettings
from gabe.integrations import IntegrationContext, load_integrations
from gabe.integrations._store import JsonStore
from gabe.policy import Decision, Declined, Policy, people, standing_offer
from gabe.tools.registry import Risk, Tool, ToolRegistry
from gabe.updater import CHANNELS, TOKEN_NAME, UpdateError, Updater, UpdateSettings
from gabe.web.state import WebState, check_args, friendly_error, new_id, now

STATIC = Path(__file__).parent / "static"
log = logging.getLogger(__name__)
PERSON = "You (web app)"
DECISIONS = ("allow", "ask", "deny")


def faq_provider(cfg):
    """The model the FAQ bot answers with (tests swap this out)."""
    return cfg.make_provider()


def check_anthropic_key(key: str, base_url: str | None = None) -> None:
    """Raise a 400 with plain words unless Anthropic accepts the key (listing models costs nothing)."""
    import anthropic

    try:
        anthropic.Anthropic(api_key=key, base_url=base_url or None, max_retries=0, timeout=20).models.list(limit=1)
    except anthropic.AuthenticationError:
        raise HTTPException(400, "That key didn't work. Check it was copied in full.") from None
    except anthropic.PermissionDeniedError:
        raise HTTPException(400, "That key can't use the API. Check its workspace in the Anthropic Console.") from None
    except anthropic.APIConnectionError:
        raise HTTPException(400, "Couldn't reach Anthropic. Check the internet connection, then try again.") from None
    except anthropic.APIError as e:
        raise HTTPException(400, friendly_error(e)) from None


WAITING_EVERY = 60 * 60  # seconds between looks at what other people owe the user


def create_app(config_path: str | Path, token: str | None = None, desktop: bool = False,
               resume_when: "threading.Event | None" = None, run_schedules: bool = True,
               run_slack: bool = True, run_updates: bool | None = None,
               slack_reader_factory=None, keys_loaded: "threading.Event | None" = None) -> FastAPI:
    """`token`: when set, every /api call must carry it (X-Gabe-Token). The desktop app sets a
    fresh one per launch so other programs and web pages on this computer can't use the API.

    `resume_when`: set once Gabe's model has its key; work that needs the model waits for it.
    `keys_loaded`: set once the desktop app has looked in the keychain (until then the welcome
    screen doesn't ask for a key that may just not have loaded yet)."""
    state = WebState(Path(config_path))
    app = FastAPI(title="Gabe", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.gabe = state

    def pick_up_interrupted():
        # Work a restart or crash cut off carries on. The desktop app waits until the API key
        # has loaded (`resume_when`), so the resumed runs can reach the model.
        if resume_when is not None:
            resume_when.wait()
        state.resumed = state.sessions.resume_interrupted()

    threading.Thread(target=pick_up_interrupted, daemon=True, name="resume").start()

    def recurring_jobs():
        # Recurring jobs (gabe/schedules.py) run while the app is open. Like resumed work, they
        # wait for the API key first.
        if resume_when is not None:
            resume_when.wait()
        last_waiting = time.monotonic() - WAITING_EVERY + 120  # first look two minutes after start
        while True:
            try:
                state.run_due_schedules()
            except Exception:  # keep the loop alive across a bad config or store
                log.exception("recurring jobs check failed")
            if time.monotonic() - last_waiting > WAITING_EVERY:
                last_waiting = time.monotonic()
                check_waiting()
            time.sleep(20)

    def check_waiting() -> dict[str, Any]:
        """What other people owe the user (gabe/waiting.py): replies that came in, sent emails still
        waiting on one, and a drafted chase for anything late. Quiet: a failure is only logged."""
        cfg = state.config()
        if cfg.paused:
            return state.job("waiting") or {}

        def go():
            out = waiting.check(cfg, on_usage=state.record_usage)
            out["drafts"] = draft_replies(cfg, out.pop("chases", []))
            return out
        return state.start_job("waiting", go)

    if run_schedules:
        threading.Thread(target=recurring_jobs, daemon=True, name="recurring-jobs").start()

    def faq_approver(tool, args):
        """A drafted Slack answer waits on the Approvals screen (policy "ask" for reply_on_slack)."""
        rec = state.approvals.create(
            session_id="", message_id="", session_title="Slack", agent=FAQ_BOT, tool=tool.name,
            risk=tool.risk.value, integration=tool.integration, description=tool.description,
            args=dict(args), reason=f"A customer asked this in {args.get('channel', 'Slack')}.",
        )
        decided = state.approvals.wait(rec["id"])
        if decided.get("status") == "approved":
            args.clear()
            args.update(decided["args"])
            return True
        return Declined(decided.get("note", ""))

    # Two Slack services, each with its own Slack app, connection, settings and status:
    # the FAQ bot (gabe/faq/slack.py) answers customers as itself; Gabe in Slack
    # (gabe/slack_chat.py) works for the user. Either runs with the other off.
    slack = SlackService(state.config, approver=faq_approver, on_usage=state.record_usage,
                         provider_factory=lambda cfg: faq_provider(cfg))
    app.state.slack = slack

    def run_service(service, name):
        # Each stays connected while the app is open, and follows settings changes.
        def loop():
            if resume_when is not None:
                resume_when.wait()
            while True:
                try:
                    service.sync()
                except Exception:
                    log.exception("%s check failed", name)
                time.sleep(15)

        threading.Thread(target=loop, daemon=True, name=name).start()

    if run_slack:
        run_service(slack, "slack-faq")

    # Each Slack conversation with Gabe runs as a conversation here; answers go back to Slack.
    chat_bridge = ChatBridge(state, lambda: slack_chat.web())

    def make_chat(bot):
        return SlackChat(state.config, bot, chat_bridge.start, known_thread=chat_bridge.known_thread,
                         owner=lambda: app.state.slack_watch.owner_id() if hasattr(app.state, "slack_watch") else "")

    def slack_message(event):
        # Every message event, the user's own included: the watcher reads it at once.
        if hasattr(app.state, "slack_watch"):
            app.state.slack_watch.poke(event)

    def watching(cfg) -> bool:
        s = _WatchSettings.from_config(cfg)
        return bool(s and s.user_token)

    # Approve from Slack: each waiting approval goes to the user as a DM from Gabe's app.
    slack_approvals = SlackApprovals(
        state, web=lambda: slack_chat.web(),
        owner=lambda: app.state.slack_watch.owner_id() if hasattr(app.state, "slack_watch") else "",
        enabled=lambda: ChatSettings.from_config(state.config()).approvals,
        path=lambda: state.config().data_dir / "slack" / "approvals.json")

    slack_chat = SlackChatService(state.config, chat=make_chat, on_message=slack_message, listen=watching,
                                  on_action=slack_approvals.handle)
    app.state.slack_chat = slack_chat
    if run_slack:
        run_service(slack_chat, "slack-chat")

        def approvals_to_slack():
            if resume_when is not None:
                resume_when.wait()
            while True:
                try:
                    slack_approvals.tick()
                except Exception:
                    log.exception("couldn't sync approvals with Slack")
                time.sleep(3)

        threading.Thread(target=approvals_to_slack, daemon=True, name="slack-approvals").start()

    def watch_approver(tool, args):
        """A task noted from Slack waits on the Approvals screen when the create_task rule says ask."""
        rec = state.approvals.create(
            session_id="", message_id="", session_title="Slack", agent=SLACK_WATCHER, tool=tool.name,
            risk=tool.risk.value, integration=tool.integration, description=tool.description,
            args=dict(args), reason="Noted from a Slack message.",
        )
        decided = state.approvals.wait(rec["id"])
        if decided.get("status") == "approved":
            args.clear()
            args.update(decided["args"])
            return True
        return Declined(decided.get("note", ""))

    def tasks_noted(tasks):
        titles = "; ".join(t["title"] for t in tasks[:3]) + (f" and {len(tasks) - 3} more" if len(tasks) > 3 else "")
        state.notify("done", f"{len(tasks)} {'task' if len(tasks) == 1 else 'tasks'} from Slack", titles)

    watch_kw = {"reader_factory": slack_reader_factory} if slack_reader_factory else {}
    def slack_arrived(messages):
        # Someone wrote in the user's watched Slack: jobs set to run on a Slack message run now.
        if not state.config().paused:
            state.run_on_slack_message(messages)

    slack_watch = SlackWatchService(state.config, approver=watch_approver, on_tasks=tasks_noted,
                                    on_usage=state.record_usage, provider_factory=lambda cfg: faq_provider(cfg),
                                    on_arrived=slack_arrived, **watch_kw)
    app.state.slack_watch = slack_watch

    def watch_slack():
        # Reads the user's own Slack on its timetable (gabe/slack_watch.py) while the app is open.
        if resume_when is not None:
            resume_when.wait()
        while True:
            try:
                if not state.config().paused:
                    slack_watch.tick()
            except Exception:
                log.exception("Slack watch failed")
            time.sleep(30)

    if run_slack:
        threading.Thread(target=watch_slack, daemon=True, name="slack-watch").start()

    def idle() -> bool:
        """Nothing would be cut off by Gabe closing for an update."""
        with state.live_lock:
            working = any(a.get("working") for a in state.live.values())
        jobs = any(j.get("status") == "running" for j in state.jobs.values())
        return not (working or jobs or state.sessions.busy())

    # Gabe keeps itself up to date from GitHub (gabe/updater.py). The desktop app checks in the
    # background; `quit_app` is set once its window exists, so an installer can replace it.
    updater = Updater(state.config().data_dir / "updates",
                      settings=lambda: UpdateSettings.from_raw(state.raw_config()),
                      notify=lambda kind, title, body: state.notify(kind, title, body))
    app.state.updater = updater
    if desktop if run_updates is None else run_updates:
        threading.Thread(target=updater.run_forever, args=(idle,), daemon=True, name="updates").start()

    if token:
        import hmac

        from fastapi.responses import JSONResponse

        @app.middleware("http")
        async def require_token(request, call_next):
            if request.url.path.startswith("/api") and not hmac.compare_digest(
                request.headers.get("x-gabe-token", ""), token
            ):
                return JSONResponse({"detail": "Not allowed."}, status_code=403)
            return await call_next(request)

    def bad(msg: str, code: int = 400):
        raise HTTPException(code, msg)

    # A second copy of the desktop app asks this one to come forward, then quits. It has its own
    # secret (data/instance.json), which allows nothing else: the API token never leaves memory.
    app.state.focus = None
    app.state.focus_token = None

    @app.post("/focus", include_in_schema=False)
    def focus(request: Request):
        import hmac

        want = app.state.focus_token
        if not want or not hmac.compare_digest(request.headers.get("x-gabe-focus", ""), want):
            raise HTTPException(403, "Not allowed.")
        if app.state.focus:
            app.state.focus()
        return {"ok": True}

    # -- helpers ---------------------------------------------------------------

    def tasks_store() -> JsonStore:
        return JsonStore(state.config().data_dir / "tasks" / "tasks.json", {"tasks": []})

    def notes_store() -> JsonStore:
        return JsonStore(state.config().data_dir / "memory" / "notes.json", {"notes": []})

    def today_str() -> str:
        return datetime.now(company_tz(state.config())).strftime("%Y-%m-%d")

    def registry() -> ToolRegistry:
        cfg = state.config()
        reg = ToolRegistry()
        load_integrations(cfg, reg)
        return reg

    def find_tool(name: str):
        """A tool by name, including Gabe's own (delegate, add_team_member), to check edited input."""
        cfg = state.config()
        if name == REPLY_TOOL.name:
            return REPLY_TOOL
        if name in ("delegate", "add_team_member", "schedule_job", "update_schedule", "cancel_schedule"):
            from gabe.app import build_gabe
            from gabe.policy import deny_all

            return build_gabe(cfg, approver=deny_all, provider=_NoProvider(), team=cfg.team(),
                              scheduling=True).registry.get(name)
        return registry().get(name)

    def brief_dir() -> Path:
        return BriefingSettings.from_config(state.config()).output_dir

    def brief_title(text: str) -> str:
        for line in text.splitlines():
            if line.startswith("#"):
                return line.lstrip("#").strip()
        return ""

    def email_spec():
        return next((i for i in state.config().integrations if i.name == "email"), None)

    def email_ctx():
        cfg = state.config()
        spec = email_spec()
        return IntegrationContext("email", spec.settings if spec else {}, cfg.data_dir, cfg)

    def mailboxes() -> list[dict[str, Any]]:
        """Each mailbox: its address (if known) and whether it has a sign-in token."""
        from gabe.integrations.email import gmail_accounts, gmail_token_path

        ctx = email_ctx()
        accounts = gmail_accounts(ctx.settings)
        if not accounts:
            token = gmail_token_path(ctx)
            return [{"address": _gmail_address.get("value", ""), "connected": True}] if token.exists() else []
        return [{"address": a, "connected": gmail_token_path(ctx, a).exists()} for a in accounts]

    def gmail_status() -> dict[str, Any]:
        spec = email_spec()
        if not spec:
            return {"state": "off", "message": "Email is off.", "mailboxes": []}
        backend = spec.settings.get("backend", "outbox")
        if backend != "gmail":
            return {"state": "practice", "backend": backend, "message": "Outgoing email is saved, not sent.", "mailboxes": []}
        from gabe.integrations.email import gmail_paths

        creds, _ = gmail_paths(email_ctx())
        boxes = mailboxes()
        if not creds.exists():
            return {"state": "missing_file", "backend": "gmail", "mailboxes": boxes,
                    "message": "Google sign-in isn't set up in this copy of Gabe."}
        if not any(m["connected"] for m in boxes):
            return {"state": "disconnected", "backend": "gmail", "message": "Sign in with Google to connect Gmail.", "mailboxes": boxes}
        return {"state": "connected", "backend": "gmail", "mailboxes": boxes,
                "address": ", ".join(m["address"] for m in boxes if m["address"]), "message": "Connected."}

    _gmail_address: dict[str, str] = {}

    def gmail_client(account: str | None = None):
        from gabe.integrations.email import gmail_client_from_config

        return gmail_client_from_config(state.config(), account or None)

    _calendar_address: dict[str, str] = {}

    def calendar_status() -> dict[str, Any]:
        from gabe.integrations.calendar import calendar_ctx, calendar_paths, calendar_spec

        cfg = state.config()
        spec = calendar_spec(cfg)
        if not spec:
            return {"state": "off", "message": "The calendar is off."}
        backend = spec.settings.get("backend", "google")
        if backend == "local":
            return {"state": "practice", "backend": backend, "message": "Practice calendar: nobody is invited."}
        creds, token = calendar_paths(calendar_ctx(cfg))
        if not creds.exists():
            return {"state": "missing_file", "backend": "google", "message": "Google sign-in isn't set up in this copy of Gabe."}
        if not token.exists():
            return {"state": "disconnected", "backend": "google", "message": "Sign in with Google to connect the calendar."}
        return {"state": "connected", "backend": "google", "address": _calendar_address.get("value", ""), "message": "Connected."}

    def person_audit(tool: str, input: dict[str, Any], outcome: str = "ok") -> None:
        state.audit().record(agent=PERSON, tool=tool, input=input, outcome=outcome, error=False)

    # -- overview --------------------------------------------------------------

    @app.get("/api/overview")
    def overview():
        cfg = state.config()
        tasks = tasks_store().load()["tasks"]
        today = today_str()
        moment = datetime.now(company_tz(cfg))
        active = [t for t in tasks if t["status"] in ("open", "in_progress", "blocked") and not is_snoozed(t, moment)]
        week_end = (datetime.fromisoformat(today) + timedelta(days=7)).strftime("%Y-%m-%d")
        latest = None
        d = brief_dir()
        if d.is_dir():
            files = sorted(d.glob("*.md"), reverse=True)
            if files:
                text = files[0].read_text()
                latest = {"date": files[0].stem, "title": brief_title(text), "text": text}
        s = BriefingSettings.from_config(cfg)
        try:
            nxt = next_run(datetime.now(company_tz(cfg)), s.time, s.days).isoformat()
        except ValueError:
            nxt = None
        return {
            "assistant": cfg.assistant_name,
            "company": cfg.company.get("name", ""),
            "timezone": cfg.company.get("timezone", "UTC"),
            "today": today,
            "approvals_pending": state.approvals.pending_count(),
            "tasks": {
                "active": len(active),
                "overdue": len([t for t in active if t.get("due") and t["due"] < today]),
                "due_today": len([t for t in active if t.get("due") == today]),
                "due_week": len([t for t in active if t.get("due") and today < t["due"] <= week_end]),
                "blocked": len([t for t in active if t["status"] == "blocked"]),
            },
            "notes": len(notes_store().load()["notes"]),
            "latest_brief": latest,
            "next_brief": nxt,
            "brief_job": state.job("brief"),
            "email": gmail_status(),
            "calendar": calendar_status(),
        }

    # -- briefs ----------------------------------------------------------------

    @app.get("/api/briefs")
    def briefs():
        d = brief_dir()
        if not d.is_dir():
            return []
        return [{"date": p.stem, "title": brief_title(p.read_text())} for p in sorted(d.glob("*.md"), reverse=True)]

    @app.get("/api/briefs/{date}")
    def brief(date: str):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            bad("That isn't a date.")
        p = brief_dir() / f"{date}.md"
        if not p.exists():
            bad("There's no brief for that day.", 404)
        return {"date": date, "text": p.read_text()}

    followups = FollowUps(state.web_dir / "followups.json")

    def draft_replies(cfg, items: list[dict[str, Any]], on_event=None) -> int:
        """Write a reply draft for each new reply follow-up (at most 5 per run)."""
        n = 0
        for it in [i for i in items if i["kind"] in ("reply", "chase") and i.get("email")][:5]:
            try:
                d = write_draft(it, build_briefer(cfg, on_event=on_event or (lambda k, x: None)).send)
            except Exception:
                log.exception("couldn't draft a reply for %s", it["id"])
                continue
            if d:
                followups.update(it["id"], draft=d)
                n += 1
        return n

    @app.post("/api/briefs/run")
    def run_brief():
        cfg = state.config()

        if BriefingSettings.from_config(cfg).paused:
            bad("The briefing writer is paused. Resume it on the Agents page first.", 409)
        name = f"{cfg.assistant_name} (briefing)"

        def on_event(k, d):
            if k == "step":
                state.record_usage(d.get("usage") or {})
            state.track(k, d)

        def go():
            state.track("start", {"agent": name})
            try:
                text, path = run_briefing(cfg, on_event=on_event)
                try:  # the brief's follow-ups land in Needs you; a failure here never loses the brief
                    added = followups.add(from_brief(text, build_briefer(cfg, on_event=on_event).send))
                    draft_replies(cfg, added, on_event)
                except Exception:
                    log.exception("couldn't read follow-ups from the brief")
            finally:
                state.track("end", {"agent": name})
            return {"date": path.stem}

        return state.start_job("brief", go, label="Daily brief", request="Write today's daily brief.", fixable=True)

    @app.get("/api/jobs/{name}")
    def job(name: str):
        return state.job(name) or {"name": name, "status": "idle"}

    @app.get("/api/notices")
    def notices():
        """Jobs that finished or failed, newest first."""
        return list(reversed(state.notices.load().get("notices", [])))[:50]

    @app.post("/api/briefs/{date}/email")
    def email_brief(date: str):
        p = brief_dir() / f"{date}.md"
        if not p.exists():
            bad("There's no brief for that day.", 404)
        try:
            sent = email_briefing(state.config(), p.read_text())
        except Exception as e:
            bad(friendly_error(e))
        if not sent:
            bad("No recipients are set. Add them in Settings → Daily brief.")
        return {"sent_to": sent}

    # -- chat ------------------------------------------------------------------

    @app.get("/api/sessions")
    def sessions():
        return state.sessions.list()

    @app.post("/api/sessions")
    def new_session(payload: dict = Body(default={})):
        agent = payload.get("agent") or None
        try:
            state.check_not_paused(agent)
        except RuntimeError as e:
            bad(str(e), 409)
        require_task(payload.get("task_id"))
        s = state.sessions.create(agent=agent)
        task = attach_task(payload.get("task_id"), agent, s["id"])
        if payload.get("text") or task:
            try:
                state.sessions.send(s["id"], str(payload.get("text") or ""), task)
            except (ValueError, RuntimeError) as e:
                bad(str(e), 409)
            except Exception as e:
                bad(friendly_error(e))
        return state.sessions.get(s["id"])

    @app.get("/api/sessions/{sid}")
    def session(sid: str):
        s = state.sessions.get(sid)
        if not s:
            bad("That conversation doesn't exist any more.", 404)
        return s

    @app.post("/api/sessions/{sid}/messages")
    def send(sid: str, payload: dict = Body(...)):
        if not state.sessions.get(sid):
            bad("That conversation doesn't exist any more.", 404)
        try:
            sess = state.sessions.get(sid) or {}
            task = attach_task(payload.get("task_id"), sess.get("agent"), sid)
            state.sessions.send(sid, str(payload.get("text", "")), task)
        except (ValueError, RuntimeError) as e:
            bad(str(e), 409)
        return state.sessions.get(sid)

    @app.patch("/api/sessions/{sid}")
    def rename(sid: str, payload: dict = Body(...)):
        state.sessions.rename(sid, str(payload.get("title", "")))
        return state.sessions.get(sid)

    @app.post("/api/sessions/{sid}/forget")
    def forget(sid: str):
        try:
            state.sessions.forget(sid)
        except RuntimeError as e:
            bad(str(e), 409)
        return {"ok": True}

    @app.delete("/api/sessions/{sid}")
    def delete_session(sid: str):
        try:
            state.sessions.delete(sid)
        except RuntimeError as e:
            bad(str(e), 409)
        return {"ok": True}

    # -- approvals -------------------------------------------------------------

    @app.get("/api/approvals")
    def approvals():
        out = state.approvals.all()
        for a in out:
            a["live"] = a["status"] == "pending" and state.approvals.is_live(a["id"])
        return out

    @app.post("/api/approvals/{aid}")
    def decide(aid: str, payload: dict = Body(...)):
        rec = state.approvals.get(aid)
        if not rec:
            bad("That request doesn't exist.", 404)
        if rec.get("kind") == "question":
            text = str(payload.get("answer", "")).strip()
            if not text:
                bad("Type an answer first.")
            try:
                return state.approvals.answer(aid, text, PERSON)
            except ValueError as e:
                bad(str(e), 409)
        approve = payload.get("decision") == "approve"
        args = payload.get("args")
        if approve and args is not None:
            tool = find_tool(rec["tool"])
            err = tool and check_args(tool, args)
            if err:
                bad(f"That edit isn't valid: {err}.")
        try:
            rec = state.approvals.decide(aid, approve, args, str(payload.get("note", "")).strip(), PERSON)
        except ValueError as e:
            bad(str(e), 409)
        exceptions = (state.config().policy or {}).get("exceptions") or []
        return {**rec, "offer": standing_offer(state.approvals.all(), exceptions, rec)}

    # -- tasks attached to a request ------------------------------------------------

    def require_task(task_id) -> None:
        if task_id and not any(t["id"] == task_id for t in tasks_store().load()["tasks"]):
            bad("That task doesn't exist any more.", 404)

    def attach_task(task_id, member: str | None, sid: str) -> dict[str, Any] | None:
        """Look up a task being attached to a request and note on it which agent is working on it."""
        if not task_id:
            return None
        cfg = state.config()
        if member:
            m = cfg.team().get(member)
            who = m.name if m else member
        else:
            who = cfg.assistant_name

        def mark(d):
            for t in d["tasks"]:
                if t["id"] == task_id:
                    t["handled_by"] = {"agent": who, "agent_id": member or "chief", "session_id": sid, "at": now()}
                    return dict(t)
            return None

        task = tasks_store().update(mark)
        if task is None:
            bad("That task doesn't exist any more.", 404)
        return task

    # -- recurring jobs ----------------------------------------------------------

    @app.get("/api/schedules")
    def list_schedules():
        cfg = state.config()
        team = cfg.team()
        return [{**x, "member_name": (team.get(x["member"]).name if team.get(x["member"]) else x["member"])
                 if x.get("member") else None} for x in schedules.list_all(cfg)]

    @app.patch("/api/schedules/{sched_id}")
    def edit_schedule(sched_id: str, payload: dict = Body(...)):
        allowed = {k: payload[k] for k in ("paused", "name", "instruction", "every_minutes", "at", "days", "between", "member",
                                                 "on_slack_message")
                   if k in payload}
        try:
            s = schedules.update(state.config(), sched_id, **allowed)
        except KeyError:
            bad("That recurring job doesn't exist any more.", 404)
        except ValueError as e:
            bad(str(e))
        person_audit("update_schedule", {"id": sched_id, **allowed})
        return s

    @app.delete("/api/schedules/{sched_id}")
    def delete_schedule(sched_id: str):
        try:
            s = schedules.remove(state.config(), sched_id)
        except KeyError:
            bad("That recurring job doesn't exist any more.", 404)
        person_audit("cancel_schedule", {"id": sched_id, "name": s["name"]})
        return {"ok": True}

    @app.post("/api/schedules/{sched_id}/run")
    def run_schedule_now(sched_id: str):
        s = next((x for x in schedules.list_all(state.config()) if x["id"] == sched_id), None)
        if s is None:
            bad("That recurring job doesn't exist any more.", 404)
        try:
            state.check_not_paused(None)
            if state.run_schedule(s) is None:
                bad("It's still busy with its last run.", 409)
        except RuntimeError as e:
            bad(str(e), 409)
        person_audit("run_schedule", {"id": sched_id, "name": s["name"]})
        return next(x for x in schedules.list_all(state.config()) if x["id"] == sched_id)

    # -- tasks -----------------------------------------------------------------

    @app.get("/api/tasks")
    def tasks():
        moment = datetime.now(company_tz(state.config()))
        return {"today": today_str(),
                "tasks": [{**t, "snoozed": is_snoozed(t, moment)} for t in tasks_store().load()["tasks"]]}

    TASK_FIELDS = ("title", "owner", "due", "notes", "project", "status", "snoozed_until")

    def clean_task(payload: dict) -> dict:
        out = {k: payload[k] for k in TASK_FIELDS if k in payload}
        for k in ("title", "owner", "notes", "project"):
            if k in out:
                out[k] = str(out[k] or "").strip()
        if "due" in out:
            out["due"] = out["due"] or None
            if out["due"] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", out["due"]):
                bad("Due date must be a date.")
        if out.get("status") and out["status"] not in ("open", "in_progress", "blocked", "done", "cancelled"):
            bad("Unknown status.")
        if "snoozed_until" in out:
            out["snoozed_until"] = snooze_or_400(out["snoozed_until"])
        return out

    def snooze_or_400(value: Any) -> str | None:
        try:
            return snooze_end(str(value or ""), company_tz(state.config()))
        except ValueError as e:
            bad(str(e))

    @app.post("/api/tasks")
    def create_task(payload: dict = Body(...)):
        fields = clean_task(payload)
        if not fields.get("title"):
            bad("Give the task a name.")
        if not fields.get("owner"):
            bad("Say who owns the task.")
        task = {"id": new_id()[:8], "title": "", "owner": "", "due": None, "notes": "", "project": "",
                "status": "open", "created": now(), "source": "Added in the web app", **fields}
        tasks_store().update(lambda d: d["tasks"].append(task))
        person_audit("create_task", fields)
        return task

    @app.patch("/api/tasks/{tid}")
    def update_task(tid: str, payload: dict = Body(...)):
        fields = clean_task(payload)
        if "title" in fields and not fields["title"]:
            bad("A task needs a name.")

        def upd(d):
            for t in d["tasks"]:
                if t["id"] == tid:
                    t.update(fields)
                    return t
            return None

        t = tasks_store().update(upd)
        if not t:
            bad("That task doesn't exist any more.", 404)
        person_audit("update_task", {"id": tid, **fields})
        return t

    # -- notes (memory) --------------------------------------------------------

    @app.get("/api/notes")
    def notes(q: str = ""):
        words = q.lower().split()
        ns = notes_store().load()["notes"]
        ns = [n for n in ns if all(w in f"{n['topic']} {n['note']} {' '.join(n.get('tags', []))}".lower() for w in words)]
        return sorted(ns, key=lambda n: n.get("created", ""), reverse=True)

    def clean_note(payload: dict) -> dict:
        out = {}
        for k in ("topic", "note"):
            if k in payload:
                out[k] = str(payload[k] or "").strip()
        if "tags" in payload:
            tags = payload["tags"]
            if isinstance(tags, str):
                tags = tags.split(",")
            out["tags"] = [str(t).strip() for t in tags if str(t).strip()]
        return out

    @app.post("/api/notes")
    def add_note(payload: dict = Body(...)):
        f = clean_note(payload)
        if not f.get("topic") or not f.get("note"):
            bad("A note needs a topic and some text.")
        n = {"id": new_id()[:8], "topic": f["topic"], "note": f["note"], "tags": f.get("tags", []), "created": now()}
        notes_store().update(lambda d: d["notes"].append(n))
        person_audit("remember", {"topic": n["topic"], "note": n["note"]})
        return n

    @app.patch("/api/notes/{nid}")
    def edit_note(nid: str, payload: dict = Body(...)):
        f = clean_note(payload)

        def upd(d):
            for n in d["notes"]:
                if n["id"] == nid:
                    n.update(f)
                    n["edited"] = now()
                    return n
            return None

        n = notes_store().update(upd)
        if not n:
            bad("That note doesn't exist any more.", 404)
        person_audit("edit_note", {"id": nid, **f})
        return n

    @app.delete("/api/notes/{nid}")
    def delete_note(nid: str):
        def rm(d):
            before = len(d["notes"])
            d["notes"] = [n for n in d["notes"] if n["id"] != nid]
            return before != len(d["notes"])

        if not notes_store().update(rm):
            bad("That note doesn't exist any more.", 404)
        person_audit("forget", {"id": nid})
        return {"ok": True}

    # -- activity --------------------------------------------------------------

    def read_audit() -> list[dict[str, Any]]:
        p = state.config().data_dir / "audit.jsonl"
        if not p.exists():
            return []
        out = []
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        out.reverse()
        return out

    @app.get("/api/activity")
    def activity(limit: int = 200, offset: int = 0, who: str = "", outcome: str = "", tool: str = ""):
        rows = read_audit()
        if who:
            rows = [r for r in rows if r.get("agent") == who]
        if outcome == "problem":
            rows = [r for r in rows if r.get("outcome") != "ok"]
        elif outcome:
            rows = [r for r in rows if r.get("outcome") == outcome]
        if tool:
            rows = [r for r in rows if r.get("tool") == tool]
        all_rows = read_audit()
        return {
            "total": len(rows),
            "rows": rows[offset: offset + limit],
            "agents": sorted({r.get("agent", "") for r in all_rows}),
            "tools": sorted({r.get("tool", "") for r in all_rows}),
        }

    @app.get("/api/activity.csv")
    def activity_csv():
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["time", "who", "action", "outcome", "details"])
        for r in read_audit():
            w.writerow([r.get("ts"), r.get("agent"), r.get("tool"), r.get("outcome"), json.dumps(r.get("input"))])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="gabe-activity.csv"'})

    # -- inbox -----------------------------------------------------------------

    triage_store = JsonStore(state.web_dir / "triage.json", {"items": {}})

    @app.get("/api/inbox")
    def inbox(q: str = "in:inbox newer_than:7d -category:promotions -category:social"):
        st = gmail_status()
        if st["state"] != "connected":
            return {"status": st, "messages": [], "triage": {}}
        try:
            boxes = [m for m in st["mailboxes"] if m["connected"]]
            msgs = []
            for box in boxes:
                client = gmail_client(box["address"])
                for m in client.search(q, 30):
                    msgs.append({**m, "account": box["address"]})
                if not box["address"] and "value" not in _gmail_address:
                    _gmail_address["value"] = client.address()
            if len(boxes) > 1:
                from email.utils import parsedate_to_datetime

                def when(m):
                    try:
                        return parsedate_to_datetime(m.get("date") or "").timestamp()
                    except Exception:
                        return 0
                msgs.sort(key=when, reverse=True)
        except Exception as e:
            return {"status": {**st, "state": "error", "message": friendly_error(e)}, "messages": [], "triage": {}}
        return {"status": st, "messages": msgs, "triage": triage_store.load()["items"], "job": state.job("triage")}

    @app.get("/api/inbox/{mid}")
    def read_mail(mid: str, account: str = ""):
        try:
            return gmail_client(account).read(mid)
        except Exception as e:
            bad(friendly_error(e))

    @app.post("/api/inbox/{mid}/read")
    def mark_read(mid: str, account: str = ""):
        try:
            gmail_client(account).mark_read(mid)
        except Exception as e:
            bad(friendly_error(e))
        person_audit("mark_email_read", {"id": mid})
        return {"ok": True}

    @app.post("/api/inbox/{mid}/draft")
    def draft_reply(mid: str, payload: dict = Body(default={})):
        hint = str(payload.get("hint", "")).strip()
        subject = payload.get("subject") or "this email"
        sender = payload.get("from") or "the sender"
        text = (
            f"Please draft a reply to the email from {sender} about \"{subject}\" (message id {mid}"
            + (f", in the {payload['account']} mailbox" if payload.get("account") else "") + "). "
            "Read it first, check notes for context, then save the reply as a Gmail draft. Don't send it."
        )
        if hint:
            text += f" What I want to say: {hint}"
        s = state.sessions.create(title=f"Reply: {subject}"[:60])
        state.sessions.send(s["id"], text)
        return {"session_id": s["id"]}

    @app.post("/api/inbox/triage")
    def triage(payload: dict = Body(default={})):
        msgs = payload.get("messages") or []
        if not msgs:
            bad("There are no emails to sort.")
        cfg = state.config()
        listing = json.dumps([{k: m.get(k) for k in ("id", "from", "subject", "date", "snippet")} for m in msgs][:30])

        def go():
            prompt = (
                "Sort these recent emails for the team. For each one decide: 'reply' (someone needs "
                "to answer or decide), 'fyi' (worth knowing, no action) or 'ignore' (notifications, "
                "newsletters, noise). Suggest an owner from the company profile when it's clear, and "
                "give a reason of at most 12 words. Use notes and tasks for context if useful. "
                "Reply with ONLY a JSON array of objects with keys id, category, owner, reason.\n\n"
                f"Emails:\n{listing}"
            )
            text = build_briefer(cfg).send(prompt)
            m = re.search(r"\[.*\]", text, re.S)
            items = json.loads(m.group(0)) if m else []
            found = {}
            for it in items:
                if isinstance(it, dict) and it.get("id") and it.get("category") in ("reply", "fyi", "ignore"):
                    found[it["id"]] = {"category": it["category"], "owner": it.get("owner") or "",
                                       "reason": it.get("reason") or "", "sorted": now()}
            triage_store.update(lambda d: d["items"].update(found))
            by_id = {m.get("id"): m for m in msgs}
            added = followups.add([email_item(by_id[i], f["reason"]) for i, f in found.items()
                                   if f["category"] == "reply" and i in by_id])
            return {"sorted": len(found), "drafts": draft_replies(cfg, added)}

        return state.start_job("triage", go, label="Inbox sorting", fixable=True,
                               request="Sort the unread emails into needs a reply, FYI, or ignore.")

    # -- follow-ups (Needs you) ------------------------------------------------

    def followup_or_404(fid: str) -> dict[str, Any]:
        it = followups.get(fid)
        if not it or it["status"] != "open":
            bad("That follow-up has already been dealt with.", 404)
        return it

    def reply_fields(payload: dict) -> tuple[list[str], str, str]:
        to = [str(x).strip() for x in (payload.get("to") or []) if str(x).strip()]
        subject, body = str(payload.get("subject") or "").strip(), str(payload.get("body") or "").strip()
        if not to or not body:
            bad("A reply needs someone to send it to and some text.")
        return to, subject, body

    @app.get("/api/followups")
    def list_followups():
        return list(reversed(followups.open()))

    @app.post("/api/followups/{fid}")
    def close_followup(fid: str, payload: dict = Body(default={})):
        followup_or_404(fid)
        if payload.get("action") == "snooze":
            return followups.update(fid, snoozed_until=snooze_or_400(payload.get("until")))
        status = "dismissed" if payload.get("action") == "dismiss" else "done"
        return followups.close(fid, status)

    @app.put("/api/followups/{fid}/draft")
    def save_followup_draft(fid: str, payload: dict = Body(...)):
        followup_or_404(fid)
        to, subject, body = reply_fields(payload)
        return followups.update(fid, draft={"to": to, "subject": subject, "body": body})

    def mail_action(tool_name: str, it: dict[str, Any], payload: dict) -> dict[str, Any]:
        """Send or save the reply as a person would, through the email connection's own action."""
        to, subject, body = reply_fields(payload)
        t = registry().get(tool_name)
        if not t:
            bad("Email isn't connected. Connect it in Settings → Connections.")
        mail = it.get("email") or {}
        args: dict[str, Any] = {"to": to, "subject": subject, "body": body}
        props = (t.input_schema or {}).get("properties", {})
        if mail.get("id") and "reply_to_id" in props:
            args["reply_to_id"] = mail["id"]
        if mail.get("account") and "account" in props:
            args["account"] = mail["account"]
        try:
            t.run(args)
        except Exception as e:
            bad(friendly_error(e))
        person_audit(tool_name, {"to": to, "subject": subject})
        return followups.close(it["id"])

    @app.post("/api/followups/{fid}/send")
    def send_followup(fid: str, payload: dict = Body(...)):
        return mail_action("send_email", followup_or_404(fid), payload)

    @app.post("/api/followups/{fid}/gmail-draft")
    def gmail_draft_followup(fid: str, payload: dict = Body(...)):
        return mail_action("draft_email", followup_or_404(fid), payload)

    @app.post("/api/followups/{fid}/redraft")
    def redraft_followup(fid: str):
        it = followup_or_404(fid)
        if not it.get("email"):
            bad("Only an email follow-up has an email to draft.")
        cfg = state.config()
        return state.start_job("followup-draft", lambda: {"drafted": draft_replies(cfg, [it])})

    # -- waiting on ------------------------------------------------------------

    def waiting_or_404(wid: str) -> dict[str, Any]:
        item = waiting.get(state.config(), wid)
        if not item or item["status"] != "open":
            bad("That's already been dealt with.", 404)
        return item

    @app.get("/api/waiting")
    def list_waiting():
        cfg = state.config()
        moment = datetime.now(company_tz(cfg))
        items = waiting.open_items(cfg, include_snoozed=True)
        out = [{**i, "snoozed": is_snoozed(i, moment), "age": waiting.age(i.get("since"), moment)} for i in items]
        return sorted(out, key=lambda i: (i["snoozed"], i.get("since") or ""))

    @app.post("/api/waiting")
    def add_waiting(payload: dict = Body(...)):
        try:
            item = waiting.add(state.config(), "manual", str(payload.get("who") or ""), str(payload.get("what") or ""),
                               due=str(payload.get("due") or "") or None)
        except ValueError as e:
            bad(str(e))
        person_audit("track_waiting", {"who": item["who"], "what": item["what"]})
        return item

    @app.post("/api/waiting/check")
    def run_waiting_check():
        return check_waiting()

    @app.post("/api/waiting/{wid}")
    def act_on_waiting(wid: str, payload: dict = Body(...)):
        cfg = state.config()
        item = waiting_or_404(wid)
        action = payload.get("action")
        if action == "snooze":
            return waiting.update(cfg, wid, snoozed_until=snooze_or_400(payload.get("until")))
        if action in ("resolve", "dismiss"):
            person_audit("resolve_waiting", {"id": wid, "outcome": action})
            return waiting.close(cfg, wid, "resolved" if action == "resolve" else "dismissed", "Closed by a person.")
        if action == "chase":
            f = waiting.add_chase(cfg, item) or next(
                (x for x in followups.open(include_snoozed=True) if x.get("waiting_id") == wid), None)
            if f and f.get("snoozed_until"):
                f = followups.update(f["id"], snoozed_until=None)
            if f and f.get("email") and not f.get("draft"):
                state.start_job("followup-draft", lambda: {"drafted": draft_replies(cfg, [f])})
            return f or {}
        bad("Unknown action.")

    # -- settings --------------------------------------------------------------

    def policy_rows(cfg) -> list[dict[str, Any]]:
        pol = Policy.from_config(cfg.policy)
        tools_cfg = (cfg.policy or {}).get("tools") or {}
        integ_cfg = (cfg.policy or {}).get("integrations") or {}
        reg = registry()
        rows = []
        tools = reg.tools()
        if cfg.team().members:
            t = find_tool("delegate")
            if t:
                tools.append(t)
        if any(i.name == "faq" for i in cfg.integrations):
            tools.append(REPLY_TOOL)
        from gabe.app import HIRE
        from gabe.schedules import schedule_tools
        have = {t.name for t in tools}
        if HIRE not in have:  # so "Adds a new agent" has a rule to set
            tools.append(Tool(HIRE, "", {}, lambda **k: None, Risk.WRITE, "team", ask_first=True))
        tools += [t for t in schedule_tools(cfg, created_by=cfg.assistant_name) if t.name not in have]
        for t in tools:
            source = "tool" if t.name in tools_cfg else "integration" if t.integration in integ_cfg else "default"
            rows.append({"name": t.name, "risk": t.risk.value, "integration": t.integration,
                         "description": t.description, "decision": pol.decide(t).value, "source": source})
        return rows

    @app.get("/api/settings")
    def settings():
        cfg = state.config()
        raw = state.raw_config()
        company = dict(cfg.company)
        b = BriefingSettings.from_config(cfg)
        playbooks = [{"name": n, "text": t} for n, t in cfg.playbooks()]
        rules = policy_rows(cfg)  # builds the registry first, so MCP server status is current
        integrations = []
        for spec in cfg.integrations:
            entry = {"name": spec.name, "settings": {k: v for k, v in spec.settings.items() if "key" not in k.lower()}}
            if spec.name == "email":
                entry["status"] = gmail_status()
            if spec.name == "calendar":
                entry["status"] = calendar_status()
            if spec.name == "faq":
                entry["settings"] = {}  # see /api/faq
            if spec.name == "mcp":
                # Server configs carry tokens (env, headers, args): only names and state go out.
                from gabe.integrations import mcp as mcp_integration

                live = mcp_integration.status()
                entry["settings"] = {}
                entry["servers"] = [
                    {"name": name, **live.get(name, {"state": "error", "error": "not connected", "tools": 0,
                                                     "transport": "http" if (s or {}).get("url") else "stdio"}),
                     "oauth": (s or {}).get("auth") == "oauth"}
                    for name, s in sorted((spec.settings.get("servers") or {}).items())
                ]
            integrations.append(entry)
        provider = {k: v for k, v in (cfg.provider or {}).items() if "key" not in k.lower()}
        provider["key_set"] = bool(os.environ.get("ANTHROPIC_API_KEY"))
        try:
            models = models_settings(cfg)
        except ValueError as e:  # e.g. two providers with one name: show it, don't break Settings
            models = {"providers": [], "gabe": "", "tiers": {}, "pricing": {}, "error": str(e)}
        usage_days = state.usage.load()["days"]
        return {
            "assistant_name": cfg.assistant_name,
            "company": {
                "name": company.pop("name", ""), "timezone": company.pop("timezone", "UTC"),
                "profile": str(company.pop("profile", "") or "").strip(),
                "facts": {k: str(v) for k, v in company.items()},
            },
            "briefing": {"time": b.time, "days": b.days, "email_to": b.email_to},
            "policy": {
                "defaults": {r.value: d.value for r, d in Policy.from_config(cfg.policy).defaults.items()},
                "tools": rules,
                "integrations": (raw.get("policy") or {}).get("integrations") or {},
                "exceptions": (raw.get("policy") or {}).get("exceptions") or [],
            },
            "all_tools": team_skills(cfg),
            "provider": provider,
            "models": models,
            "integrations": integrations,
            "playbooks": playbooks,
            "usage": [{"date": k, **v} for k, v in sorted(usage_days.items(), reverse=True)[:30]],
            "config_path": str(state.config_path),
            "desktop": desktop,
            "claude_code": {"installed": find_claude() is not None,
                            "folder": str(cfg.root).replace(str(Path.home()), "~", 1)},
        }

    @app.put("/api/settings/company")
    def save_company(payload: dict = Body(...)):
        name = str(payload.get("name", "")).strip()
        tz = str(payload.get("timezone", "")).strip() or "UTC"
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(tz)
        except Exception:
            bad(f"'{tz}' isn't a time zone I know. Try something like Europe/Dublin.")
        facts = {str(k).strip(): str(v).strip() for k, v in (payload.get("facts") or {}).items() if str(k).strip()}
        assistant = str(payload.get("assistant_name", "")).strip()

        def fn(raw):
            raw["company"] = {"name": name, "timezone": tz, "profile": str(payload.get("profile", "")).strip() + "\n", **facts}
            if assistant:
                raw.setdefault("assistant", {})["name"] = assistant

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "company"})
        return settings()

    @app.put("/api/settings/briefing")
    def save_briefing(payload: dict = Body(...)):
        t = str(payload.get("time", "08:00"))
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
            bad("Time must look like 08:00.")
        days = [d for d in payload.get("days", []) if d in DAYS]
        if not days:
            bad("Pick at least one day.")
        to = [str(a).strip() for a in payload.get("email_to", []) if str(a).strip()]
        for a in to:
            if a.lower() != "me" and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", a):
                bad(f"'{a}' doesn't look like an email address.")

        def fn(raw):
            b = raw.setdefault("briefing", {}) or {}
            b.update(time=t, days=days, email_to=to)
            raw["briefing"] = b

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "briefing"})
        return settings()

    @app.put("/api/settings/policy")
    def save_policy(payload: dict = Body(...)):
        defaults = payload.get("defaults") or {}
        tools = payload.get("tools") or {}
        for v in list(defaults.values()) + list(tools.values()):
            if v not in DECISIONS:
                bad("Each rule must be allow, ask or deny.")

        def fn(raw):
            p = raw.setdefault("policy", {}) or {}
            p["defaults"] = {r.value: defaults.get(r.value, "ask") for r in Risk}
            p["tools"] = tools
            p.setdefault("integrations", {})
            raw["policy"] = p

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "policy"})
        return settings()

    @app.post("/api/settings/exceptions")
    def add_exception(payload: dict = Body(...)):
        agent, tool_name = str(payload.get("agent") or ""), str(payload.get("tool") or "")
        who = people({"to": payload.get("people") or []})
        if not agent or not tool_name or not who:
            bad("Say which agent, action and people this is for.")

        def fn(raw):
            p = raw.setdefault("policy", {}) or {}
            ex = [e for e in p.get("exceptions") or []
                  if not (e.get("agent") == agent and e.get("tool") == tool_name and set(e.get("people") or []) <= set(who))]
            ex.append({"id": new_id(), "agent": agent, "tool": tool_name, "people": who})
            p["exceptions"] = ex
            raw["policy"] = p

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "stop asking", "agent": agent, "action": tool_name})
        return settings()

    @app.delete("/api/settings/exceptions/{eid}")
    def remove_exception(eid: str):
        def fn(raw):
            p = raw.get("policy") or {}
            p["exceptions"] = [e for e in p.get("exceptions") or [] if e.get("id") != eid]
            if not p["exceptions"]:
                del p["exceptions"]
        state.edit_config(fn)
        person_audit("edit_settings", {"section": "stop asking", "removed": eid})
        return settings()

    @app.post("/api/claude-code/open")
    def open_claude_code():
        """A Terminal running Claude Code in the config folder, to change this installation."""
        claude = find_claude()
        if not claude:
            bad("Claude Code isn't installed.")
        cfg = state.config()
        try:
            open_in_terminal(cfg.path, claude, cfg.data_dir)
        except Exception as e:
            bad(f"Couldn't open Claude Code: {e}")
        person_audit("open_claude_code", {"folder": str(cfg.root)})
        return {"ok": True}

    # -- first run -------------------------------------------------------------------

    def model_has_key() -> bool:
        cfg = state.config()
        return model_ready(cfg.provider, cfg.providers)

    def key_arrived() -> None:
        """Work that waits for the model (resumed runs, jobs, Slack, the brief) can start."""
        if resume_when is not None and model_has_key():
            resume_when.set()

    @app.get("/api/setup")
    def setup():
        checking = keys_loaded is not None and not keys_loaded.is_set()
        return {"checking": checking, "needs_key": not checking and not model_has_key()}

    @app.post("/api/setup/key")
    def setup_key(payload: dict = Body(...)):
        """The welcome screen: check the key works, then keep it in the keychain."""
        key = str(payload.get("key", "")).strip()
        if len(key) < 20 or any(c.isspace() for c in key):
            bad("That doesn't look like an API key.")
        cfg = state.config()
        where = own_key_env(cfg.provider, cfg.providers)
        if where is None:
            bad("Gabe's model doesn't take a key. Check Settings → Advanced.")
        env, spec = where
        if spec.get("kind", "anthropic") == "anthropic":
            check_anthropic_key(key, spec.get("base_url"))
        store_key(env, key)
        state.sessions.reset_idle()
        key_arrived()
        person_audit("edit_settings", {"section": "model", "action": "api key set (welcome)"})
        return setup()

    @app.put("/api/settings/api-key")
    def save_api_key(payload: dict = Body(...)):
        """Store the model API key in the OS keychain (desktop app)."""
        key = str(payload.get("key", "")).strip()
        if key and (len(key) < 20 or any(c.isspace() for c in key)):
            bad("That doesn't look like an API key.")
        try:
            from gabe.desktop import set_secret

            set_secret("ANTHROPIC_API_KEY", key or None)
        except Exception as e:
            bad(f"Couldn't save the key to the keychain: {e}")
        state.sessions.reset_idle()  # rebuild agents so they pick up the new key
        key_arrived()
        person_audit("edit_settings", {"section": "model", "action": "api key " + ("set" if key else "removed")})
        return {"key_set": bool(key)}

    # -- providers and models ------------------------------------------------------
    # Several providers at once; Gabe's own model and each tier can be on any of them.

    from gabe.providers import (KINDS, all_specs, has_key, key_env, main_name, model_ready, own_key_env, own_model,
                                split_ref, tier_models)

    def models_settings(cfg) -> dict:
        main = main_name(cfg.provider)
        rows = []
        for name, spec in all_specs(cfg.provider, cfg.providers).items():
            rows.append({
                "name": name, "kind": spec.get("kind", "anthropic"), "main": name == main,
                "base_url": spec.get("base_url") or "", "key_set": has_key(spec),
                "max_tokens_param": spec.get("max_tokens_param") or "max_tokens",
            })
        tiers = tier_models(cfg.provider, cfg.providers)
        return {"providers": rows, "gabe": own_model(cfg.provider, cfg.providers),
                "tiers": {t: tiers.get(t, "") for t in MODEL_TIERS}, "pricing": cfg.pricing or {}}

    def store_key(env: str, value: str | None) -> None:
        try:
            from gabe.desktop import set_secret

            set_secret(env, value)
        except Exception:
            if desktop:
                bad("Couldn't save the key to the keychain.")
            if value:  # browser/dev mode without a keychain: this run only
                os.environ[env] = value
            else:
                os.environ.pop(env, None)

    def models_in_use(raw: dict) -> dict[str, str]:
        """What uses a provider: Gabe's model, the tiers, the FAQ bot. ref → who."""
        p = raw.get("provider") or {"kind": "anthropic"}
        out = {str(p.get("model") or ""): "Gabe"}
        for tier, ref in (p.get("tiers") or {}).items():
            out.setdefault(str(ref), tier)
        for spec in raw.get("integrations") or []:
            if isinstance(spec, dict) and spec.get("name") == "faq" and (spec.get("settings") or {}).get("model"):
                out.setdefault(str(spec["settings"]["model"]), "FAQ bot")
        return out

    @app.put("/api/settings/models")
    def save_models(payload: dict = Body(...)):
        """Gabe's own model and the model behind each tier, each "<provider>:<model>"."""
        cfg = state.config()
        specs = all_specs(cfg.provider, cfg.providers)
        main = main_name(cfg.provider)

        def check(ref: Any, what: str) -> str:
            ref = str(ref or "").strip()
            name, model = split_ref(ref, specs, main)
            if not model.strip() or model != model.strip():
                bad(f"Pick a model for {what}.")
            # Stored bare on the main provider (as before), qualified on any other.
            return model if name == main else f"{name}:{model}"

        tiers = payload.get("tiers") or {}
        unknown = sorted(set(tiers) - set(MODEL_TIERS))
        if unknown:
            bad(f"Unknown tier: {', '.join(unknown)}.")
        new_tiers = {t: check(ref, t.capitalize()) for t, ref in tiers.items() if str(ref or "").strip()}
        gabe = check(payload["gabe"], cfg.assistant_name) if payload.get("gabe") else None

        def fn(raw):
            p = raw.setdefault("provider", {"kind": "anthropic"}) or {"kind": "anthropic"}
            if gabe:
                p["model"] = gabe
            if "tiers" in payload:
                p["tiers"] = new_tiers
            raw["provider"] = p

        state.edit_config(fn)
        state.sessions.reset_idle()
        person_audit("edit_settings", {"section": "model", "action": "models", "gabe": gabe, "tiers": new_tiers})
        return settings()

    PROVIDER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")

    @app.put("/api/settings/providers/{name}")
    def save_provider(name: str, payload: dict = Body(...)):
        """Add or change a provider. Its key goes in the keychain; gabe.yaml gets ${NAME_API_KEY}."""
        cfg = state.config()
        main = main_name(cfg.provider)
        kind = str(payload.get("kind") or "openai_compatible")
        if kind not in KINDS:
            bad(f"Kind must be one of: {', '.join(KINDS)}.")
        key = payload.get("key")
        key = None if key is None else str(key).strip()
        if key and any(c.isspace() for c in key):
            bad("That doesn't look like an API key.")
        if name == main:
            # The main provider is set up in gabe.yaml; here only its key changes.
            env = "ANTHROPIC_API_KEY" if kind == "anthropic" and not (cfg.provider or {}).get("api_key") else None
            if env is None:
                bad("Change the main provider in gabe.yaml.")
            if key is not None:
                store_key(env, key or None)
                state.sessions.reset_idle()
                key_arrived()
                person_audit("edit_settings", {"section": "model", "action": f"{name} key " + ("set" if key else "removed")})
            return settings()
        if not PROVIDER_NAME.fullmatch(name):
            bad("Names are lower case letters, digits, - and _, starting with a letter.")
        base_url = str(payload.get("base_url") or "").strip().rstrip("/")
        if kind == "openai_compatible" and not re.fullmatch(r"https?://\S+", base_url):
            bad("Give the server's address, e.g. https://api.openai.com/v1.")
        env = key_env(name)
        spec = {"kind": kind}
        if base_url:
            spec["base_url"] = base_url
        needs_key = payload.get("needs_key", True)
        if needs_key:
            spec["api_key"] = "${" + env + "}"
        if kind == "openai_compatible" and payload.get("max_tokens_param") == "max_completion_tokens":
            spec["max_tokens_param"] = "max_completion_tokens"
        if kind == "anthropic":
            spec["refusal_fallback"] = not base_url  # the server-side fallback is Anthropic's own
        if key is not None:
            store_key(env, (key or None) if needs_key else None)

        def fn(raw):
            providers = raw.setdefault("providers", {}) or {}
            old = providers.get(name) or {}
            # Settings people added by hand (headers, extra_body, max_tokens…) stay.
            keep = {k: v for k, v in old.items() if k not in ("kind", "base_url", "api_key", "max_tokens_param",
                                                               "refusal_fallback")}
            providers[name] = {**spec, **keep}
            raw["providers"] = providers

        state.edit_config(fn)
        state.sessions.reset_idle()
        key_arrived()
        person_audit("edit_settings", {"section": "model", "action": f"provider {name} saved",
                                       "kind": kind, "base_url": base_url})
        return settings()

    @app.delete("/api/settings/providers/{name}")
    def delete_provider(name: str):
        cfg = state.config()
        if name == main_name(cfg.provider):
            bad("The main provider can't be removed.")
        if name not in (cfg.providers or {}):
            raise HTTPException(404, "No such provider.")
        used = [who for ref, who in models_in_use(state.raw_config()).items() if ref.startswith(name + ":")]
        if used:
            bad(f"{', '.join(used)} still use{'s' if len(used) == 1 else ''} {name}. Pick other models first.")

        def fn(raw):
            providers = raw.get("providers") or {}
            providers.pop(name, None)
            if providers:
                raw["providers"] = providers
            else:
                raw.pop("providers", None)

        state.edit_config(fn)
        try:
            store_key(key_env(name), None)
        except HTTPException:
            pass  # the provider is gone either way; a stale keychain entry does no harm
        person_audit("edit_settings", {"section": "model", "action": f"provider {name} removed"})
        return settings()

    @app.get("/api/settings/providers/{name}/models")
    def provider_models(name: str):
        """The models a provider offers. Doubles as a check that its address and key work."""
        cfg = state.config()
        router = cfg.make_provider()
        try:
            ids = router.backend(name).list_models()
        except ValueError as e:
            raise HTTPException(404, str(e))
        except Exception as e:
            if type(e).__name__ in ("APIConnectionError", "ConnectError", "ConnectTimeout", "ReadTimeout"):
                bad(f"Couldn't reach {name}. Check its address and that it's running.")
            bad(friendly_error(e))
        return {"models": ids}

    # -- updates -----------------------------------------------------------------

    @app.get("/api/updates")
    def updates():
        return updater.public()

    @app.post("/api/updates/check")
    def check_updates():
        return updater.check()

    @app.post("/api/updates/install")
    def install_update():
        try:
            out = updater.install()
        except UpdateError as e:
            bad(str(e))
        person_audit("install_update", {"commit": (out.get("latest") or {}).get("sha", "")})
        return out

    @app.put("/api/updates/settings")
    def update_settings(payload: dict = Body(...)):
        channel = payload.get("channel")
        if channel is not None and channel not in CHANNELS:
            bad("Unknown update channel.")

        def fn(raw):
            u = raw.setdefault("updates", {}) or {}
            if "auto" in payload:
                u["auto"] = bool(payload["auto"])
            if channel:
                u["channel"] = channel
            raw["updates"] = u

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "updates", **({"channel": channel} if channel else {})})
        return updater.check() if channel and updater.kind != "package" else updater.public()

    # -- this computer -------------------------------------------------------------

    @app.get("/api/settings/login-item")
    def get_login_item():
        from gabe import login_item

        ok = login_item.supported()
        return {"supported": ok, "enabled": ok and login_item.is_enabled()}

    @app.put("/api/settings/login-item")
    def put_login_item(payload: dict = Body(...)):
        from gabe import login_item

        if not login_item.supported():
            bad("Only the installed app can open at sign-in.")
        try:
            login_item.set_enabled(bool(payload.get("enabled")))
        except Exception as e:
            bad(f"Couldn't change that: {e}")
        person_audit("edit_settings", {"section": "login_item", "enabled": bool(payload.get("enabled"))})
        return get_login_item()

    @app.put("/api/updates/token")
    def update_token(payload: dict = Body(...)):
        """A GitHub token that can read the repository, kept in the OS keychain."""
        tok = str(payload.get("token", "")).strip()
        if tok and (len(tok) < 20 or any(c.isspace() for c in tok)):
            bad("That doesn't look like a GitHub token.")
        try:
            from gabe.desktop import set_secret

            set_secret(TOKEN_NAME, tok or None)
        except Exception as e:
            bad(f"Couldn't save the token to the keychain: {e}")
        person_audit("edit_settings", {"section": "updates", "action": "token " + ("set" if tok else "removed")})
        return updater.check() if tok else updater.public()

    @app.put("/api/settings/email-mode")
    def email_mode(payload: dict = Body(...)):
        backend = payload.get("backend")
        if backend not in ("gmail", "outbox"):
            bad("Unknown email mode.")

        def fn(raw):
            items = raw.setdefault("integrations", [])
            for i, it in enumerate(items):
                if it == "email" or (isinstance(it, dict) and it.get("name") == "email"):
                    if not isinstance(it, dict):
                        it = {"name": "email", "settings": {}}
                        items[i] = it
                    it.setdefault("settings", {})["backend"] = backend
                    return
            items.append({"name": "email", "settings": {"backend": backend}})

        state.edit_config(fn)
        person_audit("edit_settings", {"section": "email", "backend": backend})
        return settings()

    def set_accounts(accounts: list[str]) -> None:
        def fn(raw):
            for it in raw.get("integrations", []):
                if isinstance(it, dict) and it.get("name") == "email":
                    it.setdefault("settings", {})["accounts"] = accounts
        state.edit_config(fn)

    @app.post("/api/settings/gmail/connect")
    def gmail_connect():
        """Sign in to one more Gmail mailbox (or the first one)."""
        spec = email_spec()
        if not spec or spec.settings.get("backend") != "gmail":
            bad("Switch email to Gmail first.")
        from gabe.integrations.email import gmail_accounts, gmail_paths, gmail_token_path
        from gabe.integrations.gmail_backend import build_service, load_credentials

        ctx = email_ctx()
        creds, primary = gmail_paths(ctx)
        if not creds.exists():
            bad("The Google sign-in file is missing. See docs/GMAIL_SETUP.md, step 1.")

        def go():
            pending = ctx.path("gmail_token_pending.json")
            pending.unlink(missing_ok=True)
            address = build_service(load_credentials(creds, pending, interactive=True)) \
                .users().getProfile(userId="me").execute()["emailAddress"]
            accounts = gmail_accounts(email_ctx().settings)
            if not accounts and primary.exists():  # record the mailbox that was connected before
                accounts = [gmail_client().address()]
            if address in accounts:  # signing in again refreshes that mailbox's token
                set_accounts(accounts)
                pending.replace(gmail_token_path(email_ctx(), address))
                return {"address": address}
            accounts.append(address)
            set_accounts(accounts)
            pending.replace(gmail_token_path(email_ctx(), address))
            _gmail_address.pop("value", None)
            person_audit("edit_settings", {"section": "email", "action": "connect", "address": address})
            return {"address": address}

        return state.start_job("gmail", go, label="Gmail connection")

    @app.post("/api/settings/gmail/disconnect")
    def gmail_disconnect(payload: dict = Body(default={})):
        from gabe.integrations.email import gmail_accounts, gmail_token_path

        ctx = email_ctx()
        accounts = gmail_accounts(ctx.settings)
        address = str(payload.get("address", ""))
        if not accounts or (len(accounts) == 1 and address in ("", accounts[0])):
            gmail_token_path(ctx).unlink(missing_ok=True)
            if accounts:
                set_accounts([])
        else:
            if address not in accounts:
                bad("That mailbox isn't connected.")
            gmail_token_path(ctx, address).unlink(missing_ok=True)
            rest = [a for a in accounts if a != address]
            if address == accounts[0]:  # the next mailbox takes over the main token file
                gmail_token_path(ctx, rest[0]).replace(gmail_token_path(ctx))
            set_accounts(rest)
        _gmail_address.pop("value", None)
        person_audit("edit_settings", {"section": "email", "action": "disconnect", "address": address})
        return {"ok": True}

    # -- calendar --------------------------------------------------------------

    @app.get("/api/calendar")
    def calendar(date: str = "", days: int = 1):
        """Events from the start of `date` (default today) for `days` days."""
        from gabe.integrations.calendar import calendar_client_from_config, day_events

        st = calendar_status()
        if st["state"] not in ("connected", "practice"):
            return {"status": st, "events": []}
        if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            bad("That isn't a date.")
        cfg = state.config()
        try:
            client = calendar_client_from_config(cfg)
            events = day_events(cfg, datetime.fromisoformat(date or today_str()).date(), max(1, min(days, 14)), client)
            if st["state"] == "connected" and "value" not in _calendar_address:
                _calendar_address["value"] = client.address()
                st = calendar_status()
        except Exception as e:
            return {"status": {**st, "state": "error", "message": friendly_error(e)}, "events": []}
        return {"status": st, "events": events}

    @app.put("/api/settings/calendar-mode")
    def calendar_mode(payload: dict = Body(...)):
        backend = payload.get("backend")
        if backend not in ("google", "local", "off"):
            bad("Unknown calendar mode.")

        def fn(raw):
            items = raw.setdefault("integrations", [])
            for i, it in enumerate(items):
                if it == "calendar" or (isinstance(it, dict) and it.get("name") == "calendar"):
                    if backend == "off":
                        del items[i]
                        return
                    if not isinstance(it, dict):
                        it = {"name": "calendar", "settings": {}}
                        items[i] = it
                    it.setdefault("settings", {})["backend"] = backend
                    return
            if backend != "off":
                items.append({"name": "calendar", "settings": {"backend": backend}})

        state.edit_config(fn)
        _calendar_address.pop("value", None)
        person_audit("edit_settings", {"section": "calendar", "backend": backend})
        return settings()

    @app.post("/api/settings/calendar/connect")
    def calendar_connect():
        from gabe.integrations.calendar import calendar_ctx, calendar_paths, calendar_spec
        from gabe.integrations.gcal_backend import SCOPES, GoogleCalendarClient, build_service
        from gabe.integrations.gmail_backend import load_credentials

        cfg = state.config()
        spec = calendar_spec(cfg)
        if not spec or spec.settings.get("backend", "google") != "google":
            bad("Switch the calendar to Google Calendar first.")
        ctx = calendar_ctx(cfg)
        creds, token = calendar_paths(ctx)
        if not creds.exists():
            bad("The Google sign-in file is missing. See docs/GMAIL_SETUP.md, step 1.")

        def go():
            pending = ctx.path("google_token_pending.json")
            pending.unlink(missing_ok=True)
            service = build_service(load_credentials(creds, pending, interactive=True, scopes=SCOPES))
            address = GoogleCalendarClient(lambda: service).address()
            pending.replace(token)
            _calendar_address["value"] = address
            person_audit("edit_settings", {"section": "calendar", "action": "connect", "address": address})
            return {"address": address}

        return state.start_job("calendar", go, label="Calendar connection")

    @app.post("/api/settings/calendar/disconnect")
    def calendar_disconnect():
        from gabe.integrations.calendar import calendar_ctx, calendar_paths

        _, token = calendar_paths(calendar_ctx(state.config()))
        token.unlink(missing_ok=True)
        address = _calendar_address.pop("value", "")
        person_audit("edit_settings", {"section": "calendar", "action": "disconnect", "address": address})
        return {"ok": True}

    # -- MCP servers that sign in with OAuth (Granola) -----------------------------

    # Reading meetings runs freely; edits to notes ask (Granola marks which is which).
    GRANOLA = {"url": "https://mcp.granola.ai/mcp", "auth": "oauth", "trust_annotations": True,
               "exclude": ["sign_out", "give_feedback"]}

    def mcp_server_spec(name: str) -> dict[str, Any] | None:
        spec = next((i for i in state.config().integrations if i.name == "mcp"), None)
        return ((spec.settings.get("servers") or {}).get(name) or None) if spec else None

    def add_mcp_server(name: str, server: dict[str, Any]) -> None:
        def fn(raw):
            items = raw.setdefault("integrations", [])
            for i, it in enumerate(items):
                if it == "mcp":
                    items[i] = it = {"name": "mcp"}
                if isinstance(it, dict) and it.get("name") == "mcp":
                    break
            else:
                it = {"name": "mcp"}
                items.append(it)
            settings = it.get("settings") or {}
            it["settings"] = settings
            servers = settings.get("servers") or {}
            settings["servers"] = servers
            servers.setdefault(name, dict(server))
        state.edit_config(fn)

    def mcp_store(name: str) -> Path:
        from gabe.integrations import mcp as mcp_integration
        from gabe.integrations.mcp_oauth import store_path

        cfg = state.config()
        return store_path(mcp_integration.oauth_dir(IntegrationContext("mcp", {}, cfg.data_dir, cfg)), name)

    def refresh_mcp(name: str) -> None:
        from gabe.integrations import mcp as mcp_integration

        try:
            mcp_integration.manager().reconnect(name)
        except RuntimeError:
            pass
        registry()  # registers the server's tools and updates its status

    @app.post("/api/settings/mcp/{name}/sign-in")
    def mcp_sign_in(name: str):
        """Sign in to an `auth: oauth` MCP server in the browser. Granola is added first if needed."""
        if name == "granola" and mcp_server_spec(name) is None:
            add_mcp_server(name, GRANOLA)
            person_audit("edit_settings", {"section": "connections", "action": "add", "server": name})
        spec = mcp_server_spec(name)
        if not spec or spec.get("auth") != "oauth" or not spec.get("url"):
            bad("That service doesn't sign in this way.")
        from gabe.integrations.mcp import expand
        from gabe.integrations.mcp_oauth import sign_in

        url, path = expand(spec["url"]), mcp_store(name)

        def go():
            import asyncio

            tools = asyncio.run(sign_in(url, path))
            refresh_mcp(name)
            person_audit("edit_settings", {"section": "connections", "action": "connect", "server": name})
            return {"tools": len(tools)}

        return state.start_job(f"mcp-{name}", go, label=f"{name.capitalize()} connection")

    @app.post("/api/settings/mcp/{name}/sign-out")
    def mcp_sign_out(name: str):
        spec = mcp_server_spec(name)
        if not spec or spec.get("auth") != "oauth":
            bad("That service doesn't sign in this way.")
        from gabe.integrations.mcp_oauth import sign_out

        sign_out(mcp_store(name))
        refresh_mcp(name)
        person_audit("edit_settings", {"section": "connections", "action": "disconnect", "server": name})
        return {"ok": True}

    def playbook_path(name: str) -> Path:
        cfg = state.config()
        if not cfg.playbooks_dir:
            bad("No playbooks folder is set in the config.")
        slug = re.sub(r"[^a-z0-9-]+", "-", name.strip().lower()).strip("-")
        if not slug:
            bad("Give the playbook a name.")
        cfg.playbooks_dir.mkdir(parents=True, exist_ok=True)
        return cfg.playbooks_dir / f"{slug}.md"

    @app.put("/api/playbooks/{name}")
    def save_playbook(name: str, payload: dict = Body(...)):
        p = playbook_path(name)
        old = payload.get("rename_from")
        text = str(payload.get("text", "")).strip()
        if not text:
            bad("A playbook can't be empty.")
        p.write_text(text + "\n")
        if old and playbook_path(old) != p:
            playbook_path(old).unlink(missing_ok=True)
        person_audit("edit_playbook", {"name": p.stem})
        return {"name": p.stem, "text": text}

    @app.delete("/api/playbooks/{name}")
    def delete_playbook(name: str):
        p = playbook_path(name)
        if not p.exists():
            bad("That playbook doesn't exist.", 404)
        p.unlink()
        person_audit("delete_playbook", {"name": p.stem})
        return {"ok": True}

    # -- FAQ bot -----------------------------------------------------------------
    # Documents in the FAQ folder (config/faq/), the Slack connection and what customers asked.

    from gabe.faq.answer import FaqResponder
    from gabe.faq.learn import Followups, add_team_answer
    from gabe.faq.library import FaqLibrary
    from gabe.faq.settings import ANSWER_MODES, APP_TOKEN_ENV, BOT_TOKEN_ENV, FaqSettings, SlackSettings
    from gabe.faq.slack import MANIFEST, faq_tokens, question_log, slack_error

    def faq_settings() -> FaqSettings:
        s = FaqSettings.from_config(state.config())
        if s is None:
            bad("The FAQ bot isn't turned on.", 409)
        return s

    def edit_faq(fn) -> None:
        """Change the faq integration's settings in gabe.yaml (adding it if needed)."""
        def edit(raw):
            items = raw.setdefault("integrations", []) or []
            raw["integrations"] = items
            for i, it in enumerate(items):
                if it == "faq" or (isinstance(it, dict) and it.get("name") == "faq"):
                    if not isinstance(it, dict):
                        it = items[i] = {"name": "faq", "settings": {}}
                    it["settings"] = it.get("settings") or {}
                    fn(it["settings"])
                    return
            entry = {"name": "faq", "settings": {"folder": "faq"}}
            fn(entry["settings"])
            items.append(entry)
        state.edit_config(edit)

    def resync(service) -> None:
        if run_slack:
            threading.Thread(target=service.sync, daemon=True, name="slack-sync").start()

    def faq_questions(cfg) -> list[dict[str, Any]]:
        """The latest questions, each with any team replies in its thread and the answer a person
        wrote here."""
        followups = Followups(cfg.data_dir).all()
        return [{**q, **followups.get(q.get("id"), {})} for q in question_log(cfg).recent(100)]

    @app.get("/api/faq")
    def faq():
        cfg = state.config()
        s = FaqSettings.from_config(cfg)
        if s is None:
            return {"enabled": False}
        sl = s.slack
        return {
            "enabled": True,
            "model": s.model,
            "tone": s.tone,
            "where_to_look": s.where_to_look,
            "documents": [d.summary() for d in FaqLibrary(s.folder).documents()],
            "slack": {k: v for k, v in vars(sl).items() if k not in ("bot_token", "app_token")}
                     | {"bot_token_set": bool(sl.bot_token), "app_token_set": bool(sl.app_token)},
            "status": slack.status(),
            "reply_rule": Policy.from_config(cfg.policy).decide(REPLY_TOOL).value,
            "questions": faq_questions(cfg),
            "manifest": json.dumps(MANIFEST, indent=2),
            "desktop": desktop,
        }

    @app.post("/api/faq/enable")
    def faq_enable():
        if FaqSettings.from_config(state.config()) is None:
            edit_faq(lambda st: None)
            person_audit("edit_settings", {"section": "faq", "action": "turned on"})
        return faq()

    @app.post("/api/faq/documents")
    def faq_upload(payload: dict = Body(...)):
        import base64
        import binascii

        name = str(payload.get("name", "")).strip()
        try:
            data = base64.b64decode(str(payload.get("content_b64", "")), validate=True)
        except (binascii.Error, ValueError):
            bad("That file didn't upload properly. Try again.")
        if not name or not data:
            bad("Choose a file first.")
        try:
            doc = FaqLibrary(faq_settings().folder).add(name, data)
        except ValueError as e:
            bad(str(e))
        person_audit("upload_faq", {"name": doc.name, "entries": len(doc.entries)})
        return doc.summary()

    @app.get("/api/faq/documents/{name}")
    def faq_document(name: str):
        doc = FaqLibrary(faq_settings().folder).document(name)
        if doc is None:
            bad("That document doesn't exist.", 404)
        return {**doc.summary(), "items": [e.to_dict() for e in doc.entries]}

    @app.delete("/api/faq/documents/{name}")
    def faq_delete(name: str):
        try:
            removed = FaqLibrary(faq_settings().folder).remove(name)
        except ValueError:
            removed = False
        if not removed:
            bad("That document doesn't exist.", 404)
        person_audit("delete_faq", {"name": name})
        return {"ok": True}

    @app.post("/api/faq/try")
    def faq_try(payload: dict = Body(...)):
        """What the bot would say to this message (nothing is posted)."""
        question = str(payload.get("question", "")).strip()
        if not question:
            bad("Type a question first.")
        cfg = state.config()
        responder = FaqResponder(faq_settings(), faq_provider(cfg), assistant=cfg.assistant_name,
                                 company=str(cfg.company.get("name", "")), on_usage=state.record_usage)
        try:
            return responder.answer(question).to_dict()
        except Exception as e:
            bad(friendly_error(e), 502)

    @app.post("/api/faq/questions/{qid}/answer")
    def faq_answer(qid: str, payload: dict = Body(...)):
        """A person answers a question the bot couldn't: the answer is saved to the FAQ (Team
        answers), posted in the customer's thread, or both. Posting is the person's own act, so it
        doesn't wait for approval, but a rule that blocks answers on Slack still blocks it."""
        cfg = state.config()
        settings = faq_settings()
        q = question_log(cfg).find(qid)
        if q is None:
            bad("That question isn't in the log any more.", 404)
        question = str(payload.get("question") or q.get("text") or "").strip()
        answer = str(payload.get("answer") or "").strip()
        reply, save = bool(payload.get("reply")), bool(payload.get("save"))
        if not answer:
            bad("Write the answer first.")
        if not (reply or save):
            bad("Choose where the answer goes.")
        bot = None
        if reply:
            if Policy.from_config(cfg.policy).decide(REPLY_TOOL) is Decision.DENY:
                bad("Your approval rules block answers on Slack.", 409)
            try:
                bot = slack.bot()
            except RuntimeError:
                bad("Slack isn't connected.", 409)
        followups = Followups(cfg.data_dir)
        doc = None
        if save:
            try:
                doc = add_team_answer(settings.folder, question, answer)
            except ValueError as e:
                bad(str(e))
            person_audit("add_faq_entry", {"document": doc, "question": question, "answer": answer})
        if bot is not None:
            args = {"channel": q.get("channel_name", ""), "question": q.get("text", ""), "reply": answer}
            try:
                bot.post_answer(q, answer)
            except Exception as e:
                log.warning("couldn't post an answer in Slack: %s", e)
                state.audit().record(agent=PERSON, tool=REPLY_TOOL.name, input=args, outcome="error", error=True)
                if doc:
                    followups.resolve(qid, question=question, answer=answer, saved=True, document=doc, by=PERSON)
                bad(("Saved to the FAQ, but it wasn't posted. " if doc else "") + slack_error(e), 502)
            person_audit(REPLY_TOOL.name, args)
        followups.resolve(qid, question=question, answer=answer, posted=bot is not None, saved=bool(doc),
                          document=doc, by=PERSON)

        def close(d):  # the task the bot made for this question, if any
            for t in d["tasks"]:
                if t.get("faq_question") == qid and t.get("status") in ("open", "in_progress", "blocked"):
                    t["status"] = "done"
        tasks_store().update(close)
        return faq()

    @app.get("/api/faq/channels")
    def faq_channels():
        """The channels the Slack bot can see, and which ones it's in."""
        faq_settings()
        try:
            return slack.bot().channels()
        except RuntimeError as e:
            bad(str(e), 409)
        except Exception as e:
            bad(f"Couldn't list Slack channels: {e}", 502)

    @app.put("/api/faq/settings")
    def faq_save(payload: dict = Body(...)):
        current = faq_settings()
        sl = payload.get("slack") or {}
        answer = sl.get("answer", current.slack.answer)
        if answer not in ANSWER_MODES:
            bad("Unknown answer mode.")
        try:
            per_hour = int(sl.get("per_user_per_hour", current.slack.per_user_per_hour))
        except (TypeError, ValueError):
            bad("Replies per person per hour must be a number.")
        model = str(payload.get("model", current.model))
        if model not in ("haiku", "sonnet", "opus"):
            bad("Unknown model.")

        def ids(v) -> list[str]:
            return [str(x).strip() for x in (v or []) if str(x).strip()]

        new = SlackSettings(
            enabled=bool(sl.get("enabled", current.slack.enabled)),
            channels=ids(sl.get("channels", current.slack.channels)),
            direct_messages=bool(sl.get("direct_messages", current.slack.direct_messages)),
            answer=answer,
            staff=ids(sl.get("staff", current.slack.staff)),
            follow_ups=bool(sl.get("follow_ups", current.slack.follow_ups)),
            per_user_per_hour=max(0, per_hour),
            notify_channel=str(sl.get("notify_channel", current.slack.notify_channel)).strip(),
            create_task=bool(sl.get("create_task", current.slack.create_task)),
            task_owner=str(sl.get("task_owner", current.slack.task_owner)).strip(),
            say_so=bool(sl.get("say_so", current.slack.say_so)),
            holding_reply=str(sl.get("holding_reply", current.slack.holding_reply)).strip(),
        )

        def fn(st):
            st["model"] = model
            st["tone"] = str(payload.get("tone", current.tone)).strip()
            st["where_to_look"] = str(payload.get("where_to_look", current.where_to_look)).strip()
            old = st.get("slack") or {}
            st["slack"] = {**{k: v for k, v in old.items() if k in ("bot_token", "app_token")}, **new.to_dict()}

        edit_faq(fn)
        person_audit("edit_settings", {"section": "faq"})
        joined: dict[str, str] = {}
        if new.enabled and new.channels and slack.status().get("state") == "connected":
            try:
                joined = slack.bot().join(new.channels)  # so it sees the questions asked there
            except Exception as e:
                log.warning("couldn't join Slack channels: %s", e)
        resync(slack)
        return {**faq(), "joined": joined}

    def save_bot_tokens(payload: dict, section: str, envs: tuple[str, str], service) -> None:
        """A Slack app's bot and app tokens go in the OS keychain (desktop app), never in gabe.yaml.
        The FAQ bot and Gabe in Slack each have their own app, so their own pair (`envs`)."""
        changes = {}
        for field_name, env, prefix in (("bot_token", envs[0], "xoxb-"), ("app_token", envs[1], "xapp-")):
            if field_name not in payload:
                continue
            value = str(payload.get(field_name) or "").strip()
            if value and (not value.startswith(prefix) or any(c.isspace() for c in value)):
                bad(f"The {'bot' if prefix == 'xoxb-' else 'app'} token starts with {prefix}")
            changes[env] = value or None
        for env, value in changes.items():
            try:
                from gabe.desktop import set_secret

                set_secret(env, value)
            except Exception:
                if desktop:
                    bad("Couldn't save the token to the keychain.")
                if value:  # browser/dev mode without a keychain: this run only
                    os.environ[env] = value
                else:
                    os.environ.pop(env, None)
        person_audit("edit_settings", {"section": section, "action": "slack tokens " + ", ".join(
            f"{'bot' if k == envs[0] else 'app'} {'set' if v else 'removed'}" for k, v in changes.items())})
        resync(service)

    @app.put("/api/faq/tokens")
    def faq_tokens(payload: dict = Body(...)):
        save_bot_tokens(payload, "faq", (BOT_TOKEN_ENV, APP_TOKEN_ENV), slack)
        return faq()

    # -- the user's own Slack (gabe/slack_watch.py) -----------------------------------

    from gabe import slack_watch as sw

    def edit_slack(fn) -> None:
        """Change the slack integration's settings in gabe.yaml (adding it if needed)."""
        def edit(raw):
            items = raw.setdefault("integrations", []) or []
            raw["integrations"] = items
            for i, it in enumerate(items):
                if it == sw.INTEGRATION or (isinstance(it, dict) and it.get("name") == sw.INTEGRATION):
                    if not isinstance(it, dict):
                        it = items[i] = {"name": sw.INTEGRATION, "settings": {}}
                    it["settings"] = it.get("settings") or {}
                    fn(it["settings"])
                    return
            entry = {"name": sw.INTEGRATION, "settings": {}}
            fn(entry["settings"])
            items.append(entry)
        state.edit_config(edit)

    @app.get("/api/slack")
    def slack_info():
        cfg = state.config()
        s = sw.WatchSettings.from_config(cfg)
        from gabe.slack_chat import assistant_tokens, manifest as gabe_manifest

        manifest = gabe_manifest(cfg.assistant_name)
        bot_token, app_token = assistant_tokens(cfg)
        out = {"enabled": s is not None, "manifest": json.dumps(manifest, indent=2), "desktop": desktop,
               "status": slack_watch.status(),
               "task_rule": Policy.from_config(cfg.policy).decide(sw.NOTE_TOOL).value,
               "chat": ChatSettings.from_config(cfg).to_dict(), "owner": slack_watch.owner_id(),
               "bot": {"status": slack_chat.status(), "bot_token_set": bool(bot_token), "app_token_set": bool(app_token)}}
        if s is not None:
            out.update(settings=s.to_dict(), token_set=bool(s.user_token),
                       recent=[{k: m[k] for k in ("ts", "where", "who", "text", "mine")}
                               for m in sw.recent_messages(cfg, 24)[-30:]][::-1])
        return out

    @app.post("/api/slack/enable")
    def slack_enable():
        if sw.WatchSettings.from_config(state.config()) is None:
            edit_slack(lambda st: st.update(sw.WatchSettings().to_dict()))
            person_audit("edit_settings", {"section": "slack", "action": "turned on"})
        return slack_info()

    @app.put("/api/slack/settings")
    def slack_save(payload: dict = Body(...)):
        current = sw.WatchSettings.from_config(state.config())
        if current is None:
            bad("Slack isn't turned on.", 409)
        try:
            every = int(payload.get("every_minutes", current.every_minutes))
        except (TypeError, ValueError):
            bad("Minutes must be a number.")
        if every < 5:
            bad("Check at most every 5 minutes.")
        model = str(payload.get("model", current.model))
        if model not in ("haiku", "sonnet", "opus"):
            bad("Unknown model.")
        new = sw.WatchSettings(
            direct_messages=bool(payload.get("direct_messages", current.direct_messages)),
            channels=[str(c).strip() for c in payload.get("channels", current.channels) if str(c).strip()],
            every_minutes=every,
            note_tasks=bool(payload.get("note_tasks", current.note_tasks)),
            task_owner=str(payload.get("task_owner", current.task_owner)).strip(),
            model=model,
        )
        edit_slack(lambda st: st.update(new.to_dict()))
        person_audit("edit_settings", {"section": "slack"})
        return slack_info()

    @app.put("/api/slack/token")
    def slack_token(payload: dict = Body(...)):
        """The user token goes in the OS keychain (desktop app), never in gabe.yaml."""
        value = str(payload.get("user_token") or "").strip()
        if value and (not value.startswith("xoxp-") or any(c.isspace() for c in value)):
            bad("The user token starts with xoxp-")
        try:
            from gabe.desktop import set_secret

            set_secret(sw.USER_TOKEN_ENV, value or None)
        except Exception:
            if desktop:
                bad("Couldn't save the token to the keychain.")
            if value:  # browser/dev mode without a keychain: this run only
                os.environ[sw.USER_TOKEN_ENV] = value
            else:
                os.environ.pop(sw.USER_TOKEN_ENV, None)
        person_audit("edit_settings", {"section": "slack", "action": f"user token {'set' if value else 'removed'}"})
        if value:
            threading.Thread(target=lambda: slack_watch.tick(force=True), daemon=True, name="slack-watch-now").start()
        resync(slack_chat)  # the user's message events come over Gabe's connection
        return slack_info()

    @app.put("/api/slack/chat")
    def slack_chat_save(payload: dict = Body(...)):
        """Who can talk to Gabe in Slack, and where."""
        if sw.WatchSettings.from_config(state.config()) is None:
            bad("Slack isn't turned on.", 409)
        current = ChatSettings.from_config(state.config())
        new = ChatSettings.from_dict({**current.to_dict(), **{k: payload[k] for k in ("enabled", "people", "channels", "share", "approvals") if k in payload}})
        bad_ids = [p for p in new.people if not re.fullmatch(r"[UW][A-Z0-9]{6,}", p)]
        if bad_ids:
            bad(f"Not a Slack member ID: {', '.join(bad_ids)}. Find it under a person's profile → ⋯ → Copy member ID.")
        edit_slack(lambda st: st.update(chat=new.to_dict()))
        person_audit("edit_settings", {"section": "slack", "action": "chat " + ("on" if new.enabled else "off")
                                                    + (", share rules changed" if new.share != current.share else "")})
        resync(slack_chat)
        return slack_info()

    @app.put("/api/slack/bot-tokens")
    def slack_bot_tokens(payload: dict = Body(...)):
        from gabe import slack_chat as sc

        save_bot_tokens(payload, "slack", (sc.BOT_TOKEN_ENV, sc.APP_TOKEN_ENV), slack_chat)
        return slack_info()

    @app.post("/api/slack/connect")
    def slack_connect(payload: dict = Body(...)):
        """Gabe's Slack app in one paste: finds the bot (xoxb-), app (xapp-) and user (xoxp-)
        tokens in whatever was pasted, in any order, and saves each where it belongs."""
        from gabe import slack_chat as sc

        text = str(payload.get("text") or "")
        found = {kind: (re.findall(rf"\b{prefix}[A-Za-z0-9-]+", text) or [""])[-1]
                 for kind, prefix in (("bot_token", "xoxb-"), ("app_token", "xapp-"), ("user_token", "xoxp-"))}
        if not any(found.values()):
            bad("No Slack tokens found. They start with xoxb-, xapp- or xoxp-.")
        if sw.WatchSettings.from_config(state.config()) is None:
            edit_slack(lambda st: st.update(sw.WatchSettings().to_dict()))
        pair = {k: v for k, v in found.items() if k != "user_token" and v}
        if pair:
            save_bot_tokens(pair, "slack", (sc.BOT_TOKEN_ENV, sc.APP_TOKEN_ENV), slack_chat)
        if found["user_token"]:
            slack_token({"user_token": found["user_token"]})
        return {**slack_info(), "saved": [k for k, v in found.items() if v]}

    @app.post("/api/slack/scan")
    def slack_scan():
        """Check Slack now."""
        if sw.WatchSettings.from_config(state.config()) is None:
            bad("Slack isn't turned on.", 409)
        result = slack_watch.tick(force=True)
        st = slack_watch.status()
        if result is None and st.get("state") == "error":
            bad(st.get("error") or "Couldn't read Slack.", 502)
        return slack_info()

    # -- agents ----------------------------------------------------------------
    # Gabe, the briefing writer and every team member (config/team.yaml), as one list.

    from gabe.team import CHIEF_ID, DEFAULT_FREEDOM, FREEDOM_LEVELS, MODEL_TIERS, Member, TeamError, load_team, make_id, save_team

    def team_path() -> Path:
        """The team file, created from legacy `delegates:` the first time the team is edited."""
        cfg = state.config()
        if cfg.team_file is not None:
            return cfg.team_file
        path = cfg.root / "team.yaml"
        if not path.exists():
            save_team(path, cfg.team())
        def move(raw):  # the team now lives in team.yaml; config can't have both
            raw["team_file"] = "team.yaml"
            raw.pop("delegates", None)
        state.edit_config(move)
        return path

    def edit_team(fn) -> None:
        path = team_path()
        team = load_team(path)
        try:
            fn(team)
            team.validate()  # edited members' actions are checked in member_from_payload
        except TeamError as e:
            bad(str(e))
        save_team(path, team)

    def agent_rows(cfg) -> list[dict[str, Any]]:
        from gabe.app import HIRE

        reg = registry()
        reg.register(Tool(HIRE, "", {}, lambda **k: None, Risk.WRITE, "team", ask_first=True))  # for its rule
        all_tools = [t.name for t in reg.tools()]
        pol = Policy.from_config(cfg.policy)
        team = cfg.team()
        from gabe.app import chief_tools

        own = chief_tools(cfg, team, set(all_tools))
        rows = [{
            "id": "chief", "name": cfg.assistant_name, "log_name": cfg.assistant_name, "kind": "chief",
            "role": "Chief of staff. Hands your requests to the team.",
            "instructions": "", "tools": sorted(set((own if own is not None else all_tools) + [HIRE])) + (["delegate"] if team.reports(CHIEF_ID) else []),
            "paused": cfg.paused, "held": False, "rules": (cfg.policy or {}).get("tools") or {}, "reports_to": "you",
            "freedom": None, "model": None,
        }, {
            "id": "briefing", "name": "Briefing writer", "log_name": f"{cfg.assistant_name} (briefing)", "kind": "briefing",
            "role": "Writes the daily brief. Read only.",
            "instructions": "", "tools": [t.name for t in reg.tools() if t.risk is Risk.READ and t.name != HIRE],
            "paused": BriefingSettings.from_config(cfg).paused, "held": False, "rules": {}, "reports_to": "chief",
            "freedom": None, "model": None,
        }]
        # The model each agent runs on: Gabe's own for Gabe and the briefing writer; a member's
        # fixed model, or for one on Default (picked per job), whatever its last job ran on.
        from gabe.providers import own_model, tier_models
        from gabe.usage import read_events

        tiers = tier_models(cfg.provider, cfg.providers)
        tier_of = {ref: t for t, ref in tiers.items()}
        for t, ref in tiers.items():  # usage from before providers were recorded: bare model ids
            tier_of.setdefault(ref.split(":", 1)[1], t)

        def used_ref(e: dict) -> str | None:
            if not e.get("model"):
                return None
            return f"{e['provider']}:{e['model']}" if e.get("provider") else e["model"]

        last_model = {e.get("agent"): used_ref(e) for e in read_events(cfg.data_dir / "usage.jsonl")}
        gabe_model = own_model(cfg.provider, cfg.providers)
        for r in rows:
            r["model_in_use"] = tier_of.get(gabe_model, gabe_model)
        for m in team.members:
            used = last_model.get(m.name)
            rows.append({
                "model_in_use": m.model or (tier_of.get(used, used) if used else None),
                "id": m.id, "name": m.name, "log_name": m.name, "kind": "member", "role": m.job,
                "instructions": m.instructions, "tools": [t for t in (m.skills or all_tools) if t in all_tools] + (["delegate"] if team.reports(m.id) else []),
                "all_tools": m.skills is None, "paused": not m.active, "held": m.active and not team.is_working(m.id),
                "rules": dict(m.rules), "reports_to": m.reports_to, "freedom": m.freedom, "model": m.model,
            })
        for r in rows:
            p = pol
            if r["kind"] == "member":
                p = team.get(r["id"]).policy(pol)
            r["decisions"], r["company"] = {}, {}
            for name in r["tools"]:
                t = reg.get(name) or (find_tool("delegate") if name == "delegate" else None)
                if t:
                    r["decisions"][name] = "allow" if r["kind"] == "briefing" else p.decide(t).value
                    r["company"][name] = pol.decide(t).value
        return rows

    def agent_or_404(cfg, aid: str) -> dict[str, Any]:
        row = next((r for r in agent_rows(cfg) if r["id"] == aid), None)
        if not row:
            bad("That agent doesn't exist any more.", 404)
        return row

    @app.get("/api/agents")
    def agents(day: str = ""):
        cfg = state.config()
        rows = agent_rows(cfg)
        tz = company_tz(cfg)
        day = day or today_str()
        live = state.live_view()
        pending = [a for a in state.approvals.all() if a["status"] == "pending"]
        by_log = {r["log_name"]: r["id"] for r in rows}
        by_log.update({r["id"]: r["id"] for r in rows if r["kind"] == "member"})  # older logs used ids
        by_log["briefing"] = "briefing"  # the brief's email send
        timeline: dict[str, list] = {r["id"]: [] for r in rows}
        timeline["you"] = []
        audit_rows = read_audit()
        ever = {by_log.get(r.get("agent", "")) for r in audit_rows}
        for row in reversed(audit_rows):
            try:
                local = datetime.fromisoformat(row["ts"]).astimezone(tz)
            except (KeyError, ValueError):
                continue
            if local.strftime("%Y-%m-%d") != day:
                continue
            aid = "you" if row.get("agent") == PERSON else by_log.get(row.get("agent", ""))
            if aid is None:
                continue
            timeline[aid].append({"ts": row["ts"], "minute": local.hour * 60 + local.minute,
                                  "tool": row.get("tool"), "outcome": row.get("outcome"), "input": row.get("input")})
        brief_running = (state.job("brief") or {}).get("status") == "running"
        for r in rows:
            lv = live.get(r["log_name"], {})
            waits = [a for a in pending if a.get("agent") == r["log_name"]]
            working = lv.get("working", 0) > 0 or (r["kind"] == "briefing" and brief_running)
            r["status"] = ("waiting" if waits else "working" if working
                           else "paused" if r["paused"] or r["held"] else "idle")
            r["now"] = lv.get("now") if working else None
            handed = lv.get("from") if working else None
            r["handed_by"] = "you" if handed == "you" else by_log.get(handed) if handed else None
            r["session"] = lv.get("session")
            r["waiting"] = [a["id"] for a in waits]
            r["asking"] = any(a.get("kind") == "question" for a in waits)
            r["never_used"] = r["kind"] == "member" and r["id"] not in ever and not working
            items = timeline[r["id"]]
            r["today"] = {"done": sum(1 for i in items if i["outcome"] == "ok"),
                          "problems": sum(1 for i in items if i["outcome"] != "ok"), "total": len(items)}
        return {"day": day, "today": today_str(), "agents": rows, "timeline": timeline,
                "request": state.job("agent_request"),
                "freedom_levels": [{"key": f.key, "label": f.label, "explanation": f.explanation,
                                    "ceiling": {r.value: d.value for r, d in f.ceiling.items()}}
                                   for f in FREEDOM_LEVELS.values()]}

    @app.post("/api/agents/{aid}/pause")
    def pause_agent(aid: str, payload: dict = Body(...)):
        cfg = state.config()
        row = agent_or_404(cfg, aid)
        paused = bool(payload.get("paused"))
        if row["kind"] == "member":
            def fn(team):
                team.get(aid).active = not paused
            edit_team(fn)
        else:
            def fn(raw):
                section = raw.setdefault("assistant" if row["kind"] == "chief" else "briefing", {})
                if paused:
                    section["paused"] = True
                else:
                    section.pop("paused", None)
            state.edit_config(fn)
        person_audit("pause_agent" if paused else "resume_agent", {"agent": row["name"]})
        return {"ok": True}

    @app.put("/api/agents/chief/rules")
    def chief_rules(payload: dict = Body(...)):
        rules = {k: v for k, v in (payload.get("rules") or {}).items() if v}
        if any(v not in DECISIONS for v in rules.values()):
            bad("Each rule must be allow, ask or deny.")
        state.edit_config(lambda raw: raw.setdefault("policy", {}).__setitem__("tools", rules))
        person_audit("edit_agent_rules", {"agent": state.config().assistant_name})
        return {"ok": True}

    def member_from_payload(payload: dict, existing: Member | None, team) -> Member:
        known = set(team_skills(state.config()))
        name = str(payload.get("name", existing.name if existing else "")).strip()
        if not name:
            bad("Give the agent a name.")
        skills = payload.get("tools", existing.skills if existing else None)
        if skills is not None:
            skills = [t for t in skills if t != "delegate"]
            unknown = [t for t in skills if t not in known]
            if unknown:
                bad(f"Unknown action(s): {', '.join(unknown)}")
            if not skills:
                bad("Give the agent at least one thing it can do.")
        freedom = payload.get("freedom", existing.freedom if existing else DEFAULT_FREEDOM)
        if freedom not in FREEDOM_LEVELS:
            bad("Unknown freedom level.")
        model = payload.get("model", existing.model if existing else None) or None
        if model is not None and model not in MODEL_TIERS:
            bad("Unknown model.")
        rules = payload.get("rules", existing.rules if existing else {}) or {}
        if any(v not in ("ask", "deny", "") for v in rules.values()):
            bad("An agent's own rules can only be ask or never.")
        rules = {k: v for k, v in rules.items() if v}
        return Member(
            id=existing.id if existing else make_id(str(payload.get("id") or name), {m.id for m in team.members}),
            name=name,
            job=str(payload.get("description", payload.get("job", existing.job if existing else ""))).strip(),
            instructions=str(payload.get("instructions", existing.instructions if existing else "")).strip(),
            reports_to=str(payload.get("reports_to", existing.reports_to if existing else CHIEF_ID)) or CHIEF_ID,
            skills=skills, freedom=freedom, active=existing.active if existing else True, model=model,
            rules=rules,
        )

    @app.post("/api/agents")
    def add_agent(payload: dict = Body(...)):
        added = {}

        def fn(team):
            m = member_from_payload(payload, None, team)
            team.upsert(m)
            added["id"] = m.id
        edit_team(fn)
        person_audit("add_agent", {"agent": added["id"]})
        return added

    @app.put("/api/agents/{aid}")
    def edit_agent(aid: str, payload: dict = Body(...)):
        row = agent_or_404(state.config(), aid)
        if row["kind"] != "member":
            bad("This agent can't be edited here.")

        def fn(team):
            team.upsert(member_from_payload(payload, team.get(aid), team))
        edit_team(fn)
        person_audit("edit_agent", {"agent": row["name"]})
        return {"id": aid}

    @app.delete("/api/agents/{aid}")
    def remove_agent(aid: str):
        row = agent_or_404(state.config(), aid)
        if row["kind"] != "member":
            bad("This agent can't be removed, only paused.")
        edit_team(lambda team: team.remove(aid))
        person_audit("remove_agent", {"agent": row["name"]})
        return {"ok": True}

    @app.post("/api/agents/{aid}/jobs")
    def give_job(aid: str, payload: dict = Body(...)):
        row = agent_or_404(state.config(), aid)
        text = str(payload.get("text", "")).strip()
        if row["kind"] == "briefing":
            return {"job": run_brief()}
        if not text and not payload.get("task_id"):
            bad("Say what the job is.")
        member = None if row["kind"] == "chief" else aid
        try:
            state.check_not_paused(member)
        except RuntimeError as e:
            bad(str(e), 409)
        require_task(payload.get("task_id"))
        s = state.sessions.create(agent=member)
        task = attach_task(payload.get("task_id"), member, s["id"])
        state.sessions.send(s["id"], text, task)
        return {"session_id": s["id"]}

    @app.post("/api/agents/request")
    def request_agent(payload: dict = Body(...)):
        role = str(payload.get("role", "")).strip()
        if not role:
            bad("Describe the role you need.")
        cfg = state.config()
        tools = [{"name": t.name, "what": t.description.split(".")[0]} for t in registry().tools()]
        existing = [{"id": m.id, "name": m.name, "job": m.job, "reports_to": m.reports_to} for m in cfg.team().members]
        ids = {x["id"] for x in existing}
        # Choices the person made up front; left empty, Gabe decides.
        want_manager = str(payload.get("reports_to") or "").strip() or None
        if want_manager is not None and want_manager not in ids | {CHIEF_ID}:
            bad("Pick someone on the team to report to.")
        want_model = payload.get("model") or None
        if want_model is not None and want_model not in MODEL_TIERS:
            bad("Unknown model.")
        freedom = payload.get("freedom") or DEFAULT_FREEDOM
        if freedom not in FREEDOM_LEVELS:
            bad("Unknown freedom level.")
        fixed = []
        if want_manager:
            fixed.append(f"It reports to '{want_manager}' (already decided).")
        if want_model:
            fixed.append(f"It runs on {want_model} (already decided).")

        def go():
            prompt = (
                "A person wants a new AI assistant on the team. Design it.\n"
                f"Role they asked for: {role}\n"
                f"Current team (reports_to 'chief' means it reports to you): {json.dumps(existing)}\n"
                f"Actions available (pick only what the role needs): {json.dumps(tools)}\n"
                + "".join(f"{line}\n" for line in fixed) +
                "Reply with ONLY a JSON object: {\"name\": short display name, \"description\": one line, "
                "\"instructions\": 3-6 plain sentences on how it works, \"tools\": [action names], "
                "\"reports_to\": \"chief\" or the id of the team member it should report to, "
                "\"model\": \"default\" to pick a model for each job (best for most roles), or fix one when every "
                "job needs the same: \"haiku\", \"sonnet\" for judgement or careful writing, \"opus\" only for "
                "high-priority, genuinely difficult work}."
            )
            text = build_briefer(cfg).send(prompt)
            m = re.search(r"\{.*\}", text, re.S)
            if not m:
                raise RuntimeError(f"{cfg.assistant_name} didn't come back with a proposal. Try describing the role differently.")
            p = json.loads(m.group(0))
            known = set(team_skills(state.config()))
            reports_to = want_manager or str(p.get("reports_to") or CHIEF_ID)
            model = want_model or (p.get("model") if p.get("model") in MODEL_TIERS else None)
            return {"role": role, "name": str(p.get("name", "")).strip(), "description": str(p.get("description", "")),
                    "instructions": str(p.get("instructions", "")),
                    "tools": [t for t in p.get("tools") or [] if t in known],
                    "reports_to": reports_to if reports_to in ids else CHIEF_ID, "freedom": freedom,
                    "model": model}

        return state.start_job("agent_request", go, label="New agent design")

    @app.post("/api/agents/request/dismiss")
    def dismiss_request():
        state.jobs.pop("agent_request", None)
        return {"ok": True}

    # -- front end -------------------------------------------------------------

    if (STATIC / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        f = STATIC / path
        if path and f.is_file() and STATIC in f.resolve().parents:
            return FileResponse(f)
        index = STATIC / "index.html"
        if index.exists():
            return FileResponse(index)
        return HTMLResponse(
            "<h1>The Gabe web app hasn't been built yet</h1>"
            "<p>Run <code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>, then restart <code>gabe web</code>.</p>",
            status_code=503,
        )

    return app


class _NoProvider:
    """Stand-in provider for building a registry without touching a model."""

    def start(self, system, tools):  # pragma: no cover - never called
        raise RuntimeError("not for running")
