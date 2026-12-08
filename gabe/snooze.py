"""Snooze: put a task, follow-up or waiting-on item out of sight until a day, when it comes back.

An item carries `snoozed_until`, an ISO datetime in the company timezone. Until then it is left
out of task lists, the brief and Needs you; after it, it shows as before.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo


def until(value: str | None, tz: ZoneInfo) -> str | None:
    """A snooze end in stored form. A date (YYYY-MM-DD) means the start of that day in `tz`;
    a full ISO datetime is kept. Empty means not snoozed. Raises ValueError for anything else."""
    value = (value or "").strip()
    if not value:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        day = datetime.fromisoformat(value)
        return day.replace(tzinfo=tz).isoformat(timespec="seconds")
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"'{value}' isn't a date like 2026-12-14.") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=tz)
    return when.isoformat(timespec="seconds")


def is_snoozed(item: dict[str, Any], now: datetime) -> bool:
    """True while `item` is snoozed. A stored value that can't be read never hides anything."""
    raw = item.get("snoozed_until")
    if not raw:
        return False
    try:
        return datetime.fromisoformat(raw) > now
    except (TypeError, ValueError):
        return False
