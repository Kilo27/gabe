"""What goes into a brief, what stays out, and the fixed layout it's written in.

Pure logic, plus a small JSON memory of nudges already shown. The briefing hands in the day's
mail, calendar and Slack messages, and gets back the filtered items and the layout rules.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from gabe.integrations._store import JsonStore

NUDGE_HEADING = "In case you missed it"

# Daily brief: these three always appear, with one line if there's nothing in them.
DAILY_FIXED = ["Emails", "Today's meetings", "Today's tasks"]
# Everything else only appears when there is something to say.
WAITING_HEADING = "Waiting on"
DAILY_OPTIONAL = ["Today at a glance", "Overdue", "Due this week", WAITING_HEADING, NUDGE_HEADING, "Quick Action"]
WEEKLY_OPTIONAL = [
    "Week at a glance",
    "Key meetings and milestones",
    "Due in the next 7 days",
    "Overdue backlog",
    "Unanswered emails",
    WAITING_HEADING,
    NUDGE_HEADING,
    "Quick Action",
]

EMPTY_LINE = "• None today."

# Email modes. The default is "read"; the person can choose unread, both, or none.
EMAIL_MODES = ("both", "unread", "read", "none")
DEFAULT_EMAIL_PREFS: dict[str, Any] = {"mode": "read", "actionable_only": False}

_NOISE_LABELS = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS"}
_NOREPLY = re.compile(r"no-?reply|do-?not-?reply|notifications?@", re.IGNORECASE)

# Casual meetup intent in a chat message.
_INTENT = re.compile(
    r"\b(coffee|lunch|dinner|tea|grab (?:a )?(?:bite|drink|coffee|lunch|tea)|catch up|meet up|meetup|"
    r"let'?s meet|want to meet|get together|free for)\b",
    re.IGNORECASE,
)


# ---- email ---------------------------------------------------------------

def message_from_gmail(m: dict[str, Any], now: datetime) -> dict[str, Any]:
    """A Gmail search result in the shape the filters expect."""
    try:
        received = parsedate_to_datetime(m.get("date") or "")
        if received.tzinfo is None:
            received = received.replace(tzinfo=now.tzinfo)
    except (TypeError, ValueError):
        received = now
    return {**m, "received": received}


def is_actionable(msg: dict[str, Any]) -> bool:
    """A real person's mail that may need an answer: not a newsletter, notification or no-reply."""
    if msg.get("list_unsubscribe"):
        return False
    if _NOISE_LABELS & set(msg.get("labels") or []):
        return False
    return not _NOREPLY.search(msg.get("from") or "")


def filter_emails(messages: list[dict[str, Any]], prefs: dict[str, Any], now: datetime,
                  mode: str = "daily") -> list[dict[str, Any]]:
    """Daily: the last 24 hours, plus older unread mail marked important.
    Weekly: the last 7 days, actionable mail only. `prefs` decides read, unread, both or none."""
    email_mode = prefs.get("mode", "read")
    if email_mode not in EMAIL_MODES:
        raise ValueError(f"email mode must be one of {', '.join(EMAIL_MODES)}")
    if email_mode == "none":
        return []
    weekly = mode == "weekly"
    window = timedelta(days=7) if weekly else timedelta(hours=24)
    actionable_only = weekly or prefs.get("actionable_only", False)

    kept = []
    for msg in messages:
        age = now - msg["received"]
        important = "IMPORTANT" in (msg.get("labels") or [])
        if age > window and not (not weekly and msg.get("unread") and important):
            continue
        if email_mode == "unread" and not msg.get("unread"):
            continue
        if email_mode == "read" and msg.get("unread"):
            continue
        if actionable_only and not is_actionable(msg):
            continue
        kept.append(msg)
    return sorted(kept, key=lambda m: m["received"], reverse=True)


# ---- calendar (VIP) ----------------------------------------------------------

def filter_events(events: list[dict[str, Any]], vip: dict[str, list[str]] | None) -> list[dict[str, Any]]:
    """`only`: keep just the meetings with these people. `highlight`: keep everything, but mark
    and sort those meetings first. Matches on attendee names, emails and the meeting title."""
    vip = vip or {}
    only = vip.get("only") or []
    highlight = vip.get("highlight") or []
    out = [dict(e) for e in events if not only or _involves(e, only)]
    for e in out:
        e["highlight"] = bool(highlight and _involves(e, highlight))
    return sorted(out, key=lambda e: (not e["highlight"], e["start"]))


