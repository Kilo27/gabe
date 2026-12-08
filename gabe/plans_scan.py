"""Find the Slack messages where someone suggests meeting: coffee, lunch, dinner, or meet.

This reads only the matching words and a short excerpt around each one, never a whole
conversation. Gabe then checks the calendar, and reports anything that isn't booked. It only
suggests; booking a meeting still asks the person first.
"""

from __future__ import annotations

import re
from typing import Any

PLAN_WORDS = re.compile(
    r"\b(coffee|lunch|dinner|meet|meets|meeting|meetings|meetup|meet up|catch up)\b",
    re.IGNORECASE,
)

EXCERPT_CHARS = 60  # characters either side of the match


def _excerpt(text: str, start: int, end: int) -> str:
    left = max(0, start - EXCERPT_CHARS)
    right = min(len(text), end + EXCERPT_CHARS)
    piece = " ".join(text[left:right].split())
    return ("…" if left > 0 else "") + piece + ("…" if right < len(text) else "")


def find_plan_mentions(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages that suggest a plan, each with a short excerpt and the word that matched."""
    found = []
    for msg in messages:
        text = msg.get("text") or ""
        match = PLAN_WORDS.search(text)
        if not match:
            continue
        found.append({
            "channel": msg.get("channel"),
            "user": msg.get("user"),
            "ts": msg.get("ts"),
            "word": match.group(0).lower(),
            "excerpt": _excerpt(text, match.start(), match.end()),
        })
    return found
