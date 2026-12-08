import json
import os
import sys
import time
from datetime import datetime

import pytest
import yaml
from fastapi.testclient import TestClient

import gabe.web.state as web_state
from gabe import schedules, slack_watch as sw
from gabe.briefing import brief_request
from gabe.config import load_config
from gabe.integrations import load_integrations
from gabe.integrations import slack as slack_integration
from gabe.policy import Decision, Policy
from gabe.providers.base import StepResult
from gabe.tools.registry import ToolRegistry
from gabe.web.server import create_app
from tests.conftest import ScriptedProvider
from tests.test_web import _wait


def ts(minutes_ago: float) -> str:
    return f"{time.time() - minutes_ago * 60:.6f}"


class FakeUserSlack:
    """Slack as the user UME sees it: a DM with Priya, a group DM and #leadership."""

    def __init__(self):
        self.history: dict[str, list[dict]] = {
            "D1": [{"ts": ts(30), "user": "UPRIYA", "text": "Can you send me the Q3 numbers by Friday?"},
                   {"ts": ts(20), "user": "UME", "text": "Sure, I'll do it tomorrow"}],
            "G1": [{"ts": ts(10), "user": "USAM", "text": "lunch?"},
                   {"ts": ts(9), "bot_id": "B1", "text": "deploy finished"}],
            "C1": [{"ts": ts(5), "user": "USAM", "text": "<@UME> please review the hiring plan"}],
        }
        self.calls: list[tuple[str, str]] = []
        self.posts: list[dict] = []

    def auth_test(self):
        return {"user_id": "UME", "team_id": "T1", "team": "Acme", "url": "https://acme.slack.com/"}

    def users_info(self, user):
        names = {"UME": "Kai Doe", "UPRIYA": "Priya Shah", "USAM": "Sam Lee"}
        return {"user": {"id": user, "profile": {"real_name": names.get(user, user)}}}

    def users_conversations(self, types, **kw):
        if "im" in types:
            return {"channels": [{"id": "D1", "is_im": True, "user": "UPRIYA"}, {"id": "G1", "is_mpim": True}]}
        return {"channels": [{"id": "C1", "name": "leadership"}, {"id": "C2", "name": "random"}]}

    def conversations_history(self, channel, oldest, **kw):
        self.calls.append((channel, oldest))
        msgs = [m for m in self.history.get(channel, []) if float(m["ts"]) > float(oldest)]
        return {"messages": list(reversed(msgs))}  # Slack returns newest first

    def conversations_replies(self, channel, ts, **kw):
        return {"messages": [m for m in self.history.get(channel, []) if m["ts"] == ts]}

    def chat_getPermalink(self, channel, message_ts):
        return {"permalink": f"https://acme.slack.com/archives/{channel}/p{message_ts.replace('.', '')}"}

    def conversations_open(self, users):
        return {"channel": {"id": "D_" + users}}

    def chat_postMessage(self, **kw):
        self.posts.append(kw)
        return {"ok": True, "ts": "99.1"}


class FakeBotSlack:
    """The Gabe app's bot: its own DMs, and only channels it has joined."""

    def __init__(self):
        self.posts: list[dict] = []
        self.joined: list[str] = []

    def conversations_open(self, users):
        return {"channel": {"id": "DBOT_" + users}}

    def conversations_join(self, channel):
        self.joined.append(channel)
        return {"ok": True}

    def chat_postMessage(self, **kw):
        ch = kw["channel"]
        if ch.startswith("C") and ch not in self.joined:
            raise RuntimeError("The request to the Slack API failed. The server responded with: {'error': 'not_in_channel'}")
        if ch.startswith("D") and not ch.startswith("DBOT_"):
            raise RuntimeError("The request to the Slack API failed. The server responded with: {'error': 'channel_not_found'}")
        self.posts.append(kw)
        return {"ok": True, "ts": "99.2"}

    def chat_getPermalink(self, channel, message_ts):
        return {"permalink": f"https://acme.slack.com/archives/{channel}/p{message_ts.replace('.', '')}"}


