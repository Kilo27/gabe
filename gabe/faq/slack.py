"""The Slack front end of the FAQ bot.

Connects with Socket Mode (an outgoing websocket), so it works from a laptop or an
on-prem box with no public URL. For each message a customer posts where the bot can see
it (channels it has been added to, and direct messages):

    filter (bots, staff, channels, rate limit) -> FaqResponder -> policy -> post in thread
                                                               └ no answer -> escalate

The FAQ bot has its own Slack app, tokens and connection (SLACK_BOT_TOKEN / SLACK_APP_TOKEN). It
answers as itself, and knows nothing of the user's own Slack or of Gabe in Slack
(gabe/slack_chat.py), which is a separate app.

Posting a reply is the `reply_on_slack` action, gated by the company's approval rules like
any other: on "ask" each drafted answer waits on the Approvals screen; on "allow" it goes
straight out. Every question and what happened to it goes to data/faq/questions.jsonl.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from gabe.audit import AuditLog
from gabe.config import Config
from gabe.faq.answer import (ANSWERED, NO_FAQ, NOT_A_QUESTION, NOT_COVERED, FaqResponder, cant_answer,
                             looks_like_question)
from gabe.faq.learn import LOOKBACK, Followups, unanswered_in_thread
from gabe.faq.settings import FaqSettings, SlackSettings
from gabe.integrations._store import JsonStore
from gabe.policy import Approver, Decision, Policy, deny_all
from gabe.providers import Provider
from gabe.slack_socket import SlackBot, SocketService, ok as _ok
from gabe.tools.registry import Risk, Tool, schema
from gabe.usage import UsageLog

log = logging.getLogger("gabe.faq.slack")

BOT_NAME = "FAQ bot"

REPLY_TOOL = Tool(
    name="reply_on_slack",
    description="Post an answer from the company FAQ to a customer's question in Slack.",
    input_schema=schema({
        "channel": {"type": "string", "description": "Where the question was asked."},
        "question": {"type": "string"},
        "reply": {"type": "string", "description": "The answer that will be posted."},
    }),
    handler=lambda **_: "",  # posting is done by the bot once the policy allows it
    risk=Risk.EXTERNAL,
    integration="faq",
)

# Message subtypes that are still a person writing something.
_PERSON_SUBTYPES = {None, "thread_broadcast", "file_share"}

# The FAQ bot's own Slack app: a bot only, no user scopes.
MANIFEST = {
    "display_information": {"name": "FAQ bot", "description": "Answers questions from the company FAQ."},
    "features": {"bot_user": {"display_name": "FAQ bot", "always_online": True},
                 "app_home": {"messages_tab_enabled": True, "messages_tab_read_only_enabled": False}},
    "oauth_config": {"scopes": {"bot": [
        "app_mentions:read", "channels:history", "channels:join", "channels:read", "groups:history", "groups:read",
        "im:history", "im:read", "mpim:history", "chat:write", "users:read",
    ]}},
    "settings": {
        "event_subscriptions": {"bot_events": ["message.channels", "message.groups", "message.im", "message.mpim"]},
        "interactivity": {"is_enabled": False},
        "socket_mode_enabled": True,
        "token_rotation_enabled": False,
    },
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class QuestionLog:
    """Every customer message the bot looked at, newest last (data/faq/questions.jsonl)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def add(self, **rec: Any) -> dict[str, Any]:
        rec = {"id": uuid.uuid4().hex[:10], "ts": now(), **rec}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(rec, default=str) + "\n")
        return rec

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        lines = self.path.read_text().splitlines()[-limit:]
        out = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def find(self, question_id: str) -> dict[str, Any] | None:
        """One question by id (the newest record with it)."""
        return next((q for q in self.recent(10**9) if q.get("id") == question_id), None)


def question_log(cfg: Config) -> QuestionLog:
    return QuestionLog(cfg.data_dir / "faq" / "questions.jsonl")


_SLACK_ERRORS = {
    "not_in_channel": "The FAQ bot isn't in that channel any more.",
    "channel_not_found": "That channel doesn't exist any more.",
    "is_archived": "That channel is archived.",
    "invalid_auth": "Slack didn't accept a token.",
    "not_authed": "Slack didn't accept a token.",
    "account_inactive": "That Slack app has been removed.",
    "ratelimited": "Slack is busy. Try again in a minute.",
}


