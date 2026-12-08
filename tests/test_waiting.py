"""Waiting on (gabe/waiting.py), snoozing (gabe/snooze.py) and jobs that run after meetings
(gabe/meetings.py)."""

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from gabe import meetings, schedules, waiting
from gabe.config import load_config
from gabe.followups import FollowUps, write_draft
from gabe.integrations import load_integrations
from gabe.providers.base import StepResult
from gabe.snooze import is_snoozed, until
from gabe.tools.registry import ToolRegistry
from gabe.web.server import create_app
from tests.conftest import ScriptedProvider

UTC = ZoneInfo("UTC")


# -- snooze -------------------------------------------------------------------

def test_snooze_until_a_day():
    assert until("2026-12-14", ZoneInfo("Europe/Dublin")) == "2026-12-14T00:00:00+00:00"
    assert until("", UTC) is None
    item = {"snoozed_until": until("2026-12-14", UTC)}
    assert is_snoozed(item, datetime(2026, 12, 13, 23, tzinfo=UTC))
    assert not is_snoozed(item, datetime(2026, 12, 14, 0, 1, tzinfo=UTC))
    assert not is_snoozed({"snoozed_until": "rubbish"}, datetime.now(UTC))


def test_snoozed_tasks_are_left_out(config_file):
    cfg = load_config(config_file)
    reg = ToolRegistry()
    load_integrations(cfg, reg)
    t = reg.get("create_task").run({"title": "Renew lease", "owner": "Sam", "due": "2020-01-01"})
    tid = json.loads(t)["id"] if t.startswith("{") else None
    tid = tid or reg.get("list_tasks").handler()[0]["id"]
    later = (datetime.now(UTC) + timedelta(days=3)).strftime("%Y-%m-%d")
    reg.get("update_task").handler(id=tid, snooze_until=later)
    assert reg.get("list_tasks").handler() == "No matching tasks."
    assert reg.get("list_tasks").handler(include_snoozed=True)[0]["id"] == tid

    c = TestClient(create_app(config_file))
    assert c.get("/api/overview").json()["tasks"]["overdue"] == 0  # snoozed: not counted
    assert c.get("/api/tasks").json()["tasks"][0]["snoozed"] is True
    assert c.patch(f"/api/tasks/{tid}", json={"snoozed_until": ""}).json()["snoozed_until"] is None
    assert c.get("/api/overview").json()["tasks"]["overdue"] == 1
    assert c.patch(f"/api/tasks/{tid}", json={"snoozed_until": "soon"}).status_code == 400


def test_snoozed_follow_ups_leave_needs_you(config_file):
    c = TestClient(create_app(config_file))
    store = FollowUps(config_file.parent / "data" / "web" / "followups.json")
    (f,) = store.add([{"source": "brief", "kind": "task", "title": "Book the caterer"}])
    later = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y-%m-%d")
    assert c.post(f"/api/followups/{f['id']}", json={"action": "snooze", "until": later}).status_code == 200
    assert c.get("/api/followups").json() == []
    # A repeat of a snoozed item isn't added again.
    assert store.add([{"source": "brief", "kind": "task", "title": "Book the caterer"}]) == []


# -- waiting on: email --------------------------------------------------------

ME = "me@co.ie"


class FakeGmail:
    def __init__(self):
        self.sent = [
            {"id": "m1", "thread_id": "t1", "to": "Sam Lee <sam@x.co>", "subject": "Q3 budget",
             "date": "Mon, 30 Nov 2026 09:00:00 +0000", "snippet": "Could you send the Q3 numbers by Thursday?"},
            {"id": "m2", "thread_id": "t2", "to": "pat@y.co", "subject": "Thanks",
             "date": "Mon, 30 Nov 2026 10:00:00 +0000", "snippet": "Thanks, all good."},
            {"id": "m3", "thread_id": "t3", "to": "kim@z.co", "subject": "Contract",
             "date": "Mon, 30 Nov 2026 11:00:00 +0000", "snippet": "Can you sign?"},
        ]
        self.threads = {
            "t1": [{"id": "m1", "labels": ["SENT"]}],
            "t2": [{"id": "m2", "labels": ["SENT"]}],
            "t3": [{"id": "m3", "labels": ["SENT"]}, {"id": "r3", "labels": ["INBOX"]}],  # Kim replied
        }
        self.searches = 0

    def address(self):
        return ME

    def search(self, query, n=10):
        self.searches += 1
        return list(self.sent)

    def thread(self, tid):
        return self.threads[tid]