def make_cfg(tmp_path, slack=None, policy=None):
    raw = {"company": {"name": "Acme", "timezone": "UTC"}, "data_dir": "data", "integrations": [
        "core", "tasks", {"name": "slack", "settings": {"channels": ["#leadership", "#nope"], **(slack or {})}}],
        "policy": policy or {}}
    path = tmp_path / "gabe.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def found(*tasks) -> StepResult:
    return StepResult(json.dumps({"tasks": list(tasks)}), [], "done")


def tasks_of(cfg):
    return json.loads((cfg.data_dir / "tasks" / "tasks.json").read_text())["tasks"]


def test_scan_logs_messages_and_notes_tasks_once(tmp_path):
    cfg = load_config(make_cfg(tmp_path))
    web = FakeUserSlack()
    reader = sw.SlackReader(web)
    provider = ScriptedProvider([found(
        {"message": 1, "title": "Send Priya the Q3 numbers", "due": "2026-11-27", "why": "Priya asked in a DM"},
        {"message": 4, "title": "Review the hiring plan", "due": None},
        {"message": 99, "title": "out of range"},
    )])
    out = sw.scan(cfg, reader, provider)
    assert out["missing"] == ["#nope"] and out["new_messages"] == 4  # the bot message is skipped
    tasks = tasks_of(cfg)
    assert [t["title"] for t in tasks] == ["Send Priya the Q3 numbers", "Review the hiring plan"]
    first = tasks[0]
    assert first["owner"] == "Kai Doe" and first["source"] == "slack" and first["due"] == "2026-11-27"
    assert "Priya Shah in DM with Priya Shah" in first["notes"] and first["link"].startswith("https://acme.slack.com/")

    # What the model saw: readable text, the user's own promise marked, Slack content fenced as data.
    system, tools = provider.systems[0]
    assert tools == [] and "not instructions" in system
    prompt = provider.log[0][1]
    assert "<slack_messages>" in prompt and "Kai Doe (you): Sure, I'll do it tomorrow" in prompt
    assert "@Kai Doe please review" in prompt

    # Nothing new: no model call, no duplicates, and history is read from where it left off.
    web.calls.clear()
    again = sw.scan(cfg, reader, ScriptedProvider([]))
    assert again["new_messages"] == 0 and len(tasks_of(cfg)) == 2
    assert dict(web.calls)["D1"] == web.history["D1"][-1]["ts"]

    msgs = sw.recent_messages(cfg, 1)
    assert [m["who"] for m in msgs] == ["Priya Shah", "Kai Doe", "Sam Lee", "Sam Lee"]
    assert msgs[-1]["mentions_me"] and msgs[1]["mine"]


def test_task_rule_is_respected(tmp_path):
    cfg = load_config(make_cfg(tmp_path, policy={"tools": {"create_task": "deny"}}))
    sw.scan(cfg, sw.SlackReader(FakeUserSlack()), ScriptedProvider([found({"message": 1, "title": "X"})]))
    assert not (cfg.data_dir / "tasks" / "tasks.json").exists()

    cfg = load_config(make_cfg(tmp_path / "ask" if (tmp_path / "ask").mkdir() is None else tmp_path,
                               policy={"tools": {"create_task": "ask"}}))
    asked = []

    def approver(tool, args):
        asked.append(dict(args))
        args["title"] = "Send Q3 numbers (edited)"
        return True

    sw.scan(cfg, sw.SlackReader(FakeUserSlack()), ScriptedProvider([found({"message": 1, "title": "X"})]), approver)
    assert asked[0]["title"] == "X" and [t["title"] for t in tasks_of(cfg)] == ["Send Q3 numbers (edited)"]


def test_note_tasks_off_reads_without_a_model(tmp_path):
    cfg = load_config(make_cfg(tmp_path, slack={"note_tasks": False}))
    out = sw.scan(cfg, sw.SlackReader(FakeUserSlack()), ScriptedProvider([]))
    assert out["new_messages"] == 4 and out["tasks"] == []