# ---- Slack nudges and the "already shown" memory -----------------------------

def detect_nudges(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chat messages that suggest meeting up. Each carries a key, message time plus sender id,
    so it can be shown once and never again."""
    found = []
    for msg in messages:
        text = msg.get("text") or ""
        if not _INTENT.search(text):
            continue
        found.append({
            "key": f"{msg['ts']}:{msg['sender_id']}",
            "ts": msg["ts"],
            "sender_id": msg["sender_id"],
            "sender_name": msg.get("sender_name") or "Someone",
            "sent": msg["sent"],
            "excerpt": " ".join(text.split())[:160],
        })
    return found


def _involves(event: dict[str, Any], names: list[str]) -> bool:
    people = " ".join(f"{a.get('name', '')} {a.get('email', '')}" for a in event.get("attendees") or [])
    haystack = f"{event.get('title', '')} {people}".lower()
    return any(n.lower() in haystack for n in names if n)


def is_booked(nudge: dict[str, Any], events: list[dict[str, Any]]) -> bool:
    """True if a meeting with this person is already on the calendar."""
    name = nudge.get("sender_name") or ""
    return bool(name) and any(_involves(e, [name]) for e in events)


def new_nudges(nudges: list[dict[str, Any]], events: list[dict[str, Any]],
               surfaced: dict[str, Any]) -> list[dict[str, Any]]:
    """Nudges to show now: not already shown in an earlier brief, and not already booked."""
    return [n for n in nudges if not surfaced.get(n["key"], {}).get("surfaced") and not is_booked(n, events)]


def mark_surfaced(surfaced: dict[str, Any], nudges: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    """Record that these nudges have been shown, so no later brief repeats them."""
    for n in nudges:
        surfaced[n["key"]] = {"surfaced": True, "at": now.isoformat(timespec="minutes")}
    return surfaced


def _surfaced_store(data_dir: Path) -> JsonStore:
    return JsonStore(data_dir / "nudges" / "surfaced.json", {})


def load_surfaced(data_dir: Path) -> dict[str, Any]:
    """Nudges shown in earlier briefs. Kept between runs, so one never repeats."""
    return _surfaced_store(data_dir).load()


def save_surfaced(data_dir: Path, surfaced: dict[str, Any]) -> None:
    _surfaced_store(data_dir).save(surfaced)


def nudge_line(nudge: dict[str, Any], now: datetime) -> str:
    delta = now.date() - nudge["sent"].date()
    when = "today" if delta.days == 0 else "yesterday" if delta.days == 1 else nudge["sent"].strftime("%a")
    return (f"💬 **{nudge['sender_name']}** mentioned meeting up on Slack {when}, "
            f"but nothing is on your calendar yet")


# ---- meetings, laid out by code --------------------------------------------------

def _person(attendee: dict[str, Any]) -> str:
    """A readable name: the calendar's name, or one worked out from the address."""
    name = (attendee.get("name") or "").strip()
    if name and "@" not in name:
        return name
    local = (attendee.get("email") or "").split("@")[0]
    if not local or local.isdigit():
        return "a guest"
    return " ".join(part.capitalize() for part in re.split(r"[._-]+", local) if part)


def _guests(event: dict[str, Any], mine: set[str]) -> list[str]:
    """Everyone else in the meeting: not the organiser, and not the person the brief is for."""
    organizer = (event.get("organizer") or "").lower()
    out: list[str] = []
    for a in event.get("attendees") or []:
        email = (a.get("email") or "").lower()
        if email and (email == organizer or email in mine):
            continue
        person = _person(a)
        if person not in out:
            out.append(person)
    return out


def format_meetings(events: list[dict[str, Any]], me: Any = ()) -> str:
    """Meetings grouped by day: 'Mon 7 Dec', then one line per meeting with its time first.
    `me` lists the person's own addresses, which are left out of the guest names."""
    if not events:
        return ""
    mine = {m.lower() for m in me}
    lines: list[str] = []
    last_day = None
    for e in sorted(events, key=lambda e: e["start"]):
        start = datetime.fromisoformat(e["start"])
        day = f"{start:%a} {start.day} {start:%b}"
        if day != last_day:
            if lines:
                lines.append("")
            lines.append(f"**{day}**")
            last_day = day
        when = "All day" if e.get("all_day") else f"{start:%H:%M}–{datetime.fromisoformat(e['end']):%H:%M}"
        line = f"• **{when}**  {e['title']}"
        guests = _guests(e, mine)
        if guests:
            line += " — with " + ", ".join(guests[:4]) + (f" +{len(guests) - 4}" if len(guests) > 4 else "")
        if e.get("my_response") == "needsAction":
            line += " _(answer needed)_"
        elif e.get("my_response") == "declined":
            line += " _(declined)_"
        lines.append(line)
    return "\n".join(lines)


_BULLET = re.compile(r"^\s*(?:[-•*]\s+)+")
_HEADER = re.compile(r"^\s*\*\*(.+?)\*\*:?\s*$")
_NONE = re.compile(r"^(?:•\s*)?none\b", re.IGNORECASE)


def tidy(text: str, fixed: list[str]) -> str:
    """Tidy the written brief: one bullet style, no stray blank lines, and any optional section
    that only says 'none' removed. Sections in `fixed` keep their one-line 'None today.'"""
    blocks: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in text.splitlines():
        if re.fullmatch(r"\s*</?[a-z]+>\s*", line):
            continue  # stray block tags (<meetings>, <emails>) never belong in the brief
        if m := _HEADER.match(line):
            blocks.append((m.group(1), []))
        else:
            body = _BULLET.sub("", line).rstrip()
            blocks[-1][1].append(f"• {body}" if body and not _HEADER.match(line) and body != line.strip() else line.rstrip())
    out: list[str] = []
    for name, body in blocks:
        items = [b for b in body if b.strip()]
        if name is None:
            if items:
                out += items + [""]
            continue
        says_none = bool(items) and all(_NONE.match(b.strip().lstrip("• ").strip()) for b in items)
        if says_none and name not in fixed:
            continue  # an optional section with nothing in it
        if says_none:
            items = []  # a fixed section with nothing in it gets the one clean line
        out.append(f"**{name}**")
        out += [b.strip() if not b.startswith("•") else b for b in items] if items else [EMPTY_LINE]
        out += ["", "---", ""]  # a divider after every section
    collapsed = re.sub(r"\n---\s*$", "", "\n".join(out).rstrip())
    return re.sub(r"\n{3,}", "\n\n", collapsed) + "\n"


# ---- layout ----------------------------------------------------------------

def format_brief(sections: dict[str, Any], weekly: bool = False) -> str:
    """Render the layout. Daily: the three fixed sections always appear (one line when empty);
    any other section appears only when it has something in it. Weekly: only sections with data.
    `sections` maps a name to a string (for at-a-glance and quick action) or a list of bullets."""
    if weekly:
        names = WEEKLY_OPTIONAL
        fixed: list[str] = []
    else:
        names = DAILY_FIXED + DAILY_OPTIONAL
        fixed = DAILY_FIXED
    parts = []
    for name in names:
        value = sections.get(name)
        has_data = (isinstance(value, str) and value.strip()) or (isinstance(value, list) and value)
        if not has_data and name not in fixed:
            continue
        parts.append(f"**{name}**")
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
        elif isinstance(value, list) and value:
            parts += [f"• {item}" for item in value]
        else:
            parts.append(EMPTY_LINE)
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"


SYSTEM_PROMPT = """\
You write Gabe's briefing. Gabe is an executive assistant to one person.

Style: punchy, scannable, plain English. Short bullets. No filler, no repeated phrasing, no
database-style wording. Never mention data sources, tools, connections or sign-ins.

Always write these three sections, with these exact bold headers, in this order:
1. **Emails**: one line each: who, what, and what they need from the person.
2. **Today's meetings**: one line per meeting: time, title, who with, and anything to prepare.
   Show a timezone only when the meeting is in another one.
3. **Today's tasks**: overdue first, then due today, then the open checklist items as the person
   wrote them. No comment on any of them.
If one of these is empty, write one line: • None today.

Write these only when there is something to say, and leave the header out otherwise:
- **Today at a glance**: one sentence on the day's shape and the top priority.
- **Overdue** and **Due this week**, if they're not already under Today's tasks.
- **In case you missed it**: people who suggested meeting up on Slack. Use the lines you are
  given exactly. Never invent one.
- **Quick Action**: one offer to close the brief, as a single sentence.

Rules:
- Never write a section that would only say there is nothing.
- No "Watch list" section. No "Suggested owner", "Next step" or similar metadata lines.
- Hide raw email addresses and sender IDs unless they are needed to tell two people apart.
- Don't repeat an item under two sections.
- Use only the facts you are given. Don't invent any.
"""
