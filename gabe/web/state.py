"""Server-side state for the web app: chat sessions, the approval queue, background
jobs and config editing. Everything is kept in JSON files under `data/web/` so a
single-process deployment needs nothing else.

Approvals: a chat run executes on a worker thread. When the policy says `ask`, the
web approver records a pending approval and blocks that thread until a person decides
in the app (approve, edit then approve, or reject with a note). Approvals still waiting
when the server stops are kept: the chat they came from is resumed on the next start, and
when it asks for the same action again it picks up the waiting approval (or the decision a
person made in the meantime). Anything the resumed run no longer needs is expired.
"""

from __future__ import annotations

import json
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

import logging

from gabe.agent import Agent, Unfinished
from gabe.app import build_gabe
from gabe.audit import AuditLog
from gabe.config import Config, load_config
from gabe.integrations._store import JsonStore
from gabe.policy import Declined
from gabe import schedules
from gabe.schedules import is_quiet
from gabe.tools.registry import Tool, validate_input


log = logging.getLogger(__name__)

FIX_PROMPT = """A job failed and needs fixing.
Job: {job}
Given to: {who}
What was asked:
{request}
What went wrong: {error}
{steps}
Work out why it failed, then fix it: retry it through your team (clearer instructions, a
stronger model, or someone else) or do it yourself. If only a person can fix it (a missing
connection, a permission, a decision), use ask_user to tell them exactly what to do. Finish
with what went wrong and whether the job is now done."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:10]


MODEL_UNREACHABLE = ("AuthenticationError", "APIConnectionError", "ConnectError", "ConnectTimeout", "RateLimitError")


def gabe_can_fix(e: BaseException) -> bool:
    """False when Gabe itself can't run (no key, no connection, rate limited), so asking it to fix
    the failure would only fail again."""
    name = type(e).__name__
    return name not in MODEL_UNREACHABLE and "api_key" not in str(e).lower() and "auth" not in name.lower()


def friendly_error(e: BaseException) -> str:
    """Turn an exception into something a non-technical person can act on."""
    name = type(e).__name__
    text = str(e)
    if isinstance(e, Unfinished):
        return text + (f"\n\nWhat it had so far:\n{e.partial}" if e.partial else "")
    if name == "AuthenticationError" or "api_key" in text.lower() or "auth" in name.lower():
        return (
            "Gabe couldn't sign in to its AI model. The API key is missing or wrong: "
            "check it in Settings → Advanced."
        )
    if name in ("APIConnectionError", "ConnectError", "ConnectTimeout"):
        return "Gabe couldn't reach its AI model. Check the internet connection, then try again."
    status = getattr(getattr(e, "response", None), "status_code", None)
    if name == "HTTPStatusError" and status in (401, 403):  # an OpenAI-compatible provider
        host = getattr(getattr(e, "request", None), "url", None)
        return (f"Gabe couldn't sign in to {getattr(host, 'host', None) or 'an AI provider'}. Its API key is "
                "missing or wrong: check it in Settings → Advanced.")
    if name == "HTTPStatusError" and status == 429:
        return "An AI provider Gabe uses is busy right now (rate limit). Wait a minute and try again."
    if name == "RateLimitError":
        return "Gabe's AI model is busy right now (rate limit). Wait a minute and try again."
    if "invalid_grant" in text or "Token has been expired" in text:
        return "The Google sign-in has expired. Sign in with Google again in Settings → Connections, then try again."
    return f"Something went wrong: {text or name}"


# ---------------------------------------------------------------------------
# Approvals


class ApprovalQueue:
    def __init__(self, path: Path) -> None:
        self.store = JsonStore(path, {"approvals": []})
        self._events: dict[str, threading.Event] = {}
        self._guard = threading.Lock()
        # Pending approvals from a chat are carried over: that chat is resumed on start and asks
        # again (see claim). Anything else still pending belonged to a run that died.
        def carry(d):
            for a in d["approvals"]:
                a.pop("carried", None)
                if a["status"] != "pending":
                    continue
                if a.get("session_id"):
                    a["carried"] = True
                else:
                    a["status"] = "expired"
                    a["decided"] = now()
                    a["note"] = "The app closed before this was answered."
        self.store.update(carry)

    def all(self) -> list[dict[str, Any]]:
        return sorted(self.store.load()["approvals"], key=lambda a: a["created"], reverse=True)

    def get(self, approval_id: str) -> dict[str, Any] | None:
        return next((a for a in self.store.load()["approvals"] if a["id"] == approval_id), None)

    def pending_count(self) -> int:
        return sum(1 for a in self.store.load()["approvals"] if a["status"] == "pending")

    def create(self, **fields: Any) -> dict[str, Any]:
        claimed = self._claim(fields) if fields.get("session_id") else None
        if claimed:
            return claimed
        rec = {"id": new_id(), "kind": "approval", "status": "pending", "created": now(), "decided": None,
               "note": "", "edited": False, **fields}
        with self._guard:
            self._events[rec["id"]] = threading.Event()
        self.store.update(lambda d: d["approvals"].append(rec))
        return rec

    def _claim(self, fields: dict[str, Any]) -> dict[str, Any] | None:
        """A resumed chat asking for something it was already waiting on before the restart
        gets that approval back, decided or not, instead of a new one."""
        kind = fields.get("kind", "approval")

        def upd(d):
            for a in d["approvals"]:
                if (a.get("carried") and a.get("session_id") == fields["session_id"]
                        and a.get("kind", "approval") == kind and a.get("tool") == fields.get("tool")):
                    a.pop("carried")
                    a["message_id"] = fields.get("message_id", a.get("message_id"))
                    if a["status"] == "pending" and kind == "approval":
                        a["args"] = fields.get("args", a["args"])
                    return dict(a)
            return None

        with self._guard:
            rec = self.store.update(upd)
            if rec:
                ev = self._events[rec["id"]] = threading.Event()
                if rec["status"] != "pending":
                    ev.set()
        return rec

    def release(self, session_id: str) -> None:
        """A resumed chat finished without asking again: what it was waiting on isn't needed."""
        def upd(d):
            for a in d["approvals"]:
                if a.get("carried") and a.get("session_id") == session_id:
                    a.pop("carried")
                    if a["status"] == "pending":
                        a.update(status="expired", decided=now(),
                                 note="Gabe didn't need this after the app restarted.")
        self.store.update(upd)

    def wait(self, approval_id: str) -> dict[str, Any]:
        ev = self._events[approval_id]
        ev.wait()
        with self._guard:
            self._events.pop(approval_id, None)
        return self.get(approval_id) or {"status": "rejected"}

    def is_live(self, approval_id: str) -> bool:
        """True while a run is waiting on it, or will pick it up once its chat is resumed."""
        with self._guard:
            if approval_id in self._events:
                return True
        rec = self.get(approval_id)
        return bool(rec and rec.get("carried"))

    def answer(self, approval_id: str, text: str, by: str) -> dict:
        """Answer a question from Gabe or a bot; the waiting run carries on with it."""
        def upd(d):
            for a in d["approvals"]:
                if a["id"] == approval_id:
                    if a["status"] != "pending":
                        raise ValueError("This question has already been answered.")
                    a.update(status="answered", answer=text, decided=now(), decided_by=by)
                    return a
            raise KeyError(approval_id)

        rec = self.store.update(upd)
        with self._guard:
            ev = self._events.get(approval_id)
        if ev:
            ev.set()
        return rec

    def decide(self, approval_id: str, approve: bool, args: dict | None, note: str, by: str) -> dict:
        def upd(d):
            for a in d["approvals"]:
                if a["id"] == approval_id:
                    if a["status"] != "pending":
                        raise ValueError("This request has already been decided.")
                    a["status"] = "approved" if approve else "rejected"
                    a["decided"] = now()
                    a["note"] = note
                    a["decided_by"] = by
                    if approve and args is not None and args != a["args"]:
                        a["original_args"] = a["args"]
                        a["args"] = args
                        a["edited"] = True
                    return a
            raise KeyError(approval_id)

        rec = self.store.update(upd)
        with self._guard:
            ev = self._events.get(approval_id)
        if ev:
            ev.set()
        return rec