def classifier(*answers):
    return ScriptedProvider([StepResult(json.dumps(a), [], "done") for a in answers])


def test_sent_email_without_a_reply_is_tracked_then_closes_on_reply(config_file):
    cfg = load_config(config_file)
    gmail = FakeGmail()
    provider = classifier([{"id": "m1", "who": "Sam", "what": "Q3 numbers"}])
    out = waiting.check_email(cfg, gmail, provider)
    assert out == {"added": 1, "resolved": 0}
    asked = provider.log[0][1]
    assert "m1" in asked and "m2" in asked and "m3" not in asked  # Kim already replied
    (item,) = waiting.open_items(cfg)
    assert (item["who"], item["what"], item["email"]["thread_id"]) == ("Sam", "Q3 numbers", "t1")

    # Nothing new: the model isn't asked again about the same messages.
    assert waiting.check_email(cfg, gmail, classifier()) == {"added": 0, "resolved": 0}

    gmail.threads["t1"].append({"id": "r1", "labels": ["INBOX", "UNREAD"]})
    assert waiting.check_email(cfg, gmail, classifier())["resolved"] == 1
    assert waiting.open_items(cfg) == []


def test_late_items_get_a_chase_with_a_draft_to_the_recipient(config_file):
    cfg = load_config(config_file)
    sent = datetime(2026, 11, 30, 9, tzinfo=UTC)
    item = waiting.add(cfg, "email", "Sam", "Q3 numbers", since=sent.isoformat(),
                       email={"id": "m1", "thread_id": "t1", "account": "", "to": "Sam Lee <sam@x.co>",
                              "subject": "Q3 budget"})
    assert waiting.chase_late(cfg, sent + timedelta(days=2)) == []
    (f,) = waiting.chase_late(cfg, sent + timedelta(days=3, hours=1))
    assert (f["kind"], f["waiting_id"], f["title"]) == ("chase", item["id"], "Chase Sam: Q3 numbers")
    assert waiting.chase_late(cfg, sent + timedelta(days=4)) == []  # once per chase period
    d = write_draft(f, lambda p: '{"subject": "x", "body": "Hi Sam, any news on the numbers?"}')
    assert d == {"to": ["sam@x.co"], "subject": "Re: Q3 budget", "body": "Hi Sam, any news on the numbers?"}


def test_an_item_with_a_due_date_is_chased_after_it(config_file):
    cfg = load_config(config_file)
    item = waiting.add(cfg, "manual", "Kim", "signed contract", due="2026-12-10",
                       since="2026-12-01T09:00:00+00:00")
    assert not waiting.chase_due(item, datetime(2026, 12, 10, 18, tzinfo=UTC), 3)
    assert waiting.chase_due(item, datetime(2026, 12, 11, 8, tzinfo=UTC), 3)
    snoozed = {**item, "snoozed_until": "2026-12-15T00:00:00+00:00"}
    assert not waiting.chase_due(snoozed, datetime(2026, 12, 11, 8, tzinfo=UTC), 3)


def test_brief_block_lists_open_items(config_file):
    cfg = load_config(config_file)
    waiting.add(cfg, "manual", "Kim", "signed contract", since="2026-12-01T09:00:00+00:00")
    text = waiting.brief_block(cfg, datetime(2026, 12, 8, 9, tzinfo=UTC))
    assert "• **Kim** — signed contract · 7 days" in text and "<waiting>" in text
    assert waiting.brief_block(load_config(config_file), datetime(2026, 12, 8, tzinfo=UTC)).count("Kim") == 1


