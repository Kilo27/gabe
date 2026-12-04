"""One Slack app's bot, and its Socket Mode connection.

Gabe has two Slack services, each with its own Slack app, tokens and connection:

- the FAQ bot (gabe/faq/slack.py), a bot that answers customers from FAQ documents as itself;
- Gabe in Slack (gabe/slack_chat.py), the user's assistant: people DM it or @mention it, and the
  user's own Slack (their user token and its events) comes in through the same app.

Two services can't share one app: Slack hands each event to just one of an app's connections.
`SocketService` is what both have in common: connect when on and both tokens are there,
reconnect when the tokens change, disconnect when off, and report a status.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from gabe.config import Config

log = logging.getLogger("gabe.slack")


def ok(resp: Any) -> dict[str, Any]:
    """A Slack API response as a dict (slack_sdk returns SlackResponse objects)."""
    return resp.data if hasattr(resp, "data") else dict(resp)


class SlackBot:
    """A Slack app's bot: who it is, and the people and channels it can see. `web` is a slack_sdk
    WebClient on the bot token (or anything with the same methods)."""

    def __init__(self, web: Any) -> None:
        self.web = web
        ident = ok(web.auth_test())
        self.bot_user_id: str = ident.get("user_id", "")
        self.bot_id: str = ident.get("bot_id", "")
        self.team_id: str = ident.get("team_id", "")
        self.workspace: str = ident.get("team", "")
        self._users: dict[str, dict[str, Any]] = {}
        self._channels: dict[str, str] = {}  # name -> id
        self._channel_names: dict[str, str] = {}  # id -> name
        self._channels_at = 0.0
        self._lock = threading.Lock()

    def _load_channels(self) -> None:
        if time.time() - self._channels_at < 300:
            return
        names, cursor = {}, None
        try:
            while True:
                r = ok(self.web.conversations_list(types="public_channel,private_channel", limit=1000,
                                                   exclude_archived=True, cursor=cursor))
                for c in r.get("channels", []):
                    names[c["name"]] = c["id"]
                cursor = (r.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
        except Exception as e:
            log.warning("couldn't list Slack channels: %s", e)
        with self._lock:
            if names:
                self._channels = names
                self._channel_names = {v: k for k, v in names.items()}
            self._channels_at = time.time()

    def channels(self) -> list[dict[str, Any]]:
        """Every channel the bot can see: public ones, and private ones it has been added to."""
        out, cursor = [], None
        while True:
            r = ok(self.web.conversations_list(types="public_channel,private_channel", limit=1000,
                                               exclude_archived=True, cursor=cursor))
            for c in r.get("channels", []):
                out.append({"id": c["id"], "name": c.get("name", c["id"]), "private": bool(c.get("is_private")),
                            "member": bool(c.get("is_member")), "members": c.get("num_members")})
            cursor = (r.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        with self._lock:
            self._channels = {c["name"]: c["id"] for c in out}
            self._channel_names = {c["id"]: c["name"] for c in out}
            self._channels_at = time.time()
        return sorted(out, key=lambda c: c["name"])

    def join(self, refs: list[str]) -> dict[str, str]:
        """Join each channel the bot isn't in yet. Private channels (and workspaces where the app
        can't join by itself) need an /invite."""
        known = {c["id"]: c for c in self.channels()}
        out = {}
        for ref in refs:
            cid = self.channel_id(ref)
            c = known.get(cid)
            if c is None:
                out[ref] = "not_found"
            elif c["member"]:
                out[cid] = "member"
            elif c["private"]:
                out[cid] = "needs_invite"
            else:
                try:
                    self.web.conversations_join(channel=cid)
                    out[cid] = "joined"
                except Exception as e:
                    log.info("couldn't join %s: %s", cid, e)
                    out[cid] = "needs_invite"
        return out

    def channel_id(self, ref: str) -> str:
        """A channel given as an id (C0123) or a name (#help, help)."""
        ref = ref.strip()
        if re.fullmatch(r"[CGD][A-Z0-9]{6,}", ref):
            return ref
        self._load_channels()
        return self._channels.get(ref.lstrip("#").lower(), ref)

    def channel_name(self, cid: str, channel_type: str = "") -> str:
        if channel_type == "im":
            return "direct message"
        self._load_channels()
        name = self._channel_names.get(cid)
        return f"#{name}" if name else cid

    def user(self, uid: str) -> dict[str, Any]:
        if uid not in self._users:
            info: dict[str, Any] = {"name": uid, "external": False}
            try:
                u = ok(self.web.users_info(user=uid)).get("user") or {}
                profile = u.get("profile") or {}
                info = {
                    "name": profile.get("display_name") or u.get("real_name") or u.get("name") or uid,
                    "external": bool(u.get("is_restricted") or u.get("is_ultra_restricted") or u.get("is_stranger")
                                     or (u.get("team_id") and self.team_id and u["team_id"] != self.team_id)),
                    "bot": bool(u.get("is_bot")),
                }
            except Exception as e:  # people from other workspaces may not be visible: treat as outside
                log.info("users.info failed for %s: %s", uid, e)
                info["external"] = True
            self._users[uid] = info
        return self._users[uid]


_CONNECT_ERRORS = {"invalid_auth": "Slack didn't accept a token.", "not_authed": "Slack didn't accept a token.",
                   "account_inactive": "That Slack app has been removed."}


