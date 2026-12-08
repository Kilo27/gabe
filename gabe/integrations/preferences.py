"""What a person has chosen Gabe may use, set when they first talk to Gabe.

The first time someone uses Gabe they can take the full daily brief as it is, or personalise
it: say yes or no to each source (their calendar, email, Slack plans, Slack messages) and pick
which email to show. The weekly brief is only scheduled if they ask for it. They also choose how
briefs reach them: by email (the default) or in chat. Sources they haven't turned on are not read
for them. Choices are kept per person, in the data folder, never in the shared config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gabe.integrations._store import JsonStore
from gabe.tools.registry import Risk, ToolRegistry, schema

SOURCES: dict[str, str] = {
    "calendar": "your calendar (meetings in the brief)",
    "email": "your email (your inbox in the brief)",
    "slack_plans": "Slack plans: messages that say coffee, lunch, dinner or meet",
    "slack_messages": "all your Slack messages",
}

# The full brief turns on the two sources it already uses. The rest need a yes.
DEFAULTS: dict[str, bool] = {"calendar": True, "email": True, "slack_plans": False,
                             "slack_messages": False}

# Which email the brief shows: read, unread, both, or none (hide the inbox entirely).
EMAIL_MODES = ("read", "unread", "both", "none")
DEFAULT_EMAIL_MODE = "read"

# How briefs reach the person. Unset until they choose; email is what happens if they never do.
DELIVERY_MODES = ("email", "chat")

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_WEEKLY = {"on": False, "day": "fri"}


def prefs_path(data_dir: Path) -> Path:
    return data_dir / "preferences" / "preferences.json"


def _fresh() -> dict[str, Any]:
    return {"onboarded": False, "sources": dict(DEFAULTS), "email_mode": DEFAULT_EMAIL_MODE,
            "weekly": dict(DEFAULT_WEEKLY), "delivery": None}


def load_prefs(data_dir: Path) -> dict[str, Any]:
    """The saved choices, or the defaults if the person hasn't chosen yet."""
    saved = JsonStore(prefs_path(data_dir), _fresh()).load()
    mode = saved.get("email_mode", DEFAULT_EMAIL_MODE)
    delivery = saved.get("delivery")
    return {
        "onboarded": bool(saved.get("onboarded")),
        "sources": {**DEFAULTS, **(saved.get("sources") or {})},
        "email_mode": mode if mode in EMAIL_MODES else DEFAULT_EMAIL_MODE,
        "weekly": {**DEFAULT_WEEKLY, **(saved.get("weekly") or {})},
        "delivery": delivery if delivery in DELIVERY_MODES else None,
    }


def enabled(data_dir: Path, source: str) -> bool:
    return bool(load_prefs(data_dir)["sources"].get(source, False))


def email_mode(data_dir: Path) -> str:
    return load_prefs(data_dir)["email_mode"]


def describe(prefs: dict[str, Any]) -> str:
    lines = [f"Setup {'done' if prefs['onboarded'] else 'not finished yet'}."]
    for key, label in SOURCES.items():
        lines.append(f"- {'on' if prefs['sources'].get(key) else 'off'}: {label} ({key})")
    lines.append(f"- Email shown in the brief: {prefs['email_mode']} "
                 f"(choices: {', '.join(EMAIL_MODES)})")
    weekly = prefs["weekly"]
    lines.append(f"- Weekly brief: {'scheduled for ' + weekly['day'] if weekly['on'] else 'not scheduled (written only when asked)'}")
    delivery = prefs.get("delivery")
    lines.append(f"- Briefs delivered: {delivery if delivery else 'not chosen yet (ask the person: email or chat)'}"
                 f" (choices: {', '.join(DELIVERY_MODES)})")
    return "\n".join(lines)


def setup(registry: ToolRegistry, ctx) -> None:
    store = JsonStore(prefs_path(ctx.data_dir), _fresh())

    @registry.add(
        "preferences_show",
        "Show what the person has chosen Gabe may use, and whether they've finished setting it up. "
        "If setup isn't finished, ask the person once, in plain words: do they want the full daily brief "
        "as it is, or to personalise it? If they personalise, go through each source one at a time "
        "(calendar, email, Slack plans, Slack messages), and which email to show (read, unread, both or "
        "none). Don't ask about the weekly brief: it's only scheduled when the person asks for it. "
        "Record each answer with preferences_set. Ask again only if they bring it up.",
        schema({}, []),
        Risk.READ,
        "preferences",
    )
    def preferences_show() -> str:
        return describe(load_prefs(ctx.data_dir))

    @registry.add(
        "preferences_set",
        "Record the person's choices. action 'full' takes the full brief as it is (sources and email "
        "as their defaults) and finishes setup. action 'set' turns one source on or off (source and on). "
        "action 'email' sets which email to show (value: read, unread, both or none). action 'delivery' "
        "sets how briefs reach them (value: email or chat); ask them first when it hasn't been chosen. "
        "action 'weekly' schedules the weekly brief (on true, and the day such as 'fri') or cancels it "
        "(on false). Only use 'weekly' when the person asks for the weekly brief to be scheduled, or asks "
        "for it to stop; never on your own. action 'finish' marks setup as done.",
        schema(
            {
                "action": {"type": "string", "enum": ["full", "set", "email", "delivery", "weekly", "finish"]},
                "source": {"type": "string", "enum": list(SOURCES)},
                "on": {"type": "boolean"},
                "value": {"type": "string", "enum": list(EMAIL_MODES) + list(DELIVERY_MODES)},
                "day": {"type": "string", "enum": list(DAYS)},
            },
            ["action"],
        ),
        Risk.WRITE,
        "preferences",
    )
    def preferences_set(action: str, source: str | None = None, on: bool | None = None,
                        value: str | None = None, day: str | None = None) -> str:
        def change(data: dict[str, Any]) -> str:
            if action == "full":
                data.update(sources=dict(DEFAULTS), email_mode=DEFAULT_EMAIL_MODE,
                            weekly=dict(DEFAULT_WEEKLY), onboarded=True)
            elif action == "set":
                if source not in SOURCES or on is None:
                    return "'set' needs a source from the list and on (true or false)."
                data.setdefault("sources", dict(DEFAULTS))[source] = bool(on)
            elif action == "email":
                if value not in EMAIL_MODES:
                    return f"'email' needs one of: {', '.join(EMAIL_MODES)}."
                data["email_mode"] = value
            elif action == "delivery":
                if value not in DELIVERY_MODES:
                    return f"'delivery' needs one of: {', '.join(DELIVERY_MODES)}."
                data["delivery"] = value
            elif action == "weekly":
                if on is None:
                    return "'weekly' needs on (true or false)."
                data["weekly"] = {"on": bool(on), "day": day if day in DAYS else DEFAULT_WEEKLY["day"]}
            elif action == "finish":
                data["onboarded"] = True
            else:
                return f"Unknown action '{action}'."
            return describe({"onboarded": bool(data.get("onboarded")),
                             "sources": {**DEFAULTS, **data.get("sources", {})},
                             "email_mode": data.get("email_mode", DEFAULT_EMAIL_MODE),
                             "weekly": {**DEFAULT_WEEKLY, **data.get("weekly", {})},
                             "delivery": data.get("delivery")})

        return store.update(change)