def test_waiting_tools_are_there_with_tasks(config_file):
    cfg = load_config(config_file)
    reg = ToolRegistry()
    load_integrations(cfg, reg)
    added = reg.get("track_waiting").handler(who="Priya", what="venue quote", due="2026-12-12")
    assert reg.get("list_waiting").handler()[0]["id"] == added["id"]
    assert reg.get("resolve_waiting").handler(id=added["id"])["status"] == "resolved"
    assert reg.get("list_waiting").handler() == "Nobody owes anything right now."


def test_waiting_from_the_app(config_file):
    c = TestClient(create_app(config_file))
    assert c.post("/api/waiting", json={"who": "", "what": "x"}).status_code == 400
    w = c.post("/api/waiting", json={"who": "Priya", "what": "venue quote"}).json()
    assert [i["id"] for i in c.get("/api/waiting").json()] == [w["id"]]
    f = c.post(f"/api/waiting/{w['id']}", json={"action": "chase"}).json()
    assert f["kind"] == "chase" and f["waiting_id"] == w["id"]
    assert [x["id"] for x in c.get("/api/followups").json()] == [f["id"]]
    # Asking again doesn't add a second chase.
    assert c.post(f"/api/waiting/{w['id']}", json={"action": "chase"}).json()["id"] == f["id"]
    later = (datetime.now(UTC) + timedelta(days=2)).strftime("%Y-%m-%d")
    assert c.post(f"/api/waiting/{w['id']}", json={"action": "snooze", "until": later}).json()["snoozed_until"]
    assert c.get("/api/waiting").json()[0]["snoozed"] is True
    assert c.post(f"/api/waiting/{w['id']}", json={"action": "resolve"}).json()["status"] == "resolved"
    assert c.get("/api/waiting").json() == []
    assert c.post(f"/api/waiting/{w['id']}", json={"action": "resolve"}).status_code == 404


def test_slack_promises_to_the_user_are_tracked(config_file):
    from gabe import slack_watch

    cfg = load_config(config_file)
    msgs = [{"ts": "1765000000.000100", "channel": "D1", "where": "DM with Priya", "kind": "dm", "who": "Priya",
             "text": "I'll send you the venue quote Friday", "mine": False},
            {"ts": "1765000001.000100", "channel": "D1", "where": "DM with Priya", "kind": "dm", "who": "Me",
             "text": "I'll check the dates", "mine": True}]
    provider = ScriptedProvider([StepResult(json.dumps({
        "tasks": [{"message": 2, "title": "Check the dates", "due": None, "why": "Promised Priya"}],
        "waiting": [{"message": 1, "who": "Priya", "what": "venue quote", "due": "2026-12-11"},
                    {"message": 2, "who": "Me", "what": "dates", "due": None}]}), [], "done")])
    tasks, owed = slack_watch.extract(cfg, provider, "Me", msgs, [], lambda u: None)
    assert [t["title"] for t in tasks] == ["Check the dates"]
    assert [(w["who"], w["what"], w["due"]) for w in owed] == [("Priya", "venue quote", "2026-12-11")]

    class Reader:
        def link(self, channel, ts):
            return f"https://slack/{channel}/{ts}"
    added = slack_watch.note_waiting(cfg, Reader(), owed)
    assert added[0]["link"] == "https://slack/D1/1765000000.000100"
    assert slack_watch.note_waiting(cfg, Reader(), owed) == []  # once per message


# -- after meetings -----------------------------------------------------------

def event(eid, start, end, guests=2, **kw):
    people = [{"email": f"p{i}@x.co", "response": "accepted"} for i in range(guests)]
    return {"id": eid, "title": kw.pop("title", "Weekly sync"), "start": start, "end": end, "all_day": False,
            "attendees": people, **kw}


