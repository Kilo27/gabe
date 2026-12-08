"""Gabe in Slack: people DM it or @mention it, and Gabe answers as the user's chief of staff.

This is its own Slack app and Socket Mode connection (`SlackChatService`), separate from the FAQ
bot (gabe/faq/slack.py), which answers customers from documents as itself. Here Gabe works for the
user, with their connections, so only the people listed (and the owner of the user token) are
heard; anyone else gets a short no. The user token (gabe/slack_watch.py) comes from this same
app, and the user's message events arrive over this connection, so new messages are read at once.

Each Slack conversation is a conversation in the app (a DM is one conversation; a channel
thread is one conversation), so it shows up there with its activity, runs under the same
approval rules, and is picked up again after a restart. Approvals and questions still wait in
the app; Slack gets a note that they're waiting. Gabe's answer is posted back where it was asked.

Settings (gabe.yaml), next to the user's own Slack:

    integrations:
      - name: slack
        settings:
          chat:
            enabled: true
            people: [U0123ABC]   # Slack member ids; the user token's owner is always included
            channels: []         # empty: any channel Gabe is in (when @mentioned)
            share: |             # what Gabe may share in Slack; empty: no limit beyond its judgement
              Meeting times and who's attending. Not email contents or anything about pay.
          # bot_token: "${ACME_GABE_BOT_TOKEN}"   # instead of SLACK_ASSISTANT_BOT_TOKEN / the keychain
          # app_token: "${ACME_GABE_APP_TOKEN}"   # instead of SLACK_ASSISTANT_APP_TOKEN

Tokens are this app's own: SLACK_ASSISTANT_BOT_TOKEN / SLACK_ASSISTANT_APP_TOKEN (the desktop app
keeps them in the keychain). They are never the FAQ bot's.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from gabe.config import Config
from gabe.integrations.brief import take_last_briefs
from gabe.integrations._store import JsonStore
from gabe.slack_socket import SlackBot, SocketService, ok

log = logging.getLogger("gabe.slack_chat")

INTEGRATION = "slack"  # the user's own Slack integration holds the chat settings
BOT_TOKEN_ENV = "SLACK_ASSISTANT_BOT_TOKEN"
APP_TOKEN_ENV = "SLACK_ASSISTANT_APP_TOKEN"
_PERSON_SUBTYPES = {None, "thread_broadcast", "file_share"}

NOT_ALLOWED = "Sorry, I only take requests from the people I work for."
WAITING_APPROVAL = "Waiting for an OK in the Gabe app."
WAITING_QUESTION = "I've asked you something in the Gabe app."
QUEUED = "On it after I finish your last message."

PROMPT_NOTE = """

(Sent to you in Slack by {who}, {where}. Your reply is posted there as it is: keep it short and
conversational. Slack shows *bold*, _italic_, `code`, lists and links, not headings or tables.
If you need something from them, ask in your reply and stop; they'll answer in Slack. Actions
that need an OK wait for a person in the Gabe app.){share}"""

SHARE_NOTE = """

