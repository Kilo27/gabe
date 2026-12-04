"""Approve from Slack: Gabe's own Slack app sends the person it works for a direct message for
each approval waiting in the app, with Approve and Say no buttons.

- Only the user whose Slack token Gabe has (the owner) gets these, and only their button presses
  count: a press by anyone else is refused, even if the message was forwarded.
- A decision made in the app updates the Slack message; a press on something already decided
  says so and changes nothing.
- Questions aren't sent: they need a typed answer in the app.

The message shows the full action (recipients, subject and text of an email, say), so approving
in Slack is as informed as approving in the app. Buttons need Interactivity turned on in the
Slack app (it is in Gabe's manifest; older apps: Interactivity & Shortcuts → On).
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from gabe.integrations._store import JsonStore

log = logging.getLogger("gabe.slack")

APPROVE, REJECT = "gabe_approve", "gabe_reject"
DECIDER = "You (Slack)"
MAX_TEXT = 2800  # Slack section text is capped at 3000 characters

LABELS = {"to": "To", "cc": "Cc", "subject": "Subject", "title": "Title", "start": "Starts", "end": "Ends",
          "attendees": "Guests", "response": "Answer", "name": "Name", "channel": "Channel"}
LONG = ("body", "text", "description", "notes", "request", "question", "answer", "instructions")


def _show(v: Any) -> str:
    if isinstance(v, list):
        return ", ".join(str(x.get("email") or x.get("name") or x) if isinstance(x, dict) else str(x) for x in v)
    return str(v)


def describe(rec: dict[str, Any]) -> tuple[str, str]:
    """A title and the full detail of an approval, in Slack mrkdwn."""
    from gabe.desktop import describe_request

    title, summary = describe_request(rec)
    args = rec.get("args") or {}
    lines = [f"*{LABELS[k]}:* {_show(args[k])}" for k in LABELS if args.get(k)]
    for k in LONG:
        if args.get(k):
            lines.append(f"\n{str(args[k]).strip()}")
    extra = [f"*{k.replace('_', ' ').capitalize()}:* {_show(v)}" for k, v in args.items()
             if k not in LABELS and k not in LONG and v not in (None, "", [])]
    body = "\n".join([summary, *lines, *extra]) if (lines or extra) else summary
    if rec.get("reason"):
        body += f"\n\n_Why: {str(rec['reason']).strip()[:300]}_"
    return title, body[:MAX_TEXT]


def blocks(rec: dict[str, Any]) -> list[dict[str, Any]]:
    title, body = describe(rec)
    return [
        {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": body}},
        {"type": "actions", "block_id": f"gabe_approval_{rec['id']}", "elements": [
            {"type": "button", "action_id": APPROVE, "style": "primary", "value": rec["id"],
             "text": {"type": "plain_text", "text": "Approve"}},
            {"type": "button", "action_id": REJECT, "style": "danger", "value": rec["id"],
             "text": {"type": "plain_text", "text": "Say no"}},
        ]},
    ]


def closed_blocks(rec: dict[str, Any], outcome: str) -> list[dict[str, Any]]:
    title, body = describe(rec)
    return [
        {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": body}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": outcome}]},
    ]


def outcome_text(rec: dict[str, Any]) -> str:
    by = rec.get("decided_by") or ""
    where = " in Slack" if by == DECIDER else " in the Gabe app" if by else ""
    return {"approved": f":white_check_mark: Approved{where}",
            "rejected": f":x: Turned down{where}",
            "expired": ":hourglass: No longer needed"}.get(rec.get("status", ""), "Decided")


class SlackApprovals:
    """`state` is the app's WebState; `web` returns Gabe's connected Slack client (or None);
    `owner` the owner's Slack member id ("" when unknown); `enabled` whether to send these."""

    def __init__(self, state: Any, web: Callable[[], Any], owner: Callable[[], str],
                 enabled: Callable[[], bool], path: Callable[[], Any]) -> None:
        self.state = state
        self.web = web
        self.owner = owner
        self.enabled = enabled
        self.path = path
        self._lock = threading.Lock()
        # Approvals already waiting when the app starts were announced before (or are old).
        self._skip = {a["id"] for a in state.approvals.all() if a["status"] == "pending"}

    def _store(self) -> JsonStore:
        return JsonStore(self.path(), {"sent": {}})

    def tick(self) -> None:
        """Send new approvals and close the messages of decided ones."""
        web, owner = self.web(), self.owner()
        if web is None or not owner:
            return
        with self._lock:
            sent = self._store().load()["sent"]
            on = self.enabled()
            for rec in self.state.approvals.all():
                aid = rec["id"]
                msg = sent.get(aid)
                if msg is None:
                    if (on and rec["status"] == "pending" and rec.get("kind") != "question"
                            and aid not in self._skip):
                        self._send(web, owner, rec)
                elif rec["status"] != "pending" and not msg.get("closed"):
                    self._close(web, rec, msg)

    def _send(self, web: Any, owner: str, rec: dict[str, Any]) -> None:
        title, _ = describe(rec)
        try:
            r = web.chat_postMessage(channel=owner, text=title, blocks=blocks(rec), unfurl_links=False)
            data = r.data if hasattr(r, "data") else dict(r)
            msg = {"channel": data.get("channel", owner), "ts": data.get("ts", "")}
        except Exception as e:
            log.warning("couldn't send an approval to Slack: %s", e)
            self._skip.add(rec["id"])  # don't retry every tick
            return
        self._store().update(lambda d: d["sent"].__setitem__(rec["id"], msg))

    def _close(self, web: Any, rec: dict[str, Any], msg: dict[str, Any]) -> None:
        try:
            web.chat_update(channel=msg["channel"], ts=msg["ts"], text=outcome_text(rec),
                            blocks=closed_blocks(rec, outcome_text(rec)))
        except Exception as e:
            log.warning("couldn't update an approval in Slack: %s", e)
        self._store().update(lambda d: d["sent"][rec["id"]].__setitem__("closed", True))

    def handle(self, payload: dict[str, Any]) -> str:
        """A button press (an `interactive` block_actions payload). Returns what happened."""
        if payload.get("type") != "block_actions":
            return "ignored"
        action = next((a for a in payload.get("actions") or [] if a.get("action_id") in (APPROVE, REJECT)), None)
        if action is None:
            return "ignored"
        presser = (payload.get("user") or {}).get("id", "")
        owner = self.owner()
        aid = str(action.get("value") or "")
        web = self.web()
        if not owner or presser != owner:
            log.warning("Slack approval %s pressed by %s, not the owner", aid, presser)
            self._tell(web, payload, "Only the person Gabe works for can decide this.")
            return "not_owner"
        rec = self.state.approvals.get(aid)
        if rec is None or rec["status"] != "pending":
            msg = self._store().load()["sent"].get(aid)
            if rec is not None and msg and web is not None:
                self._close(web, rec, msg)
            return "already_decided"
        approve = action["action_id"] == APPROVE
        try:
            rec = self.state.approvals.decide(aid, approve, None, "", DECIDER)
        except (ValueError, KeyError):
            return "already_decided"
        self.state.audit().record(agent=DECIDER, tool="approve" if approve else "decline",
                                  input={"action": rec.get("tool")}, outcome="ok", error=False)
        msg = self._store().load()["sent"].get(aid)
        if msg and web is not None:
            self._close(web, rec, msg)
        return "approved" if approve else "rejected"

    def _tell(self, web: Any, payload: dict[str, Any], text: str) -> None:
        user = (payload.get("user") or {}).get("id")
        channel = (payload.get("channel") or {}).get("id")
        if web is None or not user or not channel:
            return
        try:
            web.chat_postEphemeral(channel=channel, user=user, text=text)
        except Exception:
            pass
