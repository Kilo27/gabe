"""The FAQ learning from what it couldn't answer.

When the bot has no answer, two things can close the gap:

- A person writes the answer in the app. It's saved to the FAQ (the "Team answers" document)
  and, if they choose, posted in the customer's Slack thread.
- A person on the team answers in the thread themselves. The bot notes their reply so the app
  can offer it as a new FAQ entry.

What happened to each question is kept in data/faq/followups.json, keyed by the question's
id in the questions log; the log itself is append-only and never rewritten.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from gabe.integrations._store import JsonStore

TEAM_DOC = "Team answers.json"
MAX_REPLIES = 10  # team replies kept per question
LOOKBACK = 500  # how far back in the questions log a thread reply is matched to its question

_doc_lock = threading.Lock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def add_team_answer(folder: Path, question: str, answer: str) -> str:
    """Save a question and its answer to the Team answers document, replacing the answer when
    that question is already there. Returns the document's name. A JSON list keeps any text
    the team writes intact (no line can be mistaken for a heading or a new question)."""
    question, answer = question.strip(), answer.strip()
    if not question or not answer:
        raise ValueError("Write the question and the answer.")
    path = folder / TEAM_DOC
    with _doc_lock:
        items: list[dict[str, Any]] = []
        if path.exists():
            try:
                items = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as e:
                raise ValueError(f"{TEAM_DOC} can't be read, so nothing was added to it.") from e
            if not isinstance(items, list):
                raise ValueError(f"{TEAM_DOC} isn't a list of questions, so nothing was added to it.")
        key = question.casefold()
        for item in items:
            if isinstance(item, dict) and str(item.get("question", "")).strip().casefold() == key:
                item.update(answer=answer, updated=now())
                break
        else:
            items.append({"question": question, "answer": answer, "added": now()})
        folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name("." + TEAM_DOC + ".tmp")
        tmp.write_text(json.dumps(items, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(path)
    return TEAM_DOC


class Followups:
    """What happened after the bot couldn't answer: team replies in the thread, and the answer
    a person wrote in the app."""

    def __init__(self, data_dir: Path) -> None:
        self.store = JsonStore(data_dir / "faq" / "followups.json", {"questions": {}})

    def all(self) -> dict[str, dict[str, Any]]:
        return self.store.load()["questions"]

    def team_reply(self, question_id: str, *, user: str, user_name: str, text: str, ts: str) -> None:
        def add(d):
            rec = d["questions"].setdefault(question_id, {})
            replies = rec.setdefault("team_replies", [])
            if any(r.get("ts") == ts for r in replies):
                return
            replies.append({"user": user, "user_name": user_name, "text": text, "ts": ts})
            del replies[:-MAX_REPLIES]
        self.store.update(add)

    def resolve(self, question_id: str, **info: Any) -> dict[str, Any]:
        """Record what a person did about a question. `posted` and `saved` only ever turn on:
        answering again without posting keeps the record that it was posted before."""
        def upd(d):
            rec = d["questions"].setdefault(question_id, {})
            old = rec.get("resolved") or {}
            rec["resolved"] = {**old, **info, "posted": bool(old.get("posted") or info.get("posted")),
                               "saved": bool(old.get("saved") or info.get("saved")), "ts": now()}
            return rec["resolved"]
        return self.store.update(upd)


def unanswered_in_thread(questions: list[dict[str, Any]], channel: str, thread_ts: str) -> dict[str, Any] | None:
    """The question the bot couldn't answer that started this thread, if any (newest first)."""
    return next((q for q in questions if q.get("outcome") == "unanswered" and q.get("channel") == channel
                 and q.get("thread_ts") == thread_ts and q.get("id")), None)