def test_jobs_can_run_after_meetings_without_a_timetable(config_file):
    cfg = load_config(config_file)
    s = schedules.create(cfg, "Meeting notes", "Write up the meeting.", after_meetings=True,
                         meetings_matching="Leadership")
    assert s["next_run"] is None and s["when"] == "After each meeting with “Leadership” in its title"
    assert schedules.claim_due(cfg, datetime.now(UTC) + timedelta(days=30)) == []
    assert [x["id"] for x in schedules.on_meetings(cfg)] == [s["id"]]
    both = schedules.create(cfg, "Inbox", "Check email.", every_minutes=60, after_meetings=True)
    assert both["when"].endswith(", and after each meeting")
    # Turning the meeting trigger off needs a timetable.
    try:
        schedules.update(cfg, s["id"], after_meetings=False)
    except ValueError:
        pass
    else:
        raise AssertionError("an event-only job lost its event without getting a timetable")


def test_ended_meetings_are_handed_out_once(config_file):
    cfg = load_config(config_file)
    events = [
        event("a", "2026-12-08T09:00", "2026-12-08T09:30"),
        event("solo", "2026-12-08T09:00", "2026-12-08T09:30", guests=0),          # focus block
        event("no", "2026-12-08T09:00", "2026-12-08T09:30", my_response="declined"),
        event("b", "2026-12-08T10:00", "2026-12-08T11:00"),
        {**event("c", "2026-12-08", "2026-12-08"), "all_day": True},
    ]
    now = datetime(2026, 12, 8, 9, 45, tzinfo=UTC)  # 15 minutes after the first ended
    assert [e["id"] for e in meetings.claim_ended(cfg, now, events)] == ["a"]
    assert meetings.claim_ended(cfg, now, events) == []
    assert [e["id"] for e in meetings.claim_ended(cfg, now + timedelta(hours=2), events)] == ["b"]
    # Moved to later: counts again.
    moved = [event("b", "2026-12-08T12:00", "2026-12-08T12:30")]
    assert [e["id"] for e in meetings.claim_ended(cfg, datetime(2026, 12, 8, 12, 45, tzinfo=UTC), moved)] == ["b"]


def test_meeting_filter_and_only_after_set_up():
    s = {"meetings_matching": "leadership", "created": "2026-12-08T10:00:00+00:00"}
    assert meetings.matches(s, event("a", "2026-12-08T10:00", "2026-12-08T11:00", title="Leadership weekly"), UTC)
    assert not meetings.matches(s, event("a", "2026-12-08T10:00", "2026-12-08T11:00", title="1:1"), UTC)
    assert not meetings.matches(s, event("a", "2026-12-08T09:00", "2026-12-08T09:30", title="Leadership"), UTC)


def test_the_app_runs_the_job_when_a_meeting_ends(config_file, monkeypatch):
    import gabe.integrations.calendar as calendar

    app = create_app(config_file, run_schedules=False, run_slack=False)
    state = app.state.gabe
    cfg = state.config()
    s = schedules.create(cfg, "Meeting notes", "Write up the meeting.", after_meetings=True)
    created = datetime.fromisoformat(s["created"])
    end = created + timedelta(minutes=5)
    ev = event("m1", (end - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M"), end.strftime("%Y-%m-%dT%H:%M"))
    monkeypatch.setattr(calendar, "calendar_spec", lambda cfg: {"backend": "local"})
    monkeypatch.setattr(calendar, "day_events", lambda cfg, day, days=1, client=None: [ev])
    ran = []
    monkeypatch.setattr(state, "run_schedule", lambda sch, trigger="": ran.append((sch["id"], trigger)) or sch["id"])
    assert state.run_after_meetings(cfg, end + timedelta(minutes=1)) == []  # notes get a few minutes
    assert state.run_after_meetings(cfg, end + timedelta(minutes=11)) == [s["id"]]
    assert "“Weekly sync”" in ran[0][1] and "m1" in ran[0][1]
    assert state.run_after_meetings(cfg, end + timedelta(minutes=12)) == []
