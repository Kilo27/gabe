"""Task and follow-up tracking with owners, due dates and status."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from gabe.integrations._store import JsonStore
from gabe.snooze import is_snoozed, until
from gabe.tools.registry import Risk, ToolRegistry, schema

STATUSES = ["open", "in_progress", "blocked", "done", "cancelled"]


def setup(registry: ToolRegistry, ctx) -> None:
    store = JsonStore(ctx.path("tasks.json"), {"tasks": []})
    tz = ZoneInfo(ctx.config.company.get("timezone") or "UTC")

    @registry.add(
        "create_task",
        "Create a task or follow-up. Every commitment someone makes should become a task "
        "with an owner and, where known, a due date.",
        schema(
            {
                "title": {"type": "string"},
                "owner": {"type": "string", "description": "Who is responsible."},
                "due": {"type": "string", "description": "Due date, ISO format YYYY-MM-DD."},
                "notes": {"type": "string"},
                "project": {"type": "string"},
            },
            required=["title", "owner"],
        ),
        Risk.WRITE,
        "tasks",
    )
    def create_task(title: str, owner: str, due: str | None = None, notes: str = "", project: str = ""):
        task = {
            "id": uuid.uuid4().hex[:8],
            "title": title,
            "owner": owner,
            "due": due,
            "notes": notes,
            "project": project,
            "status": "open",
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        store.update(lambda d: d["tasks"].append(task))
        return task

    @registry.add(
        "list_tasks",
        "List tasks, optionally filtered by owner, status or project. Results are sorted by due date. "
        "Snoozed tasks are left out until their snooze ends, unless include_snoozed is set.",
        schema(
            {
                "owner": {"type": "string"},
                "status": {"type": "string", "enum": STATUSES + ["active"]},
                "project": {"type": "string"},
                "include_snoozed": {"type": "boolean"},
            },
            required=[],
        ),
        Risk.READ,
        "tasks",
    )
    def list_tasks(owner: str | None = None, status: str | None = "active", project: str | None = None,
                   include_snoozed: bool = False):
        tasks = store.load()["tasks"]
        if not include_snoozed:
            now = datetime.now(tz)
            tasks = [t for t in tasks if not is_snoozed(t, now)]
        if owner:
            tasks = [t for t in tasks if t["owner"].lower() == owner.lower()]
        if status == "active":
            tasks = [t for t in tasks if t["status"] in ("open", "in_progress", "blocked")]
        elif status:
            tasks = [t for t in tasks if t["status"] == status]
        if project:
            tasks = [t for t in tasks if t.get("project", "").lower() == project.lower()]
        tasks.sort(key=lambda t: t.get("due") or "9999")
        return tasks or "No matching tasks."

    @registry.add(
        "update_task",
        "Update a task's status, owner, due date or notes, or snooze it until a day.",
        schema(
            {
                "id": {"type": "string"},
                "status": {"type": "string", "enum": STATUSES},
                "owner": {"type": "string"},
                "due": {"type": "string"},
                "notes": {"type": "string", "description": "Replaces existing notes."},
                "snooze_until": {"type": "string", "description": "Hide the task until this day (YYYY-MM-DD); "
                                                                  "an empty string brings it back now."},
            },
            required=["id"],
        ),
        Risk.WRITE,
        "tasks",
    )
    def update_task(id: str, snooze_until: str | None = None, **changes):
        if snooze_until is not None:
            try:
                changes["snoozed_until"] = until(snooze_until, tz)
            except ValueError as e:
                return str(e)

        def upd(d):
            for t in d["tasks"]:
                if t["id"] == id:
                    t.update({k: v for k, v in changes.items() if v is not None or k == "snoozed_until"})
                    return t
            return None

        return store.update(upd) or f"No task with id {id}."

    # What other people owe the user is follow-up tracking too (gabe/waiting.py).
    from gabe.waiting import waiting_tools

    for t in waiting_tools(ctx.config):
        registry.register(t)