What you may share in Slack, set by the person you work for. Anything outside it stays out of
your reply, even if asked; say you can't share that here:
{rules}"""


def share_note(rules: str) -> str:
    rules = (rules or "").strip()
    return SHARE_NOTE.format(rules=rules) if rules else ""


def _list(v: Any) -> list[str]:
    if isinstance(v, str):
        v = re.split(r"[,\s]+", v)
    return [str(x).strip() for x in (v or []) if str(x).strip()]


@dataclass
class ChatSettings:
    enabled: bool = False
    people: list[str] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    share: str = ""  # what Gabe may share in Slack replies, in the user's words
    approvals: bool = True  # send the user each waiting approval as a Slack DM with buttons

    @classmethod
    def from_config(cls, cfg: Config) -> "ChatSettings":
        spec = next((i for i in cfg.integrations if i.name == INTEGRATION), None)
        return cls.from_dict((spec.settings or {}).get("chat") or {}) if spec else cls()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ChatSettings":
        return cls(enabled=bool(raw.get("enabled", False)), people=_list(raw.get("people")),
                   channels=_list(raw.get("channels")), share=str(raw.get("share") or "").strip(),
                   approvals=bool(raw.get("approvals", True)))

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "people": self.people, "channels": self.channels, "share": self.share,
                "approvals": self.approvals}


def _expand(value: Any) -> str:
    return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), str(value or ""))


def assistant_tokens(cfg: Config) -> tuple[str, str]:
    """Gabe's own Slack app tokens (bot, app): `bot_token` / `app_token` in the slack integration's
    settings, else SLACK_ASSISTANT_BOT_TOKEN / SLACK_ASSISTANT_APP_TOKEN."""
    spec = next((i for i in cfg.integrations if i.name == INTEGRATION), None)
    raw = (spec.settings or {}) if spec else {}
    return (_expand(raw.get("bot_token")) or os.environ.get(BOT_TOKEN_ENV, ""),
            _expand(raw.get("app_token")) or os.environ.get(APP_TOKEN_ENV, ""))


def manifest(name: str) -> dict[str, Any]:
    """Gabe's Slack app: a bot people talk to, and the user scopes and events for the user's own Slack."""
    from gabe.slack_watch import USER_EVENTS, USER_SCOPES

    return {
        "display_information": {"name": name, "description": "Your chief of staff, in Slack."},
        "features": {"bot_user": {"display_name": name, "always_online": True},
                     "app_home": {"messages_tab_enabled": True, "messages_tab_read_only_enabled": False}},
        "oauth_config": {"scopes": {
            "bot": ["app_mentions:read", "channels:history", "channels:join", "channels:read", "groups:history",
                    "groups:read", "im:history", "im:read", "im:write", "mpim:history", "chat:write",
                    "reactions:write", "users:read"],
            "user": list(USER_SCOPES),
        }},
        "settings": {
            "event_subscriptions": {"bot_events": ["message.channels", "message.groups", "message.im", "message.mpim"],
                                    "user_events": list(USER_EVENTS)},
            "interactivity": {"is_enabled": True},  # Approve / Say no buttons (gabe/slack_approvals.py)
            "socket_mode_enabled": True,
            "token_rotation_enabled": False,
        },
    }


# ---------------------------------------------------------------------------
# Markdown -> Slack mrkdwn

_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.M)
_BULLET = re.compile(r"^([ \t]*)[-*+][ \t]+", re.M)


def to_mrkdwn(md: str) -> str:
    """Gabe writes Markdown; Slack has its own dialect. Code blocks are left alone."""
    parts = re.split(r"(```.*?```)", md or "", flags=re.S)
    out = []
    for i, part in enumerate(parts):
        if i % 2:
            out.append(part)
            continue
        part = _LINK.sub(lambda m: f"<{m.group(2)}|{m.group(1)}>", part)
        part = _HEADING.sub(lambda m: f"**{m.group(1)}**", part)
        part = re.sub(r"(?<![*\w])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![*\w])", r"_\1_", part)  # *italic* -> _italic_
        part = _BOLD.sub(lambda m: f"*{m.group(1) or m.group(2)}*", part)
        part = _BULLET.sub(lambda m: f"{m.group(1)}• ", part)
        out.append(part)
    return "".join(out).strip()


# ---------------------------------------------------------------------------
# Events


@dataclass
class ChatRequest:
    key: str            # one conversation: a DM channel, or channel:thread
    channel: str
    thread_ts: str | None  # where to reply (None: top level of a DM)
    ts: str
    user: str
    user_name: str
    where: str          # "a direct message", "#ops"
    text: str
    share: str = ""     # what Gabe may share here (empty: the owner in their own DM, or no limit set)


class SlackChat:
    """Decides which Slack messages are for Gabe-the-chief-of-staff and hands them to `start`.
    `slack` is Gabe's connected SlackBot (for the client, identity and people lookups)."""

    def __init__(self, load_config: Callable[[], Config], slack: Any, start: Callable[[ChatRequest], str],
                 owner: Callable[[], str] = lambda: "",
                 known_thread: Callable[[str], bool] = lambda key: False) -> None:
        self.load_config = load_config
        self.slack = slack
        self.start = start
        self.owner = owner
        self.known_thread = known_thread
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def web(self) -> Any:
        return self.slack.web

    def _first_time(self, key: str) -> bool:
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = None
            while len(self._seen) > 5000:
                self._seen.popitem(last=False)
            return True

    def readable(self, text: str) -> str:
        """The message as a person reads it: Gabe's own mention dropped, others as @names."""
        me = self.slack.bot_user_id
        if me:
            text = re.sub(rf"<@{re.escape(me)}>\s*", "", text)
        text = re.sub(r"<@([UW][A-Z0-9]+)(?:\|[^>]*)?>", lambda m: "@" + self.slack.user(m.group(1))["name"], text)
        text = re.sub(r"<#[CG][A-Z0-9]+\|([^>]+)>", r"#\1", text)
        text = re.sub(r"<(https?://[^|>]+)\|([^>]+)>", r"\2 (\1)", text)
        text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
        return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()

    def allowed(self, s: ChatSettings, uid: str) -> bool:
        return uid in s.people or (bool(uid) and uid == self.owner())

    def handle(self, event: dict[str, Any]) -> str | None:
        """What happened to a message event, or None when it isn't for Gabe."""
        if event.get("type") not in ("message", "app_mention"):
            return None
        if event.get("subtype") not in _PERSON_SUBTYPES or event.get("bot_id"):
            return None
        uid, channel, ts, text = event.get("user"), event.get("channel"), event.get("ts"), event.get("text") or ""
        if not uid or not channel or not ts or uid == self.slack.bot_user_id or not text.strip():
            return None
        cfg = self.load_config()
        s = ChatSettings.from_config(cfg)
        if not s.enabled:
            return None
        dm = (event.get("channel_type") or ("im" if channel.startswith("D") else "channel")) == "im"
        mentioned = bool(self.slack.bot_user_id) and f"<@{self.slack.bot_user_id}>" in text
        thread_ts = event.get("thread_ts")
        key = channel if dm else f"{channel}:{thread_ts or ts}"
        ours = bool(thread_ts) and not dm and self.known_thread(key)
        if not (dm or mentioned or ours):
            return None
        if not dm and s.channels and channel not in {self.slack.channel_id(c) for c in s.channels}:
            return None
        if not self.allowed(s, uid):
            if ours and not mentioned:
                return None  # someone else chatting in the thread
            if not self._first_time(f"{channel}:{ts}"):
                return "duplicate"
            self._post(channel, thread_ts or (None if dm else ts), NOT_ALLOWED)
            return "not_allowed"
        if not self._first_time(f"{channel}:{ts}"):
            return "duplicate"
        person = self.slack.user(uid)
        where = "a direct message" if dm else self.slack.channel_name(channel)
        try:
            self.web.reactions_add(channel=channel, timestamp=ts, name="eyes")
        except Exception:  # an app installed before reactions:write was added
            pass
        req = ChatRequest(key=key, channel=channel, thread_ts=thread_ts if dm else (thread_ts or ts), ts=ts,
                          user=uid, user_name=person["name"], where=where, text=self.readable(text),
                          share="" if dm and uid == self.owner() else s.share)
        return self.start(req)

    def _post(self, channel: str, thread_ts: str | None, text: str) -> None:
        try:
            self.web.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text,
                                      unfurl_links=False, unfurl_media=False)
        except Exception as e:
            log.warning("couldn't post in Slack: %s", e)


