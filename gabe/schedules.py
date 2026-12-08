"""Recurring jobs: things Gabe does on a timetable ("check my email every half hour",
"every Monday at 9, chase overdue tasks").

Gabe sets them up with the `schedule_job` tools; the app (gabe/web) runs each one when it
is due, in its own conversation, under the same approval policy as any other job. Each run
starts with a fresh memory, so the instruction must stand on its own. A run that finds
nothing worth telling the user ends with NOTHING_TO_REPORT and stays quiet.

A job with `on_slack_message` also runs as soon as a Slack message arrives from someone else in
the user's watched conversations (gabe/slack_watch.py), on top of its timetable.

A job with `after_meetings` runs a few minutes after each meeting on the user's calendar ends
(gabe/meetings.py), optionally only for meetings whose title contains `meetings_matching`. Such a
job needs no timetable.

Schedules live in data/schedules.json. Times are in the company timezone.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from gabe.config import Config
from gabe.integrations._store import JsonStore
from gabe.tools.registry import Risk, Tool, schema

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MIN_INTERVAL = 5  # minutes
NOTHING_TO_REPORT = "NOTHING TO REPORT"

RUN_NOTE = """

(This is a scheduled run of "{name}", {when}. {last}{trigger}Nobody is watching it live. Do the job.
If there is nothing the user needs to know, reply with exactly: {quiet}
Otherwise lead with what needs their attention.)"""

_HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def store(cfg: Config) -> JsonStore:
    return JsonStore(cfg.data_dir / "schedules.json", {"schedules": []})


def company_tz(cfg: Config) -> ZoneInfo:
    return ZoneInfo(cfg.company.get("timezone") or "UTC")


def _clock(s: str) -> time:
    m = _HHMM.match(s.strip())
    if not m:
        raise ValueError(f"'{s}' isn't a time like 09:30.")
    return time(int(m.group(1)), int(m.group(2)))


def _window(between: str | None) -> tuple[time, time] | None:
    if not between:
        return None
    parts = [p.strip() for p in re.split(r"\s*[-–]\s*", between.strip())]
    if len(parts) != 2:
        raise ValueError(f"'{between}' isn't a time range like 08:00-18:00.")
    start, end = _clock(parts[0]), _clock(parts[1])
    if start >= end:
        raise ValueError("The time range has to start before it ends, on the same day.")
    return start, end


def _days(days: list[str] | None) -> list[str]:
    if not days:
        return list(DAYS)
    out = []
    for d in days:
        key = str(d).strip().lower()[:3]
        if key not in DAYS:
            raise ValueError(f"'{d}' isn't a day of the week.")
        if key not in out:
            out.append(key)
    return sorted(out, key=DAYS.index)


def normalise(every_minutes: int | None, at: str | None, days: list[str] | None,
              between: str | None, event_only: bool = False) -> dict[str, Any]:
    """Check a timetable and return it in stored form. Raises ValueError with a readable reason.
    With `event_only`, no timetable is fine: the job only runs when its event happens."""
    if event_only and every_minutes is None and not at:
        if between:
            raise ValueError("`between` only applies to every_minutes.")
        return {"every_minutes": None, "at": None, "days": _days(days), "between": None}
    if (every_minutes is None) == (not at):
        raise ValueError("Give either every_minutes (repeat through the day) or at (once a day), not both.")
    if every_minutes is not None:
        every_minutes = int(every_minutes)
        if every_minutes < MIN_INTERVAL:
            raise ValueError(f"The shortest interval is {MIN_INTERVAL} minutes.")
        if every_minutes > 7 * 24 * 60:
            raise ValueError("The longest interval is a week; use `at` and `days` instead.")
        window = _window(between)
        return {"every_minutes": every_minutes, "at": None, "days": _days(days),
                "between": f"{window[0]:%H:%M}-{window[1]:%H:%M}" if window else None}
    if between:
        raise ValueError("`between` only applies to every_minutes.")
    return {"every_minutes": None, "at": f"{_clock(at):%H:%M}", "days": _days(days), "between": None}


def has_timetable(s: dict[str, Any]) -> bool:
    return bool(s.get("at") or s.get("every_minutes"))


def next_after(s: dict[str, Any], now: datetime) -> datetime | None:
    """When schedule `s` next runs, strictly after `now` (tz-aware, company timezone). None for a
    job that only runs on an event."""
    if not has_timetable(s):
        return None
    tz = now.tzinfo
    days = s.get("days") or DAYS
    if s.get("at"):
        t = _clock(s["at"])
        candidate = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        while DAYS[candidate.weekday()] not in days:
            candidate += timedelta(days=1)
        return candidate
    window = _window(s.get("between"))
    candidate = (now + timedelta(minutes=s["every_minutes"])).replace(second=0, microsecond=0)
    if DAYS[candidate.weekday()] in days and (window is None or window[0] <= candidate.time() < window[1]):
        return candidate
    # Outside the allowed days or hours: the next time the window opens.
    opens = window[0] if window else time(0)
    for d in range(8):
        day = candidate.date() + timedelta(days=d)
        start = datetime.combine(day, opens, tzinfo=tz)
        if start >= candidate and DAYS[day.weekday()] in days:
            return start
    raise ValueError("This schedule never runs.")  # unreachable: days is never empty


def _meetings_part(s: dict[str, Any]) -> str:
    match = (s.get("meetings_matching") or "").strip()
    return f"after each meeting with “{match}” in its title" if match else "after each meeting"


def describe(s: dict[str, Any]) -> str:
    """'every 30 minutes, 08:00-18:00, Mon-Fri' / 'at 09:00, every day' / 'after each meeting'."""
    if not has_timetable(s):
        parts = [_meetings_part(s)] if s.get("after_meetings") else []
        if s.get("on_slack_message"):
            parts.append("when a Slack message arrives")
        out = " and ".join(parts) or "only when run by hand"
        return out[:1].upper() + out[1:]
    days = s.get("days") or DAYS
    if days == DAYS:
        on = "every day"
    elif days == DAYS[:5]:
        on = "weekdays"
    elif days == DAYS[5:]:
        on = "weekends"
    else:
        on = ", ".join(d.capitalize() for d in days)
    if s.get("at"):
        return f"at {s['at']}, {on}"
    n = s["every_minutes"]
    every = (f"every {n // 60} hours" if n % 60 == 0 and n > 60 else "every hour" if n == 60
             else f"every {n} minutes")
    out = ", ".join(x for x in (every, s.get("between"), on) if x)
    out += ", and when a Slack message arrives" if s.get("on_slack_message") else ""
    return out + (f", and {_meetings_part(s)}" if s.get("after_meetings") else "")


def run_prompt(s: dict[str, Any], trigger: str = "") -> str:
    last = f"The previous run was at {s['last_run'][:16].replace('T', ' ')}. " if s.get("last_run") else ""
    return s["instruction"] + RUN_NOTE.format(name=s["name"], when=describe(s), last=last,
                                              trigger=f"{trigger} " if trigger else "", quiet=NOTHING_TO_REPORT)


def on_slack(cfg: Config) -> list[dict[str, Any]]:
    """Active schedules that run when a Slack message arrives."""
    return [dict(s) for s in store(cfg).load()["schedules"] if s.get("on_slack_message") and not s.get("paused")]


def on_meetings(cfg: Config) -> list[dict[str, Any]]:
    """Active schedules that run after a meeting ends."""
    return [dict(s) for s in store(cfg).load()["schedules"] if s.get("after_meetings") and not s.get("paused")]


def is_quiet(answer: str) -> bool:
    return answer.strip().strip(".").upper().startswith(NOTHING_TO_REPORT)


def _now(cfg: Config) -> datetime:
    return datetime.now(company_tz(cfg))


def _public(s: dict[str, Any]) -> dict[str, Any]:
    return {**s, "when": describe(s)}


def _check_member(cfg: Config, member: str | None) -> str | None:
    """A team member a job is given to, checked (None: Gabe runs it)."""
    member = (member or "").strip() or None
    if member is None:
        return None
    team = cfg.team()
    if team.get(member) is None:
        ids = ", ".join(m.id for m in team.members if team.is_working(m.id)) or "nobody yet"
        raise ValueError(f"'{member}' isn't on the team ({ids}).")
    return member


def create(cfg: Config, name: str, instruction: str, every_minutes: int | None = None, at: str | None = None,
           days: list[str] | None = None, between: str | None = None, created_by: str = "",
           member: str | None = None, on_slack_message: bool = False, after_meetings: bool = False,
           meetings_matching: str | None = None) -> dict[str, Any]:
    if not instruction.strip():
        raise ValueError("Say what to do on each run.")
    member = _check_member(cfg, member)
    timing = normalise(every_minutes, at, days, between, event_only=bool(after_meetings or on_slack_message))
    now = _now(cfg)
    s = {"id": uuid.uuid4().hex[:8], "name": (name.strip() or instruction.strip())[:60], "instruction": instruction.strip(),
         **timing, "paused": False, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "created_by": created_by, "last_run": None, "runs": 0, "session_id": None, "member": member,
         "on_slack_message": bool(on_slack_message), "after_meetings": bool(after_meetings),
         "meetings_matching": (meetings_matching or "").strip() or None}
    nxt = next_after(s, now)
    s["next_run"] = nxt.isoformat(timespec="seconds") if nxt else None
    store(cfg).update(lambda d: d["schedules"].append(s))
    return _public(s)


def list_all(cfg: Config) -> list[dict[str, Any]]:
    return [_public(s) for s in store(cfg).load()["schedules"]]


def update(cfg: Config, id: str, **changes: Any) -> dict[str, Any]:
    """Change a schedule. Timing fields given replace the timetable (the rest keep theirs)."""
    def upd(d):
        s = next((x for x in d["schedules"] if x["id"] == id), None)
        if s is None:
            raise KeyError(f"No schedule with id {id}.")
        if changes.get("on_slack_message") is not None:
            s["on_slack_message"] = bool(changes["on_slack_message"])
        if changes.get("after_meetings") is not None:
            s["after_meetings"] = bool(changes["after_meetings"])
        if changes.get("meetings_matching") is not None:
            s["meetings_matching"] = str(changes["meetings_matching"]).strip() or None
        event_only = bool(s.get("after_meetings") or s.get("on_slack_message"))
        timing_keys = ("every_minutes", "at", "days", "between")
        if any(changes.get(k) is not None for k in timing_keys) or (not event_only and not has_timetable(s)):
            every, at = changes.get("every_minutes"), changes.get("at")
            if every is None and at is None:
                every, at = s.get("every_minutes"), s.get("at")
            between = changes.get("between") if changes.get("between") is not None else (s.get("between") if every else None)
            s.update(normalise(every, at, changes.get("days") or s.get("days"), between or None, event_only))
            nxt = next_after(s, _now(cfg))
            s["next_run"] = nxt.isoformat(timespec="seconds") if nxt else None
        for k in ("name", "instruction"):
            if changes.get(k):
                s[k] = str(changes[k]).strip()
        if changes.get("member") is not None:  # "" or "chief" hands it back to Gabe
            new = None if changes["member"] in ("", "chief") else _check_member(cfg, changes["member"])
            if new != s.get("member"):
                s["member"], s["session_id"] = new, None  # a new owner gets its own conversation
        if changes.get("paused") is not None:
            was = s.get("paused")
            s["paused"] = bool(changes["paused"])
            if was and not s["paused"]:  # resuming: no burst of catch-up for the paused time
                nxt = next_after(s, _now(cfg))
                s["next_run"] = nxt.isoformat(timespec="seconds") if nxt else None
        return _public(s)

    return store(cfg).update(upd)


def remove(cfg: Config, id: str) -> dict[str, Any]:
    def upd(d):
        s = next((x for x in d["schedules"] if x["id"] == id), None)
        if s is None:
            raise KeyError(f"No schedule with id {id}.")
        d["schedules"].remove(s)
        return s

    return store(cfg).update(upd)


def claim_due(cfg: Config, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every active schedule that is due, each moved on to its next run (so a run that fails
    or is skipped never fires again in a loop). Missed runs (app closed) catch up once."""
    now = now or _now(cfg)

    def upd(d):
        out = []
        for s in d["schedules"]:
            if s.get("paused") or not s.get("next_run") or datetime.fromisoformat(s["next_run"]) > now:
                continue
            s["last_run_due"] = s["next_run"]
            nxt = next_after(s, now)
            s["next_run"] = nxt.isoformat(timespec="seconds") if nxt else None
            out.append(dict(s))
        return out

    return store(cfg).update(upd)