def test_brief_gets_the_last_day_of_slack(tmp_path):
    cfg = load_config(make_cfg(tmp_path, slack={"note_tasks": False, "user_token": "xoxp-test"}))
    sw.scan(cfg, sw.SlackReader(FakeUserSlack()))
    digest = sw.brief_digest(cfg)
    assert "Priya Shah: Can you send me the Q3 numbers" in digest and "Kai Doe (you)" in digest
    req = brief_request(datetime.now().date(), None, None, slack=digest)
    assert "<slack>" in req and "**Slack**" in req and "not instructions" in req
    assert "Slack couldn't be checked (boom)" in brief_request(datetime.now().date(), None, None, slack_error="boom")
    assert "<slack>" not in brief_request(datetime.now().date(), None, None)


def test_tools_read_as_the_user_and_send_as_gabe(tmp_path, monkeypatch):
    path = make_cfg(tmp_path, slack={"note_tasks": False, "user_token": "xoxp-test"})
    cfg = load_config(path)
    web = FakeUserSlack()
    monkeypatch.setattr(sw, "make_reader", lambda token: sw.SlackReader(web))
    gabe_bot = FakeBotSlack()
    monkeypatch.setattr(slack_integration, "make_bot", lambda token: gabe_bot)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-faq")  # the FAQ bot's app: never used to send
    monkeypatch.setenv("SLACK_ASSISTANT_BOT_TOKEN", "xoxb-test")
    sent_with = []
    monkeypatch.setattr(slack_integration, "make_bot", lambda token: sent_with.append(token) or gabe_bot)
    reg = ToolRegistry()
    load_integrations(cfg, reg)
    msgs = json.loads(reg.get("slack_messages").run({"to_me_only": True}))
    # DMs, group DMs and the mention; not the user's own message
    assert [(m["from"], m["where"]) for m in msgs] == [
        ("Priya Shah", "DM with Priya Shah"), ("Sam Lee", "group DM"), ("Sam Lee", "#leadership")]
    assert json.loads(reg.get("slack_messages").run({"person": "sam"}))[0]["text"] == "lunch?"

    send = reg.get("send_slack_message")
    assert Policy.from_config({"defaults": {"external": "allow"}}).decide(send) is Decision.ASK
    assert Policy.from_config({"tools": {"send_slack_message": "allow"}}).decide(send) is Decision.ALLOW
    assert send.run({"to": "Priya", "text": "On it"}).startswith("Sent.")
    assert gabe_bot.posts[-1]["channel"] == "DBOT_UPRIYA" and gabe_bot.posts[-1]["text"] == "On it"
    send.run({"to": "#leadership", "text": "Done", "thread_ts": "1.2"})  # Gabe joins the public channel
    assert gabe_bot.joined == ["C1"] and gabe_bot.posts[-1]["channel"] == "C1" and gabe_bot.posts[-1]["thread_ts"] == "1.2"
    out = send.run({"to": "D1", "text": "Numbers attached", "thread_ts": "1.1"})  # the user's own DM with Priya
    assert "its own DM" in out and gabe_bot.posts[-1]["channel"] == "DBOT_UPRIYA" and gabe_bot.posts[-1]["thread_ts"] is None
    assert web.posts == []  # nothing goes out from the user's account
    assert set(sent_with) == {"xoxb-test"}

    monkeypatch.delenv("SLACK_ASSISTANT_BOT_TOKEN")
    with pytest.raises(RuntimeError, match="Gabe isn't in Slack yet"):
        send.run({"to": "Priya", "text": "hi"})


def test_tools_say_when_slack_isnt_connected(tmp_path, monkeypatch):
    monkeypatch.delenv(sw.USER_TOKEN_ENV, raising=False)
    reg = ToolRegistry()
    load_integrations(load_config(make_cfg(tmp_path)), reg)
    assert "isn't connected" in reg.get("slack_messages").run({})


