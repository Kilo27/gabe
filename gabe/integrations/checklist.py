"""A personal checklist: the things a person means to do, in their own words.

Gabe keeps the list for them. Items come from what the person says, or from notes they asked
Gabe to read. The person checks things off when they choose to. Gabe never marks things undone
and never comments on what is or isn't done: the list is theirs, and Gabe just helps keep it.
Weeks are kept so the list can show what is carried over, with no judgement attached.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from gabe.integrations._store import JsonStore
from gabe.tools.registry import Risk, ToolRegistry, schema


def week_label(now: datetime) -> str:
    year, week, _ = now.isocalendar()
    return f"{year}-W{week:02d}"


def _tidy(text) -> str:
    return " ".join(str(text).split())


def add_items(data: dict, texts: list[str], now: datetime, source_note: str | None = None) -> list[str]:
    """Add items, skipping blanks and anything already open on the list."""
    open_texts = {i["text"].lower() for i in data["items"] if not i.get("done")}
    added = []
    for raw in texts:
        text = _tidy(raw)
        if not text or text.lower() in open_texts:
            continue
        open_texts.add(text.lower())
        item = {"id": uuid.uuid4().hex[:8], "text": text, "week": week_label(now),
                "added": now.isoformat(timespec="minutes"), "done": None}
        if source_note:
            item["from"] = _tidy(source_note)
        data["items"].append(item)
        added.append(text)
    return added


def _matches(data: dict, query: str, want_done: bool) -> list[dict]:
    q = _tidy(query).lower()
    if not q:
        return []
    pool = [i for i in data["items"] if bool(i.get("done")) == want_done]
    by_id = [i for i in pool if i["id"] == q]
    return by_id or [i for i in pool if q in i["text"].lower()]


def _one(data: dict, query: str, want_done: bool) -> tuple[dict | None, str | None]:
    found = _matches(data, query, want_done)
    if not found:
        return None, f"Nothing on your checklist matches '{_tidy(query)}'."
    if len(found) > 1:
        options = "; ".join(f"{i['text']} ({i['id']})" for i in found)
        return None, f"More than one item matches: {options}. Which one?"
    return found[0], None


def check(data: dict, query: str, now: datetime) -> str:
    item, problem = _one(data, query, want_done=False)
    if problem:
        return problem
    item["done"] = now.isoformat(timespec="minutes")
    return f"Checked off: {item['text']}."


def uncheck(data: dict, query: str) -> str:
    item, problem = _one(data, query, want_done=True)
    if problem:
        return problem
    item["done"] = None
    return f"Unchecked: {item['text']}."


def remove(data: dict, query: str) -> str:
    item, problem = _one(data, query, want_done=False)
    if problem is None:
        data["items"] = [i for i in data["items"] if i["id"] != item["id"]]
        return f"Removed: {item['text']}."
    item, problem = _one(data, query, want_done=True)
    if problem:
        return problem
    data["items"] = [i for i in data["items"] if i["id"] != item["id"]]
    return f"Removed: {item['text']}."


def _line(item: dict) -> str:
    box = "[x]" if item.get("done") else "[ ]"
    suffix = f" ({item['from']})" if item.get("from") else ""
    return f"- {box} {item['text']}{suffix}"


def render(data: dict, now: datetime) -> str:
    this_week = week_label(now)
    items = data["items"]
    open_now = [i for i in items if not i.get("done") and i["week"] == this_week]
    carried = [i for i in items if not i.get("done") and i["week"] != this_week]
    done_now = [i for i in items if i.get("done") and i["week"] == this_week]
    if not (open_now or carried or done_now):
        return "Your checklist is empty. Tell me what to add, or ask me to make one from your notes."
    parts = [f"**Your checklist, {this_week}**"]
    if open_now:
        parts += ["", "**To do**"] + [_line(i) for i in open_now]
    if done_now:
        parts += ["", "**Done this week**"] + [_line(i) for i in done_now]
    if carried:
        parts += ["", "**Carried over from earlier weeks**"] + [_line(i) for i in carried]
    return "\n".join(parts)


def setup(registry: ToolRegistry, ctx) -> None:
    from zoneinfo import ZoneInfo

    from gabe.briefing import company_tz

    store = JsonStore(ctx.path("checklist.json"), {"items": []})
    tz: ZoneInfo = company_tz(ctx.config)

    @registry.add(
        "checklist_show",
        "Show the person's checklist: what is to do this week, what they've done this week, and what "
        "was carried over. Show it as it is. Don't add comments about what is or isn't done.",
        schema({}, []),
        Risk.READ,
        "checklist",
    )
    def checklist_show() -> str:
        from datetime import datetime as dt

        return render(store.load(), dt.now(tz))

    @registry.add(
        "checklist_update",
        "Change the person's checklist. Adding to the checklist only stores the words: it starts no work. "
        "Use 'add' when they ask to add things: put each item in `items` exactly as they wrote it, with no "
        "owner, due date or extra detail, and don't delegate or act on any of it. "
        "Use 'from_notes' with the source in `source_note` when the items "
        "come from notes you were asked to read. Use 'done' when they check something off, 'undo' to "
        "uncheck it, and 'remove' to delete an item. `match` is the item's text or id.",
        schema(
            {
                "action": {"type": "string", "enum": ["add", "from_notes", "done", "undo", "remove"]},
                "items": {"type": "array", "items": {"type": "string"}},
                "source_note": {"type": "string", "description": "Where the items came from, e.g. 'Meeting notes: Monday all hands'."},
                "match": {"type": "string", "description": "The item's text or id, for done, undo or remove."},
            },
            ["action"],
        ),
        Risk.WRITE,
        "checklist",
    )
    def checklist_update(action: str, items: list[str] | None = None, source_note: str | None = None,
                         match: str | None = None) -> str:
        from datetime import datetime as dt

        now = dt.now(tz)
        if action in ("add", "from_notes"):
            note = source_note if action == "from_notes" else None
            added = store.update(lambda d: add_items(d, items or [], now, note))
            if not added:
                return "Nothing new to add. Those items are already on the checklist."
            return "Added to your checklist:\n" + "\n".join(f"- [ ] {t}" for t in added)
        if not match:
            return f"'{action}' needs the item's text or id in `match`."
        handler = {"done": lambda d: check(d, match, now), "undo": lambda d: uncheck(d, match),
                   "remove": lambda d: remove(d, match)}.get(action)
        if handler is None:
            return f"Unknown action '{action}'."
        return store.update(handler)