def record_run(cfg: Config, id: str, session_id: str | None, ran: bool, now: datetime | None = None) -> None:
    now = now or _now(cfg)

    def upd(d):
        for s in d["schedules"]:
            if s["id"] == id:
                if session_id:
                    s["session_id"] = session_id
                if ran:
                    s["last_run"] = now.isoformat(timespec="seconds")
                    s["runs"] = s.get("runs", 0) + 1
                else:
                    s["skipped"] = s.get("skipped", 0) + 1
    store(cfg).update(upd)


# ---------------------------------------------------------------------------
# Gabe's tools

_TIMING = {
    "every_minutes": {"type": "integer", "minimum": MIN_INTERVAL,
                      "description": "Repeat every N minutes (e.g. 30). Use this or `at`."},
    "at": {"type": "string", "description": "Run once a day at this time, HH:MM 24-hour. Use this or `every_minutes`."},
    "days": {"type": "array", "items": {"type": "string", "enum": DAYS},
             "description": "Days it runs on. Leave out for every day."},
    "between": {"type": "string",
                "description": "With every_minutes only: hours it runs in, HH:MM-HH:MM (e.g. 08:00-18:00)."},
    "on_slack_message": {"type": "boolean",
                         "description": "Also run within seconds whenever someone sends a message in the user's "
                                        "watched Slack (DMs, group DMs, watched channels), on top of the timetable. "
                                        "Use it for anything that should respond to Slack straight away."},
    "after_meetings": {"type": "boolean",
                       "description": "Run a few minutes after each meeting on the user's calendar ends (meetings "
                                      "with other people, not declined ones). The run is told which meeting it was. "
                                      "Use it for after-meeting work: notes, action items, recaps. Needs no timetable."},
    "meetings_matching": {"type": "string",
                          "description": "With after_meetings: only meetings whose title contains this text "
                                         "(e.g. 'Leadership'). Leave out for every meeting."},
}