# ---------------------------------------------------------------------------
# Slack conversations as app conversations


class ChatBridge:
    """Runs Slack requests as conversations in the app and posts the answers back.
    `state` is the app's WebState; `web` returns the connected Slack client (or None)."""

    def __init__(self, state: Any, web: Callable[[], Any]) -> None:
        self.state = state
        self.web = web
        self._queued: dict[str, list[ChatRequest]] = {}
        self._noted: set[tuple[str, str]] = set()  # (reply id, kind) already announced in Slack
        self._lock = threading.Lock()
        state.session_hooks.append(self.on_session_event)

    def _index(self) -> JsonStore:
        return JsonStore(self.state.config().data_dir / "slack" / "chat_sessions.json", {"sessions": {}})

    def session_for(self, key: str) -> str | None:
        sid = self._index().load()["sessions"].get(key)
        return sid if sid and self.state.sessions.get(sid) is not None else None

    def known_thread(self, key: str) -> bool:
        return self.session_for(key) is not None

    def start(self, req: ChatRequest) -> str:
        sessions = self.state.sessions
        with self._lock:
            sid = self.session_for(req.key)
            if sid is None:
                title = f"Slack · {req.user_name}" if req.where == "a direct message" else f"Slack · {req.text}"
                sid = sessions.create(title=title[:60] + ("…" if len(title) > 60 else ""))["id"]
                self._index().update(lambda d: d["sessions"].__setitem__(req.key, sid))
            sessions._store(sid).update(lambda d: d.update(source="slack", slack={
                "key": req.key, "channel": req.channel, "thread_ts": req.thread_ts, "user": req.user}))
            live = sessions._live.get(sid)
            if live is not None and live.running:
                self._queued.setdefault(sid, []).append(req)
                self._post(req.channel, req.thread_ts, QUEUED)
                return "queued"
        try:
            sessions.send(sid, req.text, prompt=req.text + PROMPT_NOTE.format(who=req.user_name, where=req.where,
                                                                         share=share_note(req.share)))
        except RuntimeError as e:
            live = sessions._live.get(sid)
            if live is not None and live.running:  # started by someone else a moment ago
                with self._lock:
                    self._queued.setdefault(sid, []).append(req)
                self._post(req.channel, req.thread_ts, QUEUED)
                return "queued"
            self._post(req.channel, req.thread_ts, str(e))
            return "refused"
        return "started"

    def on_session_event(self, sid: str, kind: str, data: dict[str, Any]) -> None:
        s = self.state.sessions.get(sid)
        meta = (s or {}).get("slack")
        if not meta:
            return
        if kind in ("approval", "question"):
            mark = (data.get("message_id", ""), kind)
            if mark in self._noted:
                return
            self._noted.add(mark)
            self._post(meta["channel"], meta.get("thread_ts"), WAITING_APPROVAL if kind == "approval" else WAITING_QUESTION)
        elif kind == "reply":
            # A brief written for this reply is posted in full, one message each; this hook runs on
            # the same thread that wrote it, so the briefs are still there to collect.
            briefs = take_last_briefs()
            if briefs:
                for brief in briefs:
                    self._post(meta["channel"], meta.get("thread_ts"), to_mrkdwn(brief))
            else:
                self._post(meta["channel"], meta.get("thread_ts"), to_mrkdwn(data.get("text", "")) or "Done.")
            with self._lock:
                todo = self._queued.pop(sid, [])
            if todo:
                last = todo[-1]
                text = "\n\n".join(r.text for r in todo)
                self.start(ChatRequest(**{**vars(last), "text": text}))

    def _post(self, channel: str, thread_ts: str | None, text: str) -> None:
        web = self.web()
        if web is None:
            log.warning("Slack isn't connected; couldn't post to %s", channel)
            return
        try:
            web.chat_postMessage(channel=channel, thread_ts=thread_ts, text=text, unfurl_links=False, unfurl_media=False)
        except Exception as e:
            log.warning("couldn't post in Slack: %s", e)


