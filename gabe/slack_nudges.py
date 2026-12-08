"""Read recent chat messages for the brief's "In case you missed it" section.

Only the channels the Gabe bot has been invited to are read, and only messages from the last
day. The bot can't read anyone's direct messages with other people, so nudges come from
channels it's in. Everything else is left for brief_rules to filter.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

log = logging.getLogger("gabe.slack_nudges")


def _name_of(web: Any, user_id: str, cache: dict[str, str]) -> str:
    if user_id not in cache:
        try:
            profile = web.users_info(user=user_id)["user"]
            cache[user_id] = (profile.get("real_name") or profile.get("name") or "").strip() or user_id
        except Exception:
            cache[user_id] = user_id
    return cache[user_id]


def fetch_recent_messages(web: Any, now: datetime, hours: int = 24) -> list[dict[str, Any]]:
    """Plain messages from people in the channels the bot has joined, from the last `hours`."""
    since = (now - timedelta(hours=hours)).timestamp()
    channels = web.conversations_list(types="public_channel,private_channel",
                                      exclude_archived=True, limit=200).get("channels", [])
    names: dict[str, str] = {}
    out: list[dict[str, Any]] = []
    for ch in channels:
        if not ch.get("is_member"):
            continue
        try:
            history = web.conversations_history(channel=ch["id"], oldest=str(since), limit=200)
        except Exception:
            log.exception("Couldn't read channel %s", ch.get("name", ch["id"]))
            continue
        for msg in history.get("messages", []):
            if msg.get("subtype") or msg.get("bot_id") or not msg.get("user") or not msg.get("text"):
                continue
            out.append({
                "ts": msg["ts"],
                "channel": ch["id"],
                "sender_id": msg["user"],
                "sender_name": _name_of(web, msg["user"], names),
                "text": msg["text"],
                "sent": datetime.fromtimestamp(float(msg["ts"]), tz=now.tzinfo),
            })
    return out