# ---------------------------------------------------------------------------
# Chat sessions


@dataclass
class _Live:
    agent: Agent
    message_id: str = ""
    last_thought: str = ""
    asking_agent: str = ""
    running: bool = False
    fresh: bool = True  # no message sent yet: its first one carries a recap of the chat so far
    lock: threading.Lock = field(default_factory=threading.Lock)


class Sessions:
    def __init__(self, root: Path, app: "WebState") -> None:
        self.root = root
        self.app = app
        root.mkdir(parents=True, exist_ok=True)
        self._live: dict[str, _Live] = {}
        self._guard = threading.Lock()
        # Replies cut off by a restart or crash are picked up again by resume_interrupted().
        self.interrupted: list[tuple[str, str]] = []  # (session id, reply message id)
        for p in root.glob("*.json"):
            store = JsonStore(p, {})

            def fix(s, sid=p.stem):
                for m in s.get("messages", []):
                    if m.get("status") in ("working", "waiting", "interrupted"):
                        m["status"] = "interrupted"
                        self.interrupted.append((sid, m["id"]))
                s["status"] = "idle"

            store.update(fix)

    def _store(self, sid: str) -> JsonStore:
        return JsonStore(self.root / f"{sid}.json", {})

    def list(self) -> list[dict[str, Any]]:
        out = []
        for p in self.root.glob("*.json"):
            s = JsonStore(p, {}).load()
            if not s:
                continue
            last = s["messages"][-1] if s.get("messages") else None
            out.append({
                "id": s["id"], "title": s["title"], "agent": s.get("agent"), "created": s["created"], "updated": s["updated"],
                "status": s.get("status", "idle"), "count": len(s.get("messages", [])),
                "preview": (last or {}).get("text", "")[:140],
            })
        return sorted(out, key=lambda s: s["updated"], reverse=True)

    def get(self, sid: str) -> dict[str, Any] | None:
        p = self.root / f"{sid}.json"
        if not p.exists():
            return None
        return self._store(sid).load()

    def create(self, title: str = "New conversation", agent: str | None = None) -> dict[str, Any]:
        s = {"id": new_id(), "title": title, "created": now(), "updated": now(),
             "status": "idle", "messages": [], "agent": agent}
        self._store(s["id"]).save(s)
        return s

    def rename(self, sid: str, title: str) -> None:
        self._store(sid).update(lambda s: s.update(title=title.strip() or s["title"]))

    def delete(self, sid: str) -> None:
        live = self._live.get(sid)
        if live and live.running:
            raise RuntimeError("Gabe is still working in this conversation.")
        (self.root / f"{sid}.json").unlink(missing_ok=True)
        with self._guard:
            self._live.pop(sid, None)

    def _patch_message(self, sid: str, mid: str, fn: Callable[[dict], None]) -> None:
        def upd(s):
            for m in s["messages"]:
                if m["id"] == mid:
                    fn(m)
            s["updated"] = now()
        self._store(sid).update(upd)

    def _live_for(self, sid: str) -> _Live:
        with self._guard:
            if sid in self._live:
                return self._live[sid]
            cfg = self.app.config()
            member = self._store(sid).load().get("agent")  # a team member's id, or None for Gabe
            holder: dict[str, _Live] = {}

            def on_event(kind: str, data: dict[str, Any]) -> None:
                live = holder["live"]
                self.app.track(kind, data, sid)
                if kind == "failed":
                    self.app.notify("failed", f"{data.get('agent')} couldn't finish",
                                    f"{data.get('error', '')} {data.get('by', 'Its manager')} is looking into it.",
                                    sid, data.get("agent"))
                elif kind == "approval_needed":
                    live.asking_agent = data.get("agent", "")
                elif kind == "step":
                    self.app.record_usage(data.get("usage") or {})
                elif kind == "thought":
                    live.last_thought = data.get("text", "").strip()
                    self._patch_message(sid, live.message_id, lambda m: m["activity"].append(
                        {"kind": "thought", "agent": data.get("agent"), "text": live.last_thought, "ts": now()}))
                elif kind == "tool":
                    self._patch_message(sid, live.message_id, lambda m: m["activity"].append(
                        {"kind": "tool", "agent": data.get("agent"), "tool": data.get("tool"),
                         "input": data.get("input"), "outcome": data.get("outcome"), "ts": now()}))

            def approver(tool: Tool, args: dict[str, Any]):
                live = holder["live"]
                if self.app.standing(live.asking_agent or cfg.assistant_name, tool.name, args):
                    return True  # a person said "stop asking for these"
                session = self._store(sid).load()
                rec = self.app.approvals.create(
                    session_id=sid, message_id=live.message_id, session_title=session.get("title", ""),
                    agent=live.asking_agent or cfg.assistant_name,
                    tool=tool.name, risk=tool.risk.value, integration=tool.integration,
                    description=tool.description, args=dict(args), reason=live.last_thought,
                )

                def waiting(m):
                    m["status"] = "waiting"
                    m["activity"].append({"kind": "approval", "approval_id": rec["id"], "tool": tool.name, "ts": now()})
                self._patch_message(sid, live.message_id, waiting)
                self.app.session_event(sid, "approval", {"message_id": live.message_id, "approval_id": rec["id"]})
                decided = self.app.approvals.wait(rec["id"])
                self._patch_message(sid, live.message_id, lambda m: m.update(status="working"))
                if decided.get("status") == "approved":
                    args.clear()
                    args.update(decided["args"])
                    return True
                return Declined(decided.get("note", ""))

            def asker(agent_name: str, question: str, choices: list) -> str:
                """A question from Gabe or a bot: queued with the approvals, waits for an answer."""
                live = holder["live"]
                session = self._store(sid).load()
                rec = self.app.approvals.create(
                    kind="question", session_id=sid, message_id=live.message_id,
                    session_title=session.get("title", ""), agent=agent_name, tool="ask_user",
                    risk="read", integration="people", description="",
                    args={"question": question, "choices": choices}, reason="",
                )

                def waiting(m):
                    m["status"] = "waiting"
                    m["activity"].append({"kind": "approval", "approval_id": rec["id"], "tool": "ask_user", "ts": now()})
                self._patch_message(sid, live.message_id, waiting)
                self.app.session_event(sid, "question", {"message_id": live.message_id, "approval_id": rec["id"]})
                answered = self.app.approvals.wait(rec["id"])
                self._patch_message(sid, live.message_id, lambda m: m.update(status="working"))
                if answered.get("status") == "answered":
                    return answered.get("answer", "")
                return "The user didn't answer. Make a reasonable assumption, say what you assumed, and carry on."

            agent = build_gabe(cfg, approver=approver, on_event=on_event, member=member, asker=asker, scheduling=True)
            live = _Live(agent=agent)
            holder["live"] = live
            self._live[sid] = live
            return live

    def send(self, sid: str, text: str, task: dict[str, Any] | None = None, auto: bool = False,
             prompt: str | None = None) -> dict[str, Any]:
        """Give the agent a message. With `task` (a task-list entry), the agent gets its details
        and is asked to keep it up to date; the task records who is working on it. `prompt`
        replaces what the agent is sent (the chat still shows `text`)."""
        text = text.strip()
        if not text and task:
            text = "Please work on this task."
        if not text:
            raise ValueError("Type a message first.")
        self.app.check_not_paused(self._store(sid).load().get("agent"))
        live = self._live_for(sid)
        with live.lock:
            if live.running:
                raise RuntimeError("Gabe is still working on your last message.")
            live.running = True
        user_msg = {"id": new_id(), "role": "user", "text": text, "ts": now(), "status": "done", "activity": []}
        if auto:
            user_msg["auto"] = True  # written by Gabe (e.g. a failure to fix), not typed by a person
        prompt = prompt or text
        if task:
            user_msg["task"] = {"id": task["id"], "title": task["title"]}
            prompt = f"{text}\n\n{task_brief(task)}"
        reply = {"id": new_id(), "role": "assistant", "text": "", "ts": now(), "status": "working", "activity": [],
                 "prompt": prompt}  # kept so the work can be picked up again after a restart

        def add(s):
            if not s["messages"] and s["title"] == "New conversation":
                label = task["title"] if task and text == "Please work on this task." else text
                s["title"] = label[:60] + ("…" if len(label) > 60 else "")
            s["messages"] += [user_msg, reply]
            s["status"] = "running"
            s["updated"] = now()
        self._store(sid).update(add)
        self._run(sid, live, reply["id"], prompt)
        return reply

    def _run(self, sid: str, live: "_Live", reply_id: str, prompt: str) -> None:
        """Run the agent on `prompt` in the background, filling in reply `reply_id`."""
        live.message_id = reply_id
        live.last_thought = ""
        root = live.agent.name
        if live.fresh:
            live.fresh = False
            prompt = chat_recap(self._store(sid).load(), reply_id, root) + prompt
        self.app.track("start", {"agent": root}, sid)

        def run():
            error: BaseException | None = None
            try:
                answer = live.agent.send(prompt)
                patch = {"text": answer, "status": "done"}
            except Exception as e:  # shown in the chat, not raised
                error = e
                patch = {"text": friendly_error(e), "status": "error"}
            self._patch_message(sid, reply_id, lambda m: m.update(patch, ts=now()))
            self._store(sid).update(lambda s: s.update(status="idle"))
            self.app.approvals.release(sid)
            live.running = False
            self.app.track("end", {"agent": root}, sid)
            self.app.session_event(sid, "reply", {"message_id": reply_id, **patch})
            try:
                self._announce(sid, root, prompt, reply_id, error)
            except Exception:  # an announcement must never break the run
                log.exception("couldn't announce the outcome of %s", sid)

        threading.Thread(target=run, daemon=True, name=f"chat-{sid}").start()

    MAX_RESUMES = 2  # a job that keeps taking the app down is stopped, not retried forever

    def resume_interrupted(self) -> list[dict[str, Any]]:
        """Pick up every reply that a restart or crash cut off. The agent gets the original
        request plus the steps already done, so finished work (a sent email) isn't repeated."""
        picked = []
        for sid, mid in self.interrupted:
            s = self._store(sid).load()
            msgs = s.get("messages", [])
            idx = next((i for i, m in enumerate(msgs) if m["id"] == mid), None)
            if idx is None or msgs[idx].get("status") != "interrupted":
                continue
            reply = msgs[idx]
            prompt = reply.get("prompt") or next(
                (m["text"] for m in reversed(msgs[:idx]) if m["role"] == "user"), "")
            attempts = reply.get("resumes", 0) + 1

            def stop(text: str, m_id=mid, sid=sid):
                self._patch_message(sid, m_id, lambda m: m.update(status="error", text=text, ts=now()))
                self.app.approvals.release(sid)

            if not prompt:
                stop("This reply was cut off when the Gabe app closed. Send your message again to continue.")
                continue
            if attempts > self.MAX_RESUMES:
                stop("This job was cut off by the app closing several times in a row, so Gabe stopped "
                     "retrying it. Check what was done above, then send your message again if needed.")
                continue
            try:
                self.app.check_not_paused(s.get("agent"))
            except RuntimeError as e:
                stop(f"This job was cut off when the Gabe app closed and wasn't restarted: {e}")
                continue
            live = self._live_for(sid)
            with live.lock:
                if live.running:
                    continue
                live.running = True

            def mark(m, n=attempts):
                m.update(status="working", resumes=n)
                m["activity"].append({"kind": "resumed", "ts": now()})
            self._patch_message(sid, mid, mark)
            self._store(sid).update(lambda x: x.update(status="running"))
            self._run(sid, live, mid, prompt + resume_note(reply.get("activity", [])))
            picked.append({"session_id": sid, "title": s.get("title", ""), "agent": s.get("agent")})
        self.interrupted = []
        return picked

    def _announce(self, sid: str, who: str, request: str, message_id: str, error: BaseException | None) -> None:
        """Every run ends in a notice: done, or failed (and, when it can, Gabe sets about fixing it)."""
        s = self._store(sid).load()
        title = s.get("title", "")
        replies = [m for m in s.get("messages", []) if m["role"] == "assistant"]
        if s.get("schedule_id"):
            # A recurring job: quiet when there's nothing to report, and a job that keeps
            # failing is reported (and handed to Gabe) once, not on every run.
            msg = next((m for m in replies if m["id"] == message_id), {})
            if error is None:
                if not is_quiet(msg.get("text", "")):
                    self.app.notify("done", title, msg.get("text", "").strip().split("\n")[0], sid, who)
                return
            if len(replies) > 1 and replies[-2].get("status") == "error":
                return
        if error is None:
            self.app.notify("done", f"{who} finished", title, sid, who)
            return
        fix = None
        if not s.get("fix_of") and gabe_can_fix(error):
            msg = next((m for m in s.get("messages", []) if m["id"] == message_id), {})
            steps = [f"- {a.get('agent', who)}: {a['tool']} ({a.get('outcome', '')})"
                     for a in msg.get("activity", []) if a.get("kind") == "tool"][-8:]
            fix = self.start_fix(title, who, request, friendly_error(error), steps, failed_sid=sid)
            if fix:
                self._patch_message(sid, message_id, lambda m: m.update(fix_session=fix))
        heading = f"Gabe couldn't fix {title}" if s.get("fix_of") else f"{who} couldn't finish"
        body = str(error) or type(error).__name__
        self.app.notify("failed", heading, body + (" Gabe is looking into it." if fix else ""), fix or sid, who)

    def start_fix(self, job: str, who: str, request: str, error: str, steps: list[str] | None = None,
                  failed_sid: str | None = None) -> str | None:
        """Hand a failed job to Gabe in a new conversation. Returns its id, or None when Gabe
        can't take it (paused)."""
        if self.app.config().paused:
            return None
        s = self.create(title=f"Fixing: {job}"[:60])
        self._store(s["id"]).update(lambda d: d.update(fix_of=failed_sid or job))
        prompt = FIX_PROMPT.format(job=job, who=who, request=request.strip() or "(no details)", error=error,
                                   steps=("Last steps before it failed:\n" + "\n".join(steps) + "\n") if steps else "")
        self.send(s["id"], prompt, auto=True)
        return s["id"]

    def busy(self) -> bool:
        """Some conversation is mid-reply."""
        with self._guard:
            return any(v.running for v in self._live.values())

    def reset_idle(self) -> None:
        """Drop every idle conversation's agent so the next message rebuilds it (e.g. new API key)."""
        with self._guard:
            for sid in [k for k, v in self._live.items() if not v.running]:
                self._live.pop(sid)

    def forget(self, sid: str) -> None:
        """Start Gabe's working memory of this conversation afresh (history stays on screen)."""
        with self._guard:
            live = self._live.get(sid)
            if live and live.running:
                raise RuntimeError("Gabe is still working in this conversation.")
            self._live.pop(sid, None)

            def mark(s):
                msgs = s.get("messages", [])
                if msgs:
                    s["memory_after"] = msgs[-1]["id"]  # the recap starts after this message
            self._store(sid).update(mark)