class SocketService:
    """Keeps one Slack app connected while Gabe runs. Subclasses say when it's wanted, which
    tokens it uses, which bot to make once connected, and what to do with each event."""

    RETRY_AFTER = 60
    NAME = "Slack"

    def __init__(self, load_config: Callable[[], Config]) -> None:
        self.load_config = load_config
        self._client = None
        self._bot: SlackBot | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._sig: tuple | None = None
        self._failed: tuple[tuple, float] | None = None
        self._state: dict[str, Any] = {"state": "off"}
        self._lock = threading.Lock()

    # -- for subclasses ------------------------------------------------------------

    def wanted(self, cfg: Config) -> bool:
        raise NotImplementedError

    def tokens(self, cfg: Config) -> tuple[str, str]:
        """(bot token, app token)"""
        raise NotImplementedError

    def make_bot(self, web: Any) -> SlackBot:
        return SlackBot(web)

    def on_connect(self, bot: SlackBot) -> None:
        """Called once the bot is made, before events arrive."""

    def received(self, payload: dict[str, Any], event: dict[str, Any]) -> None:
        """Called for each event as it arrives, before it's handled (keep it quick)."""

    def dispatch(self, bot: SlackBot, payload: dict[str, Any], event: dict[str, Any]) -> Any:
        """Handle one event, on a worker thread."""
        raise NotImplementedError

    def interactive(self, bot: SlackBot, payload: dict[str, Any]) -> Any:
        """Handle a button press or other interaction, on a worker thread."""
        return None

    # -- the connection --------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        out = dict(self._state)
        if out.get("state") == "connected" and self._client is not None and not self._client.is_connected():
            out["state"] = "connecting"
        return out

    def sync(self) -> None:
        with self._lock:
            try:
                cfg = self.load_config()
                on = self.wanted(cfg)
                bot_token, app_token = self.tokens(cfg)
            except Exception as e:
                self._state = {"state": "error", "error": f"{e}"}
                return
            if not on:
                self._stop()
                self._state = {"state": "off"}
                return
            if not (bot_token and app_token):
                self._stop()
                self._state = {"state": "missing_tokens", "bot_token": bool(bot_token), "app_token": bool(app_token)}
                return
            sig = (bot_token, app_token)
            if sig == self._sig and self._client is not None:
                return
            if self._failed and self._failed[0] == sig and time.time() - self._failed[1] < self.RETRY_AFTER:
                return
            self._stop()
            self._start(sig)

    def _start(self, sig: tuple) -> None:
        try:
            from slack_sdk import WebClient
            from slack_sdk.socket_mode import SocketModeClient
            from slack_sdk.socket_mode.response import SocketModeResponse
        except ImportError:
            self._state = {"state": "error", "error": "The Slack package isn't installed (pip install 'gabe[slack]')."}
            self._failed = (sig, time.time())
            return
        self._state = {"state": "connecting"}
        try:
            web = WebClient(token=sig[0])
            bot = self.make_bot(web)
            self.on_connect(bot)
            client = SocketModeClient(app_token=sig[1], web_client=web, auto_reconnect_enabled=True)
            pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix=f"slack-{self.NAME.lower().replace(' ', '-')}")

            def on_request(c, req):
                c.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))  # ack within 3 s
                if req.type == "events_api":
                    payload = req.payload or {}
                    event = payload.get("event") or {}
                    try:
                        self.received(payload, event)
                    except Exception:
                        log.exception("%s: event listener failed", self.NAME)
                    pool.submit(self._safe_dispatch, bot, payload, event)
                elif req.type == "interactive":
                    pool.submit(self._safe_interactive, bot, req.payload or {})

            client.socket_mode_request_listeners.append(on_request)
            client.connect()
        except Exception as e:
            msg = str(e)
            m = re.search(r"'error': '([a-z_]+)'", msg)
            self._state = {"state": "error", "error": _CONNECT_ERRORS.get(m.group(1) if m else "", msg)}
            self._failed = (sig, time.time())
            log.warning("%s couldn't connect to Slack: %s", self.NAME, msg)
            return
        self._client, self._bot, self._pool, self._sig, self._failed = client, bot, pool, sig, None
        self._state = {"state": "connected", "workspace": bot.workspace, "bot_user": bot.bot_user_id}
        log.info("%s connected to %s", self.NAME, bot.workspace)

    def _safe_dispatch(self, bot: SlackBot, payload: dict[str, Any], event: dict[str, Any]) -> None:
        try:
            outcome = self.dispatch(bot, payload, event)
            log.debug("%s: slack event %s -> %s", self.NAME, event.get("ts"), outcome)
        except Exception:
            log.exception("%s failed on an event", self.NAME)

    def _safe_interactive(self, bot: SlackBot, payload: dict[str, Any]) -> None:
        try:
            self.interactive(bot, payload)
        except Exception:
            log.exception("%s failed on an interaction", self.NAME)

    def _stop(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
        if self._pool is not None:
            self._pool.shutdown(wait=False)
        self._client = self._bot = self._pool = None
        self._sig = None

    def bot(self) -> Any:
        """The connected bot."""
        if self._bot is None:
            raise RuntimeError("Slack isn't connected.")
        return self._bot

    def web(self) -> Any:
        """The connected Slack client, or None."""
        return self._bot.web if self._bot is not None else None

    def stop(self) -> None:
        with self._lock:
            self._stop()
            self._state = {"state": "off"}