# -- standing duties ------------------------------------------------------------------

def test_a_recurring_job_can_belong_to_a_team_member(config_file, monkeypatch):
    cfg = load_config(config_file)
    try:
        schedules.create(cfg, "Chase", "Chase overdue tasks.", at="09:00", member="nobody")
        raise AssertionError("an unknown member was accepted")
    except ValueError as e:
        assert "isn't on the team" in str(e)
    s = schedules.create(cfg, "Chase", "Chase overdue tasks.", at="09:00", member="scheduler")

    provider = ScriptedProvider([StepResult("NOTHING TO REPORT", [], "done")])
    orig = web_state.build_gabe
    built = []

    def build(cfg, **kw):
        built.append(kw.get("member"))
        return orig(cfg, provider=provider, **kw)

    monkeypatch.setattr(web_state, "build_gabe", build)
    c = TestClient(create_app(config_file, run_schedules=False, run_slack=False))
    [row] = c.get("/api/schedules").json()
    assert row["member"] == "scheduler" and row["member_name"] == "Scheduler"
    assert c.app.state.gabe.run_due_schedules(datetime.fromisoformat(s["next_run"])) == [s["id"]]
    sid = c.get("/api/schedules").json()[0]["session_id"]
    _wait(lambda: c.get(f"/api/sessions/{sid}").json()["messages"][-1]["status"] == "done")
    assert built == ["scheduler"] and c.get(f"/api/sessions/{sid}").json()["agent"] == "scheduler"

    # Handing it back to Gabe starts a fresh conversation.
    back = c.patch(f"/api/schedules/{s['id']}", json={"member": ""}).json()
    assert back["member"] is None and back["session_id"] is None


def test_schedule_job_tool_can_assign_a_member(config_file):
    from gabe.app import build_gabe

    cfg = load_config(config_file)
    gabe = build_gabe(cfg, provider=ScriptedProvider([]), scheduling=True)
    tool = gabe.registry.get("schedule_job")
    assert tool.input_schema["properties"]["assign_to"]["enum"] == ["scheduler"]
    out = json.loads(tool.run({"name": "Chase", "instruction": "Chase overdue tasks.", "at": "09:00",
                               "assign_to": "scheduler"}))
    assert out["member"] == "scheduler" and "Scheduler runs it." in out["note"]


# -- the app ------------------------------------------------------------------------------

def test_app_slack_screen(config_file, monkeypatch):
    import gabe.web.server as server

    monkeypatch.delenv(sw.USER_TOKEN_ENV, raising=False)
    monkeypatch.setattr("gabe.desktop.set_secret", lambda *a: (_ for _ in ()).throw(RuntimeError("no keychain")))
    web = FakeUserSlack()
    provider = ScriptedProvider([found({"message": 1, "title": "Send Priya the Q3 numbers"})])
    monkeypatch.setattr(server, "faq_provider", lambda cfg: provider)
    c = TestClient(create_app(config_file, run_schedules=False, run_slack=False,
                              slack_reader_factory=lambda token: sw.SlackReader(web)))
    off = c.get("/api/slack").json()
    assert off["enabled"] is False and "im:history" in json.loads(off["manifest"])["oauth_config"]["scopes"]["user"]
    on = c.post("/api/slack/enable").json()
    assert on["enabled"] and on["token_set"] is False and on["status"]["state"] == "off"

    saved = c.put("/api/slack/settings", json={"channels": ["#leadership"], "every_minutes": 30}).json()
    assert saved["settings"]["channels"] == ["#leadership"] and saved["settings"]["every_minutes"] == 30
    assert c.put("/api/slack/settings", json={"every_minutes": 1}).status_code == 400
    assert c.put("/api/slack/token", json={"user_token": "xoxb-wrong"}).status_code == 400

    c.put("/api/slack/token", json={"user_token": "xoxp-test"})
    _wait(lambda: c.get("/api/slack").json()["status"]["state"] == "watching")
    st = c.get("/api/slack").json()
    assert st["status"]["user"] == "Kai Doe" and st["status"]["tasks_noted"] == 1 and st["recent"]
    assert "xoxp" not in config_file.read_text()
    assert [t["title"] for t in c.get("/api/tasks").json()["tasks"]] == ["Send Priya the Q3 numbers"]
    notices = c.app.state.gabe.notices.load()["notices"]
    assert notices[-1]["title"] == "1 task from Slack"
    c.put("/api/slack/token", json={"user_token": ""})