# ---------------------------------------------------------------------------
# Config editing


def _str_presenter(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(str, _str_presenter)


class WebState:
    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path.resolve()
        self._cfg_lock = threading.Lock()
        cfg = self.config()
        self.web_dir = cfg.data_dir / "web"
        self.web_dir.mkdir(parents=True, exist_ok=True)
        self.approvals = ApprovalQueue(self.web_dir / "approvals.json")
        self.sessions = Sessions(self.web_dir / "sessions", self)
        self.usage = JsonStore(self.web_dir / "usage.json", {"days": {}})
        self.notices = JsonStore(self.web_dir / "notices.json", {"notices": []})
        self.resumed: list[dict[str, Any]] = []  # interrupted work picked up on this start
        self.jobs: dict[str, dict[str, Any]] = {}
        self.jobs_lock = threading.Lock()
        self._slack_pending: dict[str, str] = {}  # schedule id -> why, for a run a busy job missed
        self._meeting_pending: list[tuple[str, str]] = []  # (schedule id, why) a busy job missed
        self._meetings_checked: datetime | None = None
        # Live view of who is doing what: agent log name -> {"working": n, "now": {...}, "session": id}
        self.live: dict[str, dict[str, Any]] = {}
        self.live_lock = threading.Lock()
        # Called as (session id, kind, data) when a reply finishes ("reply") or starts waiting on a
        # person ("approval", "question"). Slack chat uses it to post back where it was asked.
        self.session_hooks: list[Callable[[str, str, dict[str, Any]], None]] = []

    def session_event(self, sid: str, kind: str, data: dict[str, Any]) -> None:
        for hook in list(self.session_hooks):
            try:
                hook(sid, kind, data)
            except Exception:  # a listener must never break a run
                log.exception("session hook failed on %s %s", kind, sid)

    def track(self, kind: str, data: dict[str, Any], sid: str | None = None) -> None:
        """Keep a small live picture of each agent from the agent loop's events.
        Agents are keyed by the name they log under (Gabe, a team member's name)."""
        name = data.get("to_name") if kind == "delegate" else data.get("agent")
        if not name:
            return
        with self.live_lock:
            a = self.live.setdefault(name, {"working": 0, "now": None, "session": None, "from": None})
            if kind in ("start", "delegate"):
                a["working"] += 1
                a["session"] = sid
                a["from"] = data.get("agent") if kind == "delegate" else "you"
                a["now"] = {"text": data.get("task", ""), "ts": now(), "kind": "task"} if kind == "delegate" else None
            elif kind in ("end", "report", "failed"):
                a["working"] = max(0, a["working"] - 1)
                if not a["working"]:
                    a["now"] = None
                    a["from"] = None
            elif kind == "tool":
                a["now"] = {"tool": data.get("tool"), "input": data.get("input"), "outcome": data.get("outcome"), "ts": now(), "kind": "tool"}
            elif kind == "thought":
                a["now"] = {"text": data.get("text", ""), "ts": now(), "kind": "thought"}

    def notify(self, kind: str, title: str, body: str = "", session_id: str | None = None,
               agent: str | None = None) -> dict[str, Any]:
        """Record that a job finished ("done") or failed ("failed"). The app shows each one once,
        and the desktop app sends a system notification for it."""
        rec = {"id": new_id(), "kind": kind, "title": title, "body": body.strip()[:400],
               "session_id": session_id, "agent": agent, "ts": now()}
        self.notices.update(lambda d: d.__setitem__("notices", (d.get("notices", []) + [rec])[-200:]))
        (log.warning if kind == "failed" else log.info)("%s: %s. %s", kind, title, rec["body"])
        return rec

    def job_failed(self, label: str, error: BaseException, request: str, fixable: bool = True) -> None:
        """A job outside any conversation (the daily brief, inbox sorting) failed."""
        text = friendly_error(error)
        fix = None
        if fixable and gabe_can_fix(error):
            try:
                fix = self.sessions.start_fix(label, self.config().assistant_name, request, text)
            except Exception:
                log.exception("couldn't hand %s to Gabe", label)
        self.notify("failed", f"{label} failed", text + (" Gabe is looking into it." if fix else ""), fix)

    def live_view(self) -> dict[str, dict[str, Any]]:
        with self.live_lock:
            return json_copy(self.live)

    def check_not_paused(self, member: str | None) -> None:
        cfg = self.config()
        if member is None:
            if cfg.paused:
                raise RuntimeError(f"{cfg.assistant_name} is paused. Resume it on the Agents page first.")
            return
        team = cfg.team()
        m = team.get(member)
        if m is None:
            raise RuntimeError("That agent doesn't exist any more.")
        if not team.is_working(member):
            who = m.name if not m.active else next(x.name for x in team.chain(member) if not x.active)
            raise RuntimeError(f"{who} is paused. Resume it first.")


    def standing(self, agent: str, tool: str, args: dict[str, Any]) -> dict[str, Any] | None:
        from gabe.policy import standing_match
        return standing_match((self.config().policy or {}).get("exceptions") or [], agent, tool, args)

    def config(self) -> Config:
        return load_config(self.config_path)

    def audit(self) -> AuditLog:
        return AuditLog(self.config().data_dir / "audit.jsonl")

    def raw_config(self) -> dict[str, Any]:
        return yaml.safe_load(self.config_path.read_text()) or {}

    def edit_config(self, fn: Callable[[dict[str, Any]], None]) -> None:
        """Apply fn to the raw YAML and write it back. The first edit keeps a backup."""
        with self._cfg_lock:
            raw = self.raw_config()
            backup = self.config_path.with_name(self.config_path.name + ".bak")
            if not backup.exists():
                shutil.copy2(self.config_path, backup)
            fn(raw)
            text = yaml.dump(raw, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)
            header = "# Gabe company configuration. Edited by the Gabe web app; the original is in gabe.yaml.bak.\n"
            self.config_path.write_text(header + text)
            load_config(self.config_path)  # fail loudly here rather than on the next run

    def record_usage(self, usage: dict[str, Any]) -> None:
        if not usage:
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        inp = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
        out = usage.get("output_tokens") or usage.get("completion_tokens") or 0
        cached = usage.get("cache_read_input_tokens") or 0

        def upd(d):
            t = d["days"].setdefault(day, {"input": 0, "output": 0, "cached": 0, "steps": 0})
            t["input"] += inp
            t["output"] += out
            t["cached"] += cached
            t["steps"] += 1
        self.usage.update(upd)

    # Background jobs (briefing, inbox sorting, Gmail sign-in): one of each at a time.
    def start_job(self, name: str, fn: Callable[[], Any], label: str | None = None, request: str = "",
                  fixable: bool = False) -> dict[str, Any]:
        """Run `fn` in the background. With `label`, its outcome is announced; with `fixable`,
        Gabe is asked to fix a failure (`request` says what the job was)."""
        with self.jobs_lock:
            job = self.jobs.get(name)
            if job and job["status"] == "running":
                return job
            job = {"name": name, "status": "running", "started": now(), "finished": None,
                   "error": None, "result": None}
            self.jobs[name] = job

        def run():
            try:
                job["result"] = fn()
                job["status"] = "done"
                if label:
                    self.notify("done", f"{label} finished")
            except Exception as e:
                job["error"] = friendly_error(e)
                job["status"] = "error"
                if label:
                    self.job_failed(label, e, request, fixable)
                else:
                    log.warning("job %s failed: %s", name, e)
            job["finished"] = now()

        threading.Thread(target=run, daemon=True, name=f"job-{name}").start()
        return job

    def job(self, name: str) -> dict[str, Any] | None:
        return self.jobs.get(name)

    # Recurring jobs (gabe/schedules.py). Each has its own conversation; every run starts
    # with a fresh memory and the conversation keeps only the latest runs.
    KEEP_RUNS = 50

    def run_due_schedules(self, at: datetime | None = None) -> list[str]:
        """Start every recurring job that is due. Returns the ids started. A job still busy
        with its last run (say, waiting on an approval) skips this one."""
        cfg = self.config()
        started = []
        if self._slack_pending and not cfg.paused:
            pending, self._slack_pending = self._slack_pending, {}
            self._run_slack_jobs(cfg, pending)
        if not cfg.paused:
            try:
                started += self.run_after_meetings(cfg, at)
            except Exception as e:  # e.g. the calendar is signed out: tried again in a few minutes
                log.warning("checking for meetings that ended failed: %s", e or type(e).__name__)
        for s in schedules.claim_due(cfg, at):
            if cfg.paused:
                schedules.record_run(cfg, s["id"], None, ran=False)
                continue
            try:
                started.append(self.run_schedule(s))
            except Exception as e:
                log.warning("recurring job %s (%s) didn't start: %s", s["name"], s["id"], e)
                schedules.record_run(cfg, s["id"], None, ran=False)
        return [x for x in started if x]

    def run_on_slack_message(self, messages: list[dict[str, Any]]) -> list[str]:
        """New Slack messages from other people: run every job set to run on one. A job still busy
        runs again once it's free (the recurring-jobs check retries it)."""
        cfg = self.config()
        if not messages:
            return []
        first = messages[0]
        why = f"a new Slack message from {first.get('who', 'someone')} in {first.get('where', 'Slack')}"
        if len(messages) > 1:
            why = f"{len(messages)} new Slack messages ({why.removeprefix('a new Slack message ')} and more)"
        return self._run_slack_jobs(cfg, {s["id"]: f"Started by {why}." for s in schedules.on_slack(cfg)})

    def _run_slack_jobs(self, cfg: Config, why: dict[str, str]) -> list[str]:
        started = []
        for s in schedules.on_slack(cfg):
            if s["id"] not in why:
                continue
            try:
                if self.run_schedule(s, trigger=why[s["id"]]) is None:
                    self._slack_pending[s["id"]] = why[s["id"]]
                else:
                    started.append(s["id"])
            except Exception as e:
                log.warning("recurring job %s (%s) didn't start on a Slack message: %s", s["name"], s["id"], e)
        return started

    MEETINGS_EVERY = timedelta(minutes=3)

    def run_after_meetings(self, cfg: Config, at: datetime | None = None) -> list[str]:
        """Run the jobs set to run after meetings, once for each meeting that just ended. Looks at
        the calendar every few minutes, and only while such a job exists."""
        from gabe import meetings
        from gabe.integrations.calendar import calendar_spec, day_events

        subs = {s["id"]: s for s in schedules.on_meetings(cfg)}
        now = at or datetime.now(schedules.company_tz(cfg))
        started: list[str] = []
        pending, self._meeting_pending = self._meeting_pending, []
        for sid_, why in pending:
            if sid_ in subs:
                self._run_for_meeting(subs[sid_], why, started)
        if not subs or not calendar_spec(cfg):
            return started
        if at is None and self._meetings_checked and now - self._meetings_checked < self.MEETINGS_EVERY:
            return started
        self._meetings_checked = now
        events = day_events(cfg, now.date())
        if now.hour < 4:  # a late meeting from yesterday that ended after midnight's look
            events = day_events(cfg, now.date() - timedelta(days=1)) + events
        tz = schedules.company_tz(cfg)
        for e in meetings.claim_ended(cfg, now, events):
            for s in subs.values():
                if meetings.matches(s, e, tz):
                    self._run_for_meeting(s, meetings.trigger(e), started)
        return started

    def _run_for_meeting(self, s: dict[str, Any], why: str, started: list[str]) -> None:
        try:
            if self.run_schedule(s, trigger=why) is None:
                self._meeting_pending.append((s["id"], why))  # busy: runs once it's free
            else:
                started.append(s["id"])
        except Exception as e:
            log.warning("recurring job %s (%s) didn't start after a meeting: %s", s["name"], s["id"], e)

    def run_schedule(self, s: dict[str, Any], trigger: str = "") -> str | None:
        """Run one recurring job now, in its conversation. Returns the job's id, or None if
        it was skipped because its last run hasn't finished."""
        cfg = self.config()
        sid = s.get("session_id")
        member = s.get("member") or None
        existing = self.sessions.get(sid) if sid else None
        if existing is None or existing.get("agent") != member:
            sid = self.sessions.create(title=s["name"], agent=member)["id"]
            self.sessions._store(sid).update(lambda d: d.update(schedule_id=s["id"]))
        try:
            self.sessions.forget(sid)  # every run starts fresh
        except RuntimeError:
            schedules.record_run(cfg, s["id"], sid, ran=False)
            return None
        keep = self.KEEP_RUNS * 2
        self.sessions._store(sid).update(lambda d: d.update(messages=d.get("messages", [])[-keep:]))
        self.sessions.send(sid, s["instruction"], auto=True, prompt=schedules.run_prompt(s, trigger))
        schedules.record_run(cfg, s["id"], sid, ran=True)
        return s["id"]


def task_brief(task: dict[str, Any]) -> str:
    """The attached task, written out for the agent."""
    lines = [f"Attached task (id {task['id']}): {task['title']}"]
    for key, label in (("owner", "Owner"), ("due", "Due"), ("status", "Status"), ("project", "Project"), ("notes", "Notes")):
        if task.get(key):
            lines.append(f"- {label}: {str(task[key]).replace('_', ' ') if key == 'status' else task[key]}")
    lines.append(f"Keep this task up to date as you work: if you can update tasks, set its status and add "
                 f"notes with update_task (id {task['id']}); otherwise say in your reply what should change.")
    return "\n".join(lines)


def resume_note(activity: list[dict[str, Any]]) -> str:
    """What the agent already did before the app closed, so it picks up rather than repeats."""
    lines = []
    for a in activity:
        if a.get("kind") != "tool" or a.get("tool") == "ask_user":
            continue
        who = f"{a.get('agent')}: " if a.get("agent") else ""
        inp = json.dumps(a.get("input"), default=str)[:300]
        if a.get("outcome") == "ok":
            lines.append(f"- {who}done: {a.get('tool')} {inp}")
        elif a.get("outcome") == "declined_by_user":
            lines.append(f"- {who}the user said no to: {a.get('tool')} {inp}")
    done = "\n".join(lines) if lines else "- nothing recorded yet"
    return (
        "\n\n(The Gabe app closed while this was being worked on, so you're picking it back up. "
        "These steps were already done before it closed. Don't repeat them; check the current "
        f"state where it matters, then finish the job.\n{done})"
    )


RECAP_CHARS = 40_000  # most recent turns first; older ones are left out past this
RECAP_MESSAGE_CHARS = 4_000


def chat_recap(session: dict[str, Any], reply_id: str, agent: str) -> str:
    """The conversation before reply `reply_id` (and the message it answers), written out for
    an agent that is starting afresh, e.g. after the app restarted. Empty when there is none.
    Messages up to `memory_after` (set when the chat was told to start afresh) are left out."""
    msgs = session.get("messages", [])
    end = next((i for i, m in enumerate(msgs) if m["id"] == reply_id), len(msgs))
    if end and msgs[end - 1]["role"] == "user":
        end -= 1
    start = 0
    after = session.get("memory_after")
    if after:
        idx = next((i for i, m in enumerate(msgs) if m["id"] == after), None)
        start = len(msgs) if idx is None else idx + 1
    turns: list[str] = []
    used = 0
    for m in reversed(msgs[start:end]):
        text = (m.get("text") or "").strip()
        if len(text) > RECAP_MESSAGE_CHARS:
            text = text[:RECAP_MESSAGE_CHARS] + " […]"
        if m["role"] == "user":
            block = f"User: {text}"
        else:
            steps = [f"  - {a.get('agent') or agent}: {a.get('tool')} "
                     f"{json.dumps(a.get('input'), default=str)[:200]} ({a.get('outcome', '')})"
                     for a in m.get("activity", []) if a.get("kind") == "tool"]
            label = {"error": " (this reply failed)", "interrupted": " (cut off)"}.get(m.get("status"), "")
            block = f"{agent}{label}: {text or '(no reply)'}"
            if steps:
                block = f"{agent} took these steps:\n" + "\n".join(steps[-15:]) + "\n" + block
        if used + len(block) > RECAP_CHARS and turns:
            turns.append("(Earlier messages left out.)")
            break
        turns.append(block)
        used += len(block)
    if not turns:
        return ""
    return (
        "(You're picking up this conversation afresh, e.g. after the Gabe app restarted, so here "
        "is a written record of it so far. Tool results aren't included: look things up again "
        "if you need the details.)\n\n"
        + "\n\n".join(reversed(turns))
        + "\n\n---\n\nThe user's new message:\n\n"
    )


def json_copy(x):
    import json
    return json.loads(json.dumps(x, default=str))


def check_args(tool: Tool, args: dict[str, Any]) -> str | None:
    return validate_input(tool.input_schema, args)