def slack_error(e: Exception) -> str:
    """A Slack API failure in plain words."""
    m = re.search(r"'error': '([a-z_]+)'", str(e))
    code = m.group(1) if m else ""
    return _SLACK_ERRORS.get(code, f"Slack said {code}." if code else "Slack didn't respond.")


class SlackFaqBot(SlackBot):
    """Handles one Slack workspace's message events. `web` is a slack_sdk WebClient (or
    anything with the same methods); `handle(event)` is called once per event."""

    def __init__(self, load_config: Callable[[], Config], web: Any, *,
                 provider_factory: Callable[[Config], Provider] | None = None,
                 approver: Approver = deny_all,
                 on_usage: Callable[[dict[str, Any]], None] | None = None) -> None:
        super().__init__(web)
        self.load_config = load_config
        self.provider_factory = provider_factory or (lambda cfg: cfg.make_provider())
        self.approver = approver
        self.on_usage = on_usage or (lambda u: None)
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._asked: dict[str, deque] = defaultdict(deque)

    # -- the pipeline -----------------------------------------------------------------

    def _first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            while len(self._seen) > 5000:
                self._seen.popitem(last=False)
            return True

    def _within_limit(self, uid: str, per_hour: int) -> bool:
        if per_hour <= 0:
            return True
        with self._lock:
            q = self._asked[uid]
            cutoff = time.time() - 3600
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= per_hour:
                return False
            q.append(time.time())
            return True

    def _thread_history(self, channel: str, thread_ts: str, ts: str, asker: str) -> tuple[list[tuple[str, str]], bool, bool]:
        """Earlier messages in a thread, whether the bot has spoken in it, and whether someone
        other than the asker and the bot has (a person on the team took over)."""
        msgs = _ok(self.web.conversations_replies(channel=channel, ts=thread_ts, limit=50)).get("messages", [])
        history, bot_in, others = [], False, False
        for m in msgs:
            if m.get("ts") == ts:
                continue
            mine = m.get("user") == self.bot_user_id or (self.bot_id and m.get("bot_id") == self.bot_id)
            if mine:
                bot_in = True
                history.append(("you", m.get("text", "")))
            elif m.get("user") == asker:
                history.append(("customer", self._strip(m.get("text", ""))))
            elif not m.get("bot_id"):
                others = True
        return history, bot_in, others

    def _dm_history(self, channel: str, ts: str) -> list[tuple[str, str]]:
        try:
            msgs = _ok(self.web.conversations_history(channel=channel, latest=ts, inclusive=False, limit=6)).get("messages", [])
        except Exception:
            return []
        out = []
        for m in reversed(msgs):
            who = "you" if m.get("user") == self.bot_user_id or m.get("bot_id") else "customer"
            out.append((who, self._strip(m.get("text", ""))))
        return out

    def _strip(self, text: str) -> str:
        return re.sub(rf"<@{re.escape(self.bot_user_id)}>\s*", "", text or "").strip() if self.bot_user_id else (text or "").strip()

    def handle(self, event: dict[str, Any]) -> str:
        """Deal with one message event. Returns what happened, for logs and tests."""
        if event.get("type") not in ("message", "app_mention"):
            return "ignored"
        if event.get("subtype") not in _PERSON_SUBTYPES or event.get("bot_id"):
            return "ignored"
        uid, channel, ts = event.get("user"), event.get("channel"), event.get("ts")
        text = event.get("text") or ""
        if not uid or not channel or not ts or uid == self.bot_user_id or not text.strip():
            return "ignored"
        if not self._first_time(f"{channel}:{ts}"):
            return "duplicate"

        cfg = self.load_config()
        settings = FaqSettings.from_config(cfg)
        if settings is None or not settings.slack.enabled:
            return "off"
        s = settings.slack
        channel_type = event.get("channel_type") or ("im" if channel.startswith("D") else "channel")
        if channel_type == "im":
            if not s.direct_messages:
                return "ignored"
        elif s.channels and channel not in {self.channel_id(c) for c in s.channels}:
            return "ignored"
        mentioned = bool(self.bot_user_id) and f"<@{self.bot_user_id}>" in text
        thread_ts = event.get("thread_ts")
        if thread_ts and thread_ts != ts and channel_type != "im" and not mentioned \
                and self._team_reply(cfg, s, uid, channel, thread_ts, ts, text):
            return "team_reply"
        if uid in s.staff:
            return "staff"
        person = self.user(uid)
        if person.get("bot"):
            return "ignored"
        if s.answer == "external" and not (person["external"] or (event.get("user_team") and event["user_team"] != self.team_id)):
            return "staff"

        question = self._strip(text)
        history: list[tuple[str, str]] = []
        if thread_ts and thread_ts != ts:
            history, bot_in, others = self._thread_history(channel, thread_ts, ts, uid)
            if not mentioned and not (s.follow_ups and bot_in and not others):
                return "ignored"  # someone else's thread, or a person has taken it over
        elif channel_type == "im":
            history = self._dm_history(channel, ts)
        reply_ts = thread_ts or (ts if channel_type != "im" else None)

        where = self.channel_name(channel, channel_type)
        qlog = question_log(cfg)
        base = {"id": uuid.uuid4().hex[:10], "channel": channel, "channel_name": where, "user": uid, "user_name": person["name"],
                "text": question, "message_ts": ts, "thread_ts": reply_ts}

        if not self._within_limit(uid, s.per_user_per_hour):
            qlog.add(**base, outcome="rate_limited")
            return "rate_limited"

        usage_log = UsageLog(cfg.data_dir / "usage.jsonl")

        def count(u: dict[str, Any]) -> None:
            usage_log.record(user=person["name"], task="faq", agent=BOT_NAME, usage=u)
            self.on_usage(u)

        responder = FaqResponder(settings, self.provider_factory(cfg), assistant=cfg.assistant_name,
                                 company=str(cfg.company.get("name", "")), on_usage=count)
        try:
            reply = responder.answer(question, history)
        except Exception as e:
            log.exception("FAQ answer failed")
            qlog.add(**base, outcome="error", error=f"{type(e).__name__}: {e}")
            return "error"

        if reply.outcome == ANSWERED:
            used = [e.question or e.answer[:80] for e in reply.used]
            return self._post(cfg, base, reply.text, qlog, ANSWERED, used=used)
        if reply.outcome == NOT_A_QUESTION and not mentioned:
            return NOT_A_QUESTION  # chatter: not logged
        asked = looks_like_question(question)
        if reply.outcome == NOT_COVERED or (asked and (reply.outcome == NO_FAQ or mentioned)):
            told_team = self._escalate(cfg, s, base)
            if not s.say_so:
                qlog.add(**base, outcome="unanswered")
                return "unanswered"
            text = s.holding_reply or reply.redirect or cant_answer(settings.where_to_look)
            if told_team and not s.holding_reply:
                text += "\n\nI've passed your question on to the team."
            return self._post(cfg, base, text, qlog, "unanswered")
        return reply.outcome

    def _post(self, cfg: Config, base: dict[str, Any], text: str, qlog: QuestionLog, outcome: str,
              used: list[str] | None = None) -> str:
        """Post a reply in the customer's thread, if the approval rules allow it. `outcome` is what
        to log once it's posted: answered, or unanswered (saying there's no answer)."""
        args = {"channel": base["channel_name"], "question": base["text"], "reply": text}
        extra = {"used": used} if used is not None else {}
        audit = AuditLog(cfg.data_dir / "audit.jsonl")
        decision = Policy.from_config(cfg.policy).decide(REPLY_TOOL)

        def record(outcome: str, error: bool = False) -> None:
            audit.record(agent=BOT_NAME, chain=BOT_NAME, tool=REPLY_TOOL.name, input=args, outcome=outcome, error=error)

        # A question with no answer stays "unanswered" in the log whatever happens to the message.
        failed = (lambda o: outcome) if outcome != ANSWERED else (lambda o: o)
        if decision is Decision.DENY:
            record("denied_by_policy", True)
            qlog.add(**base, outcome=failed("blocked"), reply=text, posted=False, **extra)
            return failed("blocked")
        if decision is Decision.ASK:
            verdict = self.approver(REPLY_TOOL, args)
            if not verdict:
                record("declined_by_user", True)
                qlog.add(**base, outcome=failed("declined"), reply=text, posted=False,
                         note=getattr(verdict, "note", ""), **extra)
                return failed("declined")
        try:
            self.web.chat_postMessage(channel=base["channel"], thread_ts=base["thread_ts"], text=args["reply"],
                                      unfurl_links=False, unfurl_media=False)
        except Exception as e:
            record("error", True)
            qlog.add(**base, outcome=failed("error"), reply=args["reply"], posted=False,
                     error=f"{type(e).__name__}: {e}", **extra)
            return failed("error")
        record("ok")
        qlog.add(**base, outcome=outcome, reply=args["reply"], posted=True, edited=args["reply"] != text, **extra)
        return outcome

    def _team_reply(self, cfg: Config, s: SlackSettings, uid: str, channel: str, thread_ts: str, ts: str,
                    text: str) -> bool:
        """Someone on the team answering in the thread of a question the bot couldn't answer. Their
        reply is noted, so the app can offer it as an FAQ entry, and the bot stays out of it.
        True when that's what this message is."""
        q = unanswered_in_thread(question_log(cfg).recent(LOOKBACK), channel, thread_ts)
        if q is None or q.get("user") == uid:
            return False  # not a thread it gave up on, or the customer following up
        person = self.user(uid)
        if person.get("bot") or (person.get("external") and uid not in s.staff):
            return False  # guests and other workspaces are customers, not the team
        Followups(cfg.data_dir).team_reply(q["id"], user=uid, user_name=person["name"], text=self._strip(text), ts=ts)
        return True

    def post_answer(self, question: dict[str, Any], text: str) -> None:
        """Post a person's answer to a logged question, in its thread (or its direct message)."""
        self.web.chat_postMessage(channel=question["channel"], thread_ts=question.get("thread_ts"), text=text,
                                  unfurl_links=False, unfurl_media=False)

    def _escalate(self, cfg: Config, s: SlackSettings, base: dict[str, Any]) -> bool:
        """No answer in the FAQ: tell the team and/or make a task. True if either happened."""
        told = False
        link = ""
        try:
            link = _ok(self.web.chat_getPermalink(channel=base["channel"], message_ts=base["message_ts"])).get("permalink", "")
        except Exception:
            pass
        quoted = "\n".join("> " + line for line in base["text"].splitlines())
        if s.notify_channel:
            where = "a direct message" if base["channel_name"] == "direct message" else f"<#{base['channel']}>"
            try:
                self.web.chat_postMessage(
                    channel=self.channel_id(s.notify_channel), unfurl_links=False,
                    text=f"Unanswered question from <@{base['user']}> in {where}:\n{quoted}" + (f"\n{link}" if link else ""))
                told = True
            except Exception as e:
                log.warning("couldn't post to %s: %s", s.notify_channel, e)
        if s.create_task:
            task = {
                "id": uuid.uuid4().hex[:8],
                "title": f"Answer {base['user_name']}'s question in Slack",
                "owner": s.task_owner or "Unassigned",
                "due": None,
                "notes": f"{base['text']}\n\n{base['channel_name']}" + (f" · {link}" if link else ""),
                "project": "Customer questions",
                "status": "open",
                "created": now(),
                "source": "slack",
                "faq_question": base["id"],  # closed when someone answers it from the app
            }
            JsonStore(cfg.data_dir / "tasks" / "tasks.json", {"tasks": []}).update(lambda d: d["tasks"].append(task))
            told = True
        return told


