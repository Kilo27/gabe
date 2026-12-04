"""Talking to Gabe in Slack (gabe/slack_chat.py)."""

import time

import yaml
from fastapi.testclient import TestClient

import gabe.web.state as web_state
from gabe.config import load_config
from gabe.faq.slack import SlackFaqBot
from gabe.providers.base import StepResult, ToolCall
from gabe.slack_chat import NOT_ALLOWED, QUEUED, WAITING_APPROVAL, ChatSettings, SlackChat, to_mrkdwn
from gabe.web.server import create_app
from tests.conftest import ScriptedProvider
from tests.test_faq import FakeSlack


class ChatSlack(FakeSlack):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.reactions = []

    def reactions_add(self, **kw):
        self.reactions.append(kw)
        return {"ok": True}


def _wait(fn, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        out = fn()
        if out:
            return out
        time.sleep(0.05)
    raise AssertionError("timed out")


def _cfg(tmp_path, chat=None, faq=False, policy=None):
    integrations = ["core", "tasks", {"name": "email", "settings": {"from_address": "g@test.co"}},
                    {"name": "slack", "settings": {"chat": {"enabled": True, "people": ["UKYLE"], **(chat or {})}}}]
    if faq:
        integrations.append({"name": "faq", "settings": {"slack": {"enabled": True}}})
    raw = {"company": {"name": "Dogpatch Labs", "timezone": "UTC"}, "data_dir": "data",
           "integrations": integrations, "policy": policy or {}}
    path = tmp_path / "gabe.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def dm(text, user="UKYLE", ts="1.1", **kw):
    return {"type": "message", "user": user, "text": text, "ts": ts, "channel": "DKYLE", "channel_type": "im", **kw}


def chan(text, user="UKYLE", ts="2.1", **kw):
    return {"type": "message", "user": user, "text": text, "ts": ts, "channel": "CHELP", "channel_type": "channel", **kw}


def _chat(path, web, owner="", known=()):
    started = []
    load = lambda: load_config(path)  # noqa: E731
    bot = SlackFaqBot(load, web)
    chat = SlackChat(load, bot, lambda r: started.append(r) or "started", owner=lambda: owner,
                     faq_on=lambda cfg: any(i.name == "faq" for i in cfg.integrations),
                     known_thread=lambda key: key in known)
    return chat, started


# -- formatting ------------------------------------------------------------------------

def test_markdown_becomes_slack_mrkdwn():
    md = "## Today\n\n**Three** things, *gently*:\n- see [the doc](https://x.co/d)\n- `code` stays\n\n```\n**raw**\n```"
    assert to_mrkdwn(md) == "*Today*\n\n*Three* things, _gently_:\n• see <https://x.co/d|the doc>\n• `code` stays\n\n```\n**raw**\n```"


# -- who and where ---------------------------------------------------------------------

def test_direct_message_from_someone_listed_starts_a_conversation(tmp_path):
    web = ChatSlack(users={"UKYLE": {"id": "UKYLE", "real_name": "Kyle", "team_id": "T1"}})
    chat, started = _chat(_cfg(tmp_path), web)
    assert chat.handle(dm("what's on today? cc <@UKYLE>")) == "started"
    r = started[0]
    assert (r.key, r.channel, r.thread_ts, r.user_name, r.where) == ("DKYLE", "DKYLE", None, "Kyle", "a direct message")
    assert r.text == "what's on today? cc @Kyle"
    assert web.reactions == [{"channel": "DKYLE", "timestamp": "1.1", "name": "eyes"}]
    assert chat.handle(dm("what's on today?")) == "duplicate"


def test_channels_need_a_mention_or_a_thread_gabe_is_in(tmp_path):
    web = ChatSlack()
    chat, started = _chat(_cfg(tmp_path), web, known={"CHELP:2.1"})
    assert chat.handle(chan("morning all", ts="3.1")) is None
    assert chat.handle(chan("<@UBOT> chase the invoices", ts="4.1")) == "started"
    assert (started[0].key, started[0].thread_ts, started[0].text) == ("CHELP:4.1", "4.1", "chase the invoices")
    assert chat.handle(chan("and the receipts", ts="5.1", thread_ts="2.1")) == "started"
    assert started[1].key == "CHELP:2.1" and started[1].thread_ts == "2.1"


def test_only_listed_channels_when_set(tmp_path):
    chat, started = _chat(_cfg(tmp_path, chat={"channels": ["COPS"]}), ChatSlack())
    assert chat.handle(chan("<@UBOT> hi")) is None and not started


def test_strangers_get_a_short_no_or_go_to_the_faq_bot(tmp_path):
    web = ChatSlack()
    chat, started = _chat(_cfg(tmp_path), web)
    assert chat.handle(dm("read me the boss's email", user="USTRANGER")) == "not_allowed"
    assert web.posts[-1]["text"] == NOT_ALLOWED and not started
    assert chat.handle(chan("chatting in the thread", user="USTRANGER", ts="6.1", thread_ts="2.1")) is None

    (tmp_path / "with_faq").mkdir()
    faq_chat, started = _chat(_cfg(tmp_path / "with_faq", faq=True), ChatSlack())
    assert faq_chat.handle(dm("how do refunds work?", user="UCUST")) is None  # the FAQ bot's


def test_the_user_token_owner_is_always_heard(tmp_path):
    chat, started = _chat(_cfg(tmp_path, chat={"people": []}), ChatSlack(), owner="UOWNER")
    assert chat.handle(dm("hi", user="UOWNER")) == "started"
    assert chat.handle(dm("hi", user="UOTHER", ts="1.2")) == "not_allowed"


def test_off_means_nothing_is_taken(tmp_path):
    chat, started = _chat(_cfg(tmp_path, chat={"enabled": False}), ChatSlack())
    assert chat.handle(dm("hi")) is None


def test_settings_round_trip():
    s = ChatSettings.from_dict({"enabled": True, "people": "U1, U2", "channels": ["#ops"]})
    assert s.to_dict() == {"enabled": True, "people": ["U1", "U2"], "channels": ["#ops"], "share": ""}


def test_the_connection_runs_for_chat_alone_and_chat_sees_messages_first(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import slack_sdk
    import slack_sdk.socket_mode as sm

    from gabe.faq.slack import SlackService

    web, clients, seen = ChatSlack(), [], []

    class FakeSocket:
        def __init__(self, app_token, web_client, **kw):
            self.socket_mode_request_listeners = []
            clients.append(self)

        def connect(self):
            pass

        def is_connected(self):
            return True

        def close(self):
            pass

        def send_socket_mode_response(self, r):
            pass

    monkeypatch.setattr(slack_sdk, "WebClient", lambda token: web)
    monkeypatch.setattr(sm, "SocketModeClient", FakeSocket)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-1")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-1")
    path = _cfg(tmp_path)
    load = lambda: load_config(path)  # noqa: E731
    faq_only = SlackService(load)
    faq_only.sync()
    assert faq_only.status() == {"state": "off"}  # no chat in this app, and the FAQ bot is off
    svc = SlackService(load, chat=lambda bot: SimpleNamespace(handle=lambda e: seen.append(e) or "started"))
    svc.sync()
    assert svc.status()["state"] == "connected" and svc.web() is web
    clients[0].socket_mode_request_listeners[0](clients[0], SimpleNamespace(
        envelope_id="e1", type="events_api", payload={"event": dm("hi")}))
    _wait(lambda: seen)


# -- through the app -------------------------------------------------------------------

def _app(path, monkeypatch, script):
    provider = ScriptedProvider(script)
    orig = web_state.build_gabe
    monkeypatch.setattr(web_state, "build_gabe", lambda cfg, **kw: orig(cfg, provider=provider, **kw))
    app = create_app(path, run_schedules=False, run_slack=False)
    web = ChatSlack()
    monkeypatch.setattr(app.state.slack, "web", lambda: web)
    from gabe.slack_chat import ChatBridge  # noqa: F401  (the app made one)
    bridge = next(h.__self__ for h in app.state.gabe.session_hooks)
    chat = SlackChat(lambda: load_config(path), SlackFaqBot(lambda: load_config(path), web), bridge.start,
                     known_thread=bridge.known_thread)
    return TestClient(app), chat, web, provider


def test_a_slack_message_runs_as_a_conversation_and_the_answer_goes_back(tmp_path, monkeypatch):
    c, chat, web, provider = _app(_cfg(tmp_path), monkeypatch, [
        StepResult("You have **two** meetings.", [], "done"),
        StepResult("Moved it.", [], "done"),
    ])
    assert chat.handle(chan("<@UBOT> what's on today?")) == "started"
    post = _wait(lambda: [p for p in web.posts if p["text"] != QUEUED])
    assert post[0] == {"channel": "CHELP", "thread_ts": "2.1", "text": "You have *two* meetings.",
                       "unfurl_links": False, "unfurl_media": False}
    prompt = provider.log[0][1]
    assert prompt.startswith("what's on today?") and "Sent to you in Slack by UKYLE, #help" in prompt
    sessions = c.get("/api/sessions").json()
    assert len(sessions) == 1 and sessions[0]["title"].startswith("Slack · ")

    # A reply in the same thread carries on the same conversation, with its memory.
    _wait(lambda: c.get(f"/api/sessions/{sessions[0]['id']}").json()["status"] == "idle")
    assert chat.handle(chan("move the second one", ts="2.2", thread_ts="2.1")) == "started"
    _wait(lambda: len(web.posts) == 2)
    assert web.posts[1]["text"] == "Moved it." and len(c.get("/api/sessions").json()) == 1
    assert [k for k, _ in provider.log].count("user") == 2


def test_approvals_wait_in_the_app_and_slack_is_told(tmp_path, monkeypatch):
    c, chat, web, _ = _app(_cfg(tmp_path), monkeypatch, [
        StepResult("", [ToolCall("1", "send_email", {"to": ["a@b.co"], "subject": "Hi", "body": "Hello"})], "tool_use"),
        StepResult("Sent.", [], "done"),
    ])
    chat.handle(dm("email a@b.co hello"))
    pending = _wait(lambda: [a for a in c.get("/api/approvals").json() if a["status"] == "pending"])
    _wait(lambda: web.posts)
    assert web.posts[0] == {"channel": "DKYLE", "thread_ts": None, "text": WAITING_APPROVAL,
                            "unfurl_links": False, "unfurl_media": False}
    c.post(f"/api/approvals/{pending[0]['id']}", json={"decision": "approve"})
    _wait(lambda: len(web.posts) == 2)
    assert web.posts[1]["text"] == "Sent."


def test_settings_api(tmp_path, monkeypatch):
    c, *_ = _app(_cfg(tmp_path, chat={"enabled": False, "people": []}), monkeypatch, [])
    d = c.get("/api/slack").json()
    assert d["chat"] == {"enabled": False, "people": [], "channels": [], "share": ""}
    assert "reactions:write" in d["manifest"] and d["bot"]["status"] == {"state": "off"}
    assert c.put("/api/slack/chat", json={"enabled": True, "people": ["not-an-id"]}).status_code == 400
    d = c.put("/api/slack/chat", json={"enabled": True, "people": ["U0123ABCD"]}).json()
    assert d["chat"] == {"enabled": True, "people": ["U0123ABCD"], "channels": [], "share": ""}
    d = c.put("/api/slack/chat", json={"share": " Meeting times only. "}).json()
    assert d["chat"] == {"enabled": True, "people": ["U0123ABCD"], "channels": [], "share": "Meeting times only."}
    assert yaml.safe_load((tmp_path / "gabe.yaml").read_text())["integrations"][3]["settings"]["chat"]["enabled"] is True


def test_share_rules_reach_everyone_but_the_owner_in_their_dm(tmp_path):
    from gabe.slack_chat import PROMPT_NOTE, share_note

    chat, started = _chat(_cfg(tmp_path, chat={"share": "Meeting times only."}), ChatSlack(), owner="UOWNER")
    assert chat.handle(dm("when's standup?")) == "started"
    assert started[-1].share == "Meeting times only."
    assert chat.handle(dm("what's in my inbox?", user="UOWNER", ts="1.3")) == "started"
    assert started[-1].share == ""
    assert "Meeting times only." in PROMPT_NOTE.format(who="Kyle", where="#ops", share=share_note("Meeting times only."))
    assert share_note("  ") == ""
    assert ChatSettings.from_dict({"share": " x "}).to_dict()["share"] == "x"