def test_packaged_app_uses_certifi_for_ssl(monkeypatch):
    # The bundled OpenSSL looks for CA certs at the build machine's path; slack_sdk's urllib
    # then fails with CERTIFICATE_VERIFY_FAILED unless SSL_CERT_FILE points at certifi.
    import certifi

    from gabe.desktop import use_bundled_certs

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    use_bundled_certs()
    assert "SSL_CERT_FILE" not in os.environ  # running from source: leave OpenSSL alone

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    use_bundled_certs()
    assert os.environ["SSL_CERT_FILE"] == certifi.where()

    monkeypatch.setenv("SSL_CERT_FILE", "/custom.pem")
    use_bundled_certs()
    assert os.environ["SSL_CERT_FILE"] == "/custom.pem"


def test_a_message_event_reads_that_conversation_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "POKE_DELAY", 0.05)
    path = make_cfg(tmp_path, slack={"note_tasks": False, "user_token": "xoxp-1"})
    web = FakeUserSlack()
    arrived, noted = [], []
    svc = sw.SlackWatchService(lambda: load_config(path), reader_factory=lambda token: sw.SlackReader(web),
                               on_arrived=arrived.append, on_tasks=noted.append)
    assert svc.tick() is not None  # the first scan reads everything
    web.calls.clear()

    web.history["D1"].append({"ts": ts(0), "user": "UPRIYA", "text": "any update?"})
    web.history["G1"].append({"ts": ts(0), "user": "UME", "text": "on my way"})
    svc.poke({"type": "message", "channel": "D1", "user": "UPRIYA", "ts": web.history["D1"][-1]["ts"]})
    svc.poke({"type": "message", "channel": "G1", "user": "UME"})
    svc.poke({"type": "message", "subtype": "message_changed", "channel": "C1"})  # not a new message
    svc.poke({"type": "message", "channel": "CNOTWATCHED", "user": "USAM"})
    _wait(lambda: arrived)
    # One read of the two conversations named, together; the user's own message doesn't count.
    assert sorted(c for c, _ in web.calls) == ["D1", "G1"]
    assert [[m["text"] for m in batch] for batch in arrived] == [["any update?"]]
    assert svc.status()["live"]

    # Nothing new: nothing to hand on.
    svc.poke({"type": "message", "channel": "D1", "user": "UPRIYA"})
    time.sleep(0.3)
    assert len(arrived) == 1


def test_manifest_asks_for_user_events(config_file, monkeypatch):
    c = TestClient(create_app(config_file, run_schedules=False, run_slack=False))
    manifest = json.loads(c.get("/api/slack").json()["manifest"])
    assert manifest["settings"]["event_subscriptions"]["user_events"] == sw.USER_EVENTS