def faq_tokens(cfg: Config) -> tuple[str, str]:
    """The FAQ bot's Slack app tokens: its settings, else SLACK_BOT_TOKEN / SLACK_APP_TOKEN."""
    s = FaqSettings.from_config(cfg)
    sl = s.slack if s else SlackSettings.from_dict({})
    return sl.bot_token, sl.app_token


def faq_on(cfg: Config) -> bool:
    s = FaqSettings.from_config(cfg)
    return bool(s and s.slack.enabled)


class SlackService(SocketService):
    """Keeps the FAQ bot connected while Gabe runs (or `gabe slack`): connects when it's turned on
    and both of its tokens are there, reconnects when they change, disconnects when it's off."""

    NAME = "FAQ bot"

    def __init__(self, load_config: Callable[[], Config], *, approver: Approver = deny_all,
                 on_usage: Callable[[dict[str, Any]], None] | None = None,
                 provider_factory: Callable[[Config], Provider] | None = None) -> None:
        super().__init__(load_config)
        self.approver = approver
        self.on_usage = on_usage
        self.provider_factory = provider_factory

    def wanted(self, cfg: Config) -> bool:
        return faq_on(cfg)

    def tokens(self, cfg: Config) -> tuple[str, str]:
        return faq_tokens(cfg)

    def make_bot(self, web: Any) -> SlackFaqBot:
        return SlackFaqBot(self.load_config, web, approver=self.approver, on_usage=self.on_usage,
                           provider_factory=self.provider_factory)

    def dispatch(self, bot: SlackFaqBot, payload: dict[str, Any], event: dict[str, Any]) -> str:  # type: ignore[override]
        return bot.handle(event)

    def bot(self) -> SlackFaqBot:
        """The connected bot, for listing and joining channels."""
        return super().bot()
