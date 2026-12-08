"""Text Gabe on Slack: direct messages to the Gabe bot are answered by Gabe's chat.

Only the people listed in GABE_SLACK_ALLOWED_USERS get answers. Everyone else is ignored
without a reply, so the bot doesn't reveal that it exists to them. Actions that reach
outside the company (sending email, booking meetings) are denied here, because nobody is
at a screen to approve them; they can be done from the app's Approvals screen instead.

Settings live in the gitignored .env file, never in the config:
  SLACK_BOT_TOKEN           xoxb-... (Install App)
  SLACK_APP_TOKEN           xapp-... (App-Level Tokens, connections:write)
  GABE_SLACK_ALLOWED_USERS  Slack member IDs, comma-separated (e.g. U01ABCDEF)

Run with: gabe slack-chat
"""

from __future__ import annotations

import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from gabe.agent import Unfinished
from gabe.integrations.brief import take_last_briefs

log = logging.getLogger("gabe.slack_chat")

RESET_WORDS = {"/reset", "reset"}

ACK = "Alright, on it. I'll post the answer here when I'm done."


def to_slack(md: str) -> str:
    """Turn Gabe's Markdown into Slack's formatting: *bold*, <url|text>, and no headings."""
    lines = []
    for line in md.splitlines():
        if line.strip() == "---":
            lines.append("──────────")  # Slack shows '---' as plain text; use a divider instead
            continue
        m = re.match(r"^\s*#{1,6}\s+(.*)", line)
        lines.append(f"*{m.group(1).strip()}*" if m else line)
    text = "\n".join(lines)
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"<\2|\1>", text)


def allowed_users(raw: str | None) -> set[str]:
    return {u.strip() for u in (raw or "").split(",") if u.strip()}


def should_answer(event: dict[str, Any], allowed: set[str], bot_user_id: str | None) -> bool:
    """Only a plain direct message from an allowed person. Channels, bots and edits are ignored."""
    if event.get("type") != "message" or event.get("channel_type") != "im":
        return False
    if event.get("subtype") not in (None, "file_share"):
        return False
    if event.get("bot_id"):
        return False
    uid = event.get("user")
    if not uid or uid not in allowed or uid == bot_user_id:
        return False
    return bool((event.get("text") or "").strip())


class SlackChat:
    """Keeps one Gabe conversation per run; /reset starts a new one."""

    def __init__(self, web: Any, bot_user_id: str | None, allowed: set[str],
                 make_agent: Callable[[], Any]) -> None:
        self.web = web
        self.bot_user_id = bot_user_id
        self.allowed = allowed
        self.make_agent = make_agent
        self._agent = None
        self._lock = threading.Lock()  # one message at a time: Gabe's conversation is sequential
        self._seen: set[str] = set()

    def handle(self, event: dict[str, Any]) -> str:
        if not should_answer(event, self.allowed, self.bot_user_id):
            return "ignored"
        key = f"{event.get('channel')}:{event.get('ts')}"
        channel = event["channel"]
        with self._lock:
            if key in self._seen:
                return "duplicate"
            self._seen.add(key)
            text = event["text"].strip()
            briefs_out: list[str] = []  # briefs written for this message, each posted in full
            if text.lower() in RESET_WORDS:
                self._agent = None
                reply = "Started a new conversation."
            else:
                self.web.chat_postMessage(channel=channel, text=ACK)  # so they know it's working
                if self._agent is None:
                    self._agent = self.make_agent()
                try:
                    take_last_briefs()  # drop any brief left over from earlier work
                    answer = str(self._agent.send(text))
                    briefs_out = [to_slack(b) for b in take_last_briefs()]
                    reply = None if briefs_out else to_slack(answer)
                except Unfinished as e:
                    # Gabe stopped part-way. Send what it did finish, and say plainly what didn't work.
                    log.warning("Gabe didn't finish a Slack request: %s", e)
                    reply = "\n\n".join(p for p in [to_slack(e.partial), f"I couldn't finish all of that. {e}"] if p)
                except Exception:
                    log.exception("Gabe couldn't answer a Slack message")
                    reply = "Something went wrong while I was working on that. Try again in a moment."
            for part in briefs_out or [reply or "(no reply)"]:
                self.web.chat_postMessage(channel=channel, text=part)
        return "answered"


def run(cfg, build_agent: Callable[[Any], Any]) -> int:
    """Connect to Slack over Socket Mode and answer until Ctrl-C."""
    try:
        from slack_sdk import WebClient
        from slack_sdk.socket_mode import SocketModeClient
        from slack_sdk.socket_mode.response import SocketModeResponse
    except ImportError:
        print("The Slack package isn't installed: pip install 'gabe[slack]'")
        return 1

    bot_token = os.environ.get("SLACK_BOT_TOKEN", "")
    app_token = os.environ.get("SLACK_APP_TOKEN", "")
    allowed = allowed_users(os.environ.get("GABE_SLACK_ALLOWED_USERS"))
    if not bot_token or not app_token:
        print("Set SLACK_BOT_TOKEN and SLACK_APP_TOKEN in .env first (see gabe/slack_chat.py).")
        return 1
    if not allowed:
        print("Set GABE_SLACK_ALLOWED_USERS in .env to your Slack member ID. Gabe won't run open to everyone.")
        return 1

    web = WebClient(token=bot_token)
    auth = web.auth_test()
    chat = SlackChat(web, auth.get("user_id"), allowed, lambda: build_agent(cfg))
    client = SocketModeClient(app_token=app_token, web_client=web, auto_reconnect_enabled=True)
    pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="slack-chat")

    def on_request(c, req):
        c.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))  # ack within 3 s
        if req.type == "events_api":
            event = (req.payload or {}).get("event") or {}
            pool.submit(chat.handle, event)

    client.socket_mode_request_listeners.append(on_request)
    client.connect()
    print(f"Gabe is listening on Slack in {auth.get('team', 'your workspace')} for {len(allowed)} person(s). Ctrl-C stops it.")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        client.close()
        pool.shutdown(wait=False)
    return 0