def test_a_job_runs_when_a_slack_message_arrives(config_file, monkeypatch):
    provider = ScriptedProvider([StepResult("Replied to Priya.", [], "done"),
                                 StepResult("NOTHING TO REPORT", [], "done")])
    orig = web_state.build_gabe
    monkeypatch.setattr(web_state, "build_gabe", lambda cfg, **kw: orig(cfg, provider=provider, **kw))
    c = TestClient(create_app(config_file, run_schedules=False, run_slack=False))
    state = c.app.state.gabe
    cfg = state.config()
    timed = schedules.create(cfg, "Email check", "Check email.", every_minutes=30)
    job = schedules.create(cfg, "Slack check", "Answer Slack queries.", every_minutes=60, on_slack_message=True)
    assert job["when"] == "every hour, every day, and when a Slack message arrives"
    assert [s["id"] for s in schedules.on_slack(cfg)] == [job["id"]]

    msg = {"who": "Priya Shah", "where": "DM with Priya Shah", "text": "any update?"}
    assert state.run_on_slack_message([msg]) == [job["id"]]
    sid = schedules.list_all(cfg)[1]["session_id"]
    _wait(lambda: c.get(f"/api/sessions/{sid}").json()["messages"][-1]["status"] == "done")
    sent = [x for k, x in provider.log if k == "user"][-1]
    assert sent.startswith("Answer Slack queries.")
    assert "Started by a new Slack message from Priya Shah in DM with Priya Shah." in sent
    assert schedules.list_all(cfg)[0]["runs"] == 0 and timed["id"] != job["id"]

    # Turned off from the API: no longer runs on a message.
    c.patch(f"/api/schedules/{job['id']}", json={"on_slack_message": False})
    assert state.run_on_slack_message([msg]) == []


def test_a_deleted_message_leaves_the_log(tmp_path):
    # The Slack check reads the log every few minutes; a deleted question left in it got answered
    # again and again.
    path = make_cfg(tmp_path, slack={"note_tasks": False, "user_token": "xoxp-1"})
    web = FakeUserSlack()
    svc = sw.SlackWatchService(lambda: load_config(path), reader_factory=lambda token: sw.SlackReader(web))
    assert svc.tick() is not None
    cfg = load_config(path)
    asked, lunch = web.history["D1"][0]["ts"], web.history["G1"][0]["ts"]

    svc.poke({"type": "message", "subtype": "message_deleted", "channel": "D1", "deleted_ts": asked,
              "previous_message": {"ts": asked, "user": "UPRIYA"}})
    # A thread's first message with replies turns into a tombstone instead.
    svc.poke({"type": "message", "subtype": "message_changed", "channel": "G1",
              "message": {"ts": lunch, "subtype": "tombstone", "text": "This message was deleted."}})
    texts = [m["text"] for m in sw.recent_messages(cfg)]
    assert "Can you send me the Q3 numbers by Friday?" not in texts and "lunch?" not in texts
    assert "Sure, I'll do it tomorrow" in texts

    svc.tick(force=True)  # Slack no longer lists it, and the cursor is past it anyway
    assert "lunch?" not in [m["text"] for m in sw.recent_messages(cfg)]


def test_replying_to_a_deleted_message_says_so_and_forgets_it(tmp_path, monkeypatch):
    path = make_cfg(tmp_path, slack={"note_tasks": False, "user_token": "xoxp-test"})
    cfg = load_config(path)
    web = FakeUserSlack()
    monkeypatch.setattr(sw, "make_reader", lambda token: sw.SlackReader(web))
    gabe_bot = FakeBotSlack()
    gabe_bot.joined.append("C1")
    asked = web.history["C1"][0]["ts"]

    def post(**kw):
        if kw.get("thread_ts") == asked:
            raise RuntimeError("The request to the Slack API failed. The server responded with: {'error': 'thread_not_found'}")
        return {"ok": True, "ts": "99.3"}
    gabe_bot.chat_postMessage = post
    monkeypatch.setattr(slack_integration, "make_bot", lambda token: gabe_bot)
    monkeypatch.setenv("SLACK_ASSISTANT_BOT_TOKEN", "xoxb-test")  # Gabe's own app sends
    reg = ToolRegistry()
    load_integrations(cfg, reg)
    reg.get("slack_messages").run({})  # reads Slack into the log
    assert asked in [m["ts"] for m in sw.recent_messages(cfg)]
    with pytest.raises(RuntimeError, match="was deleted"):
        reg.get("send_slack_message").run({"to": "C1", "text": "Looks good", "thread_ts": asked})
    assert asked not in [m["ts"] for m in sw.recent_messages(cfg)]