# ---------------------------------------------------------------------------
# The connection


def chat_on(cfg: Config) -> bool:
    return ChatSettings.from_config(cfg).enabled


class SlackChatService(SocketService):
    """Keeps Gabe's own Slack app connected while the app is open: when talking to Gabe in Slack is
    on, or `listen` says the user's own Slack wants its message events (`on_message`). Uses only
    Gabe's tokens (`assistant_tokens`), never the FAQ bot's. `chat` makes the SlackChat for the
    connected bot."""

    NAME = "Gabe in Slack"

    def __init__(self, load_config: Callable[[], Config], *, chat: Callable[[SlackBot], Any] | None = None,
                 on_message: Callable[[dict[str, Any]], None] | None = None,
                 listen: Callable[[Config], bool] | None = None,
                 on_action: Callable[[dict[str, Any]], Any] | None = None) -> None:
        super().__init__(load_config)
        self.on_action = on_action  # button presses (gabe/slack_approvals.py)
        self.chat_factory = chat
        self.on_message = on_message
        self.listen = listen or (lambda cfg: False)
        self._chat: Any = None
        self._sees: dict[str, tuple[bool, float]] = {}

    def wanted(self, cfg: Config) -> bool:
        return (self.chat_factory is not None and chat_on(cfg)) or (self.on_message is not None and self.listen(cfg))

    def tokens(self, cfg: Config) -> tuple[str, str]:
        return assistant_tokens(cfg)

    def on_connect(self, bot: SlackBot) -> None:
        self._sees = {}
        self._chat = self.chat_factory(bot) if self.chat_factory else None

    def received(self, payload: dict[str, Any], event: dict[str, Any]) -> None:
        # Every message event, the user's own included: the watcher reads that conversation at once.
        if self.on_message is not None and event.get("type") == "message":
            self.on_message(event)

    def dispatch(self, bot: SlackBot, payload: dict[str, Any], event: dict[str, Any]) -> Any:
        """Events the bot can see go to chat. One the app got only as the user (a DM between two
        people, say) stays out of it."""
        if self._chat is None:
            return None
        auths = payload.get("authorizations")
        if not auths or any(a.get("is_bot") for a in auths) or self._bot_sees(bot, event.get("channel", "")):
            return self._chat.handle(event)
        return "user_event"

    def interactive(self, bot: SlackBot, payload: dict[str, Any]) -> Any:
        return self.on_action(payload) if self.on_action is not None else None

    def _bot_sees(self, bot: SlackBot, channel: str) -> bool:
        """Whether the bot is in a conversation (Slack names one installation per event, which may
        be the user's even where the bot is too)."""
        if not channel:
            return False
        hit = self._sees.get(channel)
        if hit and time.time() - hit[1] < 600:
            return hit[0]
        try:
            c = ok(bot.web.conversations_info(channel=channel)).get("channel") or {}
            sees = bool(c.get("is_member") or c.get("is_im"))
        except Exception:
            sees = False  # channel_not_found: a conversation the bot isn't in
        self._sees[channel] = (sees, time.time())
        return sees

    def _stop(self) -> None:
        super()._stop()
        self._chat = None