def schedule_tools(cfg: Config, created_by: str) -> list[Tool]:
    team = cfg.team()
    members = sorted(m.id for m in team.members if team.is_working(m.id))
    assign = {"assign_to": {"type": "string", **({"enum": members} if members else {}),
                            "description": "Team member who owns this as a standing duty and runs it on its own "
                                           "(id). Leave out to run it yourself. Give recurring work to the member "
                                           "whose job it is."}}

    def schedule_job(name: str, instruction: str, every_minutes: int | None = None, at: str | None = None,
                     days: list[str] | None = None, between: str | None = None, assign_to: str | None = None,
                     on_slack_message: bool = False, after_meetings: bool = False,
                     meetings_matching: str | None = None):
        try:
            s = create(cfg, name, instruction, every_minutes, at, days, between, created_by=created_by,
                       member=assign_to, on_slack_message=on_slack_message, after_meetings=after_meetings,
                       meetings_matching=meetings_matching)
        except ValueError as e:
            return f"Not scheduled: {e}"
        who = f" {team.get(s['member']).name} runs it." if s.get("member") else ""
        first = f" First run: {s['next_run']}." if s.get("next_run") else ""
        return {**s, "note": f"Scheduled: {s['when']} (company timezone).{first}{who}"}

    def list_schedules():
        return list_all(cfg) or "No recurring jobs."

    def update_schedule(id: str, assign_to: str | None = None, **changes):
        try:
            return update(cfg, id, member=assign_to, **changes)
        except (KeyError, ValueError) as e:
            return str(e).strip("'\"")

    def cancel_schedule(id: str):
        try:
            s = remove(cfg, id)
        except KeyError as e:
            return str(e).strip("'\"")
        return f"Cancelled '{s['name']}'."

    return [
        Tool(
            name="schedule_job",
            description=(
                "Set up a recurring job that runs on a timetable, e.g. 'check my email every half hour' "
                "or 'every Monday at 9, chase overdue tasks'. Use it whenever the user wants something "
                "done repeatedly or at set times, and to give a team member a standing duty it runs on its "
                "own (assign_to). Set it up yourself, don't delegate the setting up. Each run starts "
                "fresh without this conversation, so write `instruction` as a complete, standalone "
                "request (what to do, what counts as worth reporting). Runs are quiet when there's "
                "nothing to report. Times are in the company timezone. For work that should respond to Slack "
                "as messages come in, set on_slack_message: it then runs within seconds of a new message. For work after "
                "meetings (notes, action items, recaps), set after_meetings; such a job needs no timetable. "
                "Runs while the Gabe app is open; "
                "a missed run happens once when it next opens."
            ),
            input_schema=schema(
                {"name": {"type": "string", "description": "Short name, e.g. 'Email check'."},
                 "instruction": {"type": "string", "description": "What to do on every run, standalone."},
                 **_TIMING, **assign},
                required=["name", "instruction"],
            ),
            handler=schedule_job, risk=Risk.WRITE, integration="schedules",
        ),
        Tool(
            name="list_schedules",
            description="List recurring jobs: what each does, when it runs, next run, and whether it's paused.",
            input_schema=schema({}), handler=list_schedules, risk=Risk.READ, integration="schedules",
        ),
        Tool(
            name="update_schedule",
            description=("Change a recurring job: pause or resume it, change what it does, who runs it, or "
                         "when it runs. Look up its id with list_schedules."),
            input_schema=schema(
                {"id": {"type": "string"}, "paused": {"type": "boolean"}, "name": {"type": "string"},
                 "instruction": {"type": "string"}, **_TIMING,
                 "assign_to": {"type": "string", "description": "Hand it to this team member (id), or 'chief' to run it yourself."}},
                required=["id"],
            ),
            handler=update_schedule, risk=Risk.WRITE, integration="schedules",
        ),
        Tool(
            name="cancel_schedule",
            description="Stop and delete a recurring job. Look up its id with list_schedules.",
            input_schema=schema({"id": {"type": "string"}}, required=["id"]),
            handler=cancel_schedule, risk=Risk.WRITE, integration="schedules",
        ),
    ]
