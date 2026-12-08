"""Talking to Gabe in Slack (gabe/slack_chat.py)."""

import time

import yaml
from fastapi.testclient import TestClient

import gabe.web.state as web_state
from gabe.config import load_config
from gabe.providers.base import StepResult, ToolCall
from gabe.slack_chat import NOT_ALLOWED, QUEUED, WAITING_APPROVAL, ChatSettings, SlackChat, to_mrkdwn
from gabe.slack_socket import SlackBot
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
    chat = SlackChat(load, SlackBot(web), lambda r: started.append(r) or "started", owner=lambda: owner,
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


def test_strangers_get_a_short_no(tmp_path):
    web = ChatSlack()
    chat, started = _chat(_cfg(tmp_path), web)
    assert chat.handle(dm("read me the boss's email", user="USTRANGER")) == "not_allowed"
    assert web.posts[-1]["text"] == NOT_ALLOWED and not started
    assert chat.handle(chan("chatting in the thread", user="USTRANGER", ts="6.1", thread_ts="2.1")) is None

    # The FAQ bot is its own Slack app: being on doesn't change who Gabe hears.
    (tmp_path / "with_faq").mkdir()
    web = ChatSlack()
    faq_chat, started = _chat(_cfg(tmp_path / "with_faq", faq=True), web)
    assert faq_chat.handle(dm("how do refunds work?", user="UCUST")) == "not_allowed" and not started


def test_the_user_token_owner_is_always_heard(tmp_path):
    chat, started = _chat(_cfg(tmp_path, chat={"people": []}), ChatSlack(), owner="UOWNER")
    assert chat.handle(dm("hi", user="UOWNER")) == "started"
    assert chat.handle(dm("hi", user="UOTHER", ts="1.2")) == "not_allowed"


def test_off_means_nothing_is_taken(tmp_path):
    chat, started = _chat(_cfg(tmp_path, chat={"enabled": False}), ChatSlack())
    assert chat.handle(dm("hi")) is None


def test_settings_round_trip():
    s = ChatSettings.from_dict({"enabled": True, "people": "U1, U2", "channels": ["#ops"]})
    assert s.to_dict() == {"enabled": True, "people": ["U1", "U2"], "channels": ["#ops"], "share": "", "approvals": True}


class FakeSocket:
    clients: list = []

    def __init__(self, app_token, web_client, **kw):
        self.app_token = app_token
        self.socket_mode_request_listeners = []
        self.closed = False
        FakeSocket.clients.append(self)

    def connect(self):
        pass

    def is_connected(self):
        return not self.closed

    def close(self):
        self.closed = True

    def send_socket_mode_response(self, r):
        pass


def _sockets(monkeypatch, web):
    import slack_sdk
    import slack_sdk.socket_mode as sm

    FakeSocket.clients = []
    monkeypatch.setattr(slack_sdk, "WebClient", lambda token: web)
    monkeypatch.setattr(sm, "SocketModeClient", FakeSocket)
    for env in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_ASSISTANT_BOT_TOKEN", "SLACK_ASSISTANT_APP_TOKEN"):
        monkeypatch.delenv(env, raising=False)
    return FakeSocket.clients


def _event(client, event, envelope="e1", **payload):
    from types import SimpleNamespace

    client.socket_mode_request_listeners[0](client, SimpleNamespace(
        envelope_id=envelope, type="events_api", payload={"event": event, **payload}))


def test_gabe_in_slack_runs_alone_on_its_own_tokens(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gabe.faq.slack import SlackService
    from gabe.slack_chat import SlackChatService

    web, seen = ChatSlack(), []
    clients = _sockets(monkeypatch, web)
    path = _cfg(tmp_path)  # chat on, no FAQ bot
    load = lambda: load_config(path)  # noqa: E731
    svc = SlackChatService(load, chat=lambda bot: SimpleNamespace(handle=lambda e: seen.append(e) or "started"))

    # The FAQ bot's tokens are never Gabe's.
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-faq")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-faq")
    svc.sync()
    assert svc.status() == {"state": "missing_tokens", "bot_token": False, "app_token": False} and not clients

    monkeypatch.setenv("SLACK_ASSISTANT_BOT_TOKEN", "xoxb-gabe")
    monkeypatch.setenv("SLACK_ASSISTANT_APP_TOKEN", "xapp-gabe")
    svc.sync()
    assert svc.status()["state"] == "connected" and svc.web() is web and clients[0].app_token == "xapp-gabe"
    _event(clients[0], dm("hi"))
    _wait(lambda: seen)

    faq = SlackService(load)  # the FAQ bot is off: it stays off, whatever Gabe does
    faq.sync()
    assert faq.status() == {"state": "off"} and len(clients) == 1

    # Talking to Gabe turned off, and no user token: nothing to connect for.
    path.write_text(path.read_text().replace("enabled: true", "enabled: false"))
    svc.sync()
    assert svc.status() == {"state": "off"} and clients[0].closed


def test_gabe_in_slack_carries_the_users_message_events(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gabe.slack_chat import SlackChatService

    web, seen, heard = ChatSlack(), [], []
    clients = _sockets(monkeypatch, web)
    monkeypatch.setenv("SLACK_ASSISTANT_BOT_TOKEN", "xoxb-gabe")
    monkeypatch.setenv("SLACK_ASSISTANT_APP_TOKEN", "xapp-gabe")
    path = _cfg(tmp_path, chat={"enabled": False})
    svc = SlackChatService(lambda: load_config(path), chat=lambda bot: SimpleNamespace(handle=lambda e: seen.append(e)),
                           on_message=heard.append, listen=lambda cfg: True)
    svc.sync()  # chat is off, but the user's Slack wants its events
    assert svc.status()["state"] == "connected"

    path.write_text(path.read_text().replace("enabled: false", "enabled: true"))
    svc.stop()
    svc.sync()
    other = {**dm("lunch?", user="UPRIYA"), "channel": "DOTHERS"}  # a DM between two people
    _event(clients[1], other, authorizations=[{"user_id": "UME", "is_bot": False}])
    _event(clients[1], dm("hi"), envelope="e2", authorizations=[{"user_id": "UBOT", "is_bot": True}])
    _wait(lambda: seen)
    time.sleep(0.2)
    assert heard == [other, dm("hi")] and seen == [dm("hi")]  # the user-only DM stays out of chat


def test_the_faq_bot_runs_alone_with_gabe_in_slack_off(tmp_path, monkeypatch):
    from gabe.faq.slack import SlackService
    from gabe.slack_chat import SlackChatService
    from tests.conftest import ScriptedProvider as Scripted
    from tests.test_faq import said

    web = ChatSlack()
    clients = _sockets(monkeypatch, web)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-faq")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-faq")
    (tmp_path / "faq").mkdir()
    (tmp_path / "faq" / "help.md").write_text("Q: How do refunds work?\nA: Email billing.\n")
    path = _cfg(tmp_path, chat={"enabled": False}, faq=True,
                policy={"tools": {"reply_on_slack": "allow"}})
    load = lambda: load_config(path)  # noqa: E731
    gabe = SlackChatService(load, chat=lambda bot: None, on_message=lambda e: None, listen=lambda cfg: False)
    gabe.sync()
    assert gabe.status() == {"state": "off"}
    faq = SlackService(load, provider_factory=lambda cfg: Scripted([said("Email billing.")]))
    faq.sync()
    assert faq.status()["state"] == "connected" and len(clients) == 1 and clients[0].app_token == "xapp-faq"
    _event(clients[0], dm("how do refunds work?", user="UCUST"))
    _wait(lambda: web.posts)
    assert web.posts[0]["text"] == "Email billing."


# -- through the app -------------------------------------------------------------------

def _app(path, monkeypatch, script):
    provider = ScriptedProvider(script)
    orig = web_state.build_gabe
    monkeypatch.setattr(web_state, "build_gabe", lambda cfg, **kw: orig(cfg, provider=provider, **kw))
    app = create_app(path, run_schedules=False, run_slack=False)
    web = ChatSlack()
    monkeypatch.setattr(app.state.slack_chat, "web", lambda: web)
    from gabe.slack_chat import ChatBridge  # noqa: F401  (the app made one)
    bridge = next(h.__self__ for h in app.state.gabe.session_hooks)
    chat = SlackChat(lambda: load_config(path), SlackBot(web), bridge.start,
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
    assert d["chat"] == {"enabled": False, "people": [], "channels": [], "share": "", "approvals": True}
    assert "reactions:write" in d["manifest"] and d["bot"]["status"] == {"state": "off"}
    assert "reactions:write" not in c.get("/api/faq").json().get("manifest", "")  # the FAQ bot's app is its own
    assert c.put("/api/slack/chat", json={"enabled": True, "people": ["not-an-id"]}).status_code == 400
    d = c.put("/api/slack/chat", json={"enabled": True, "people": ["U0123ABCD"]}).json()
    assert d["chat"] == {"enabled": True, "people": ["U0123ABCD"], "channels": [], "share": "", "approvals": True}
    d = c.put("/api/slack/chat", json={"share": " Meeting times only. "}).json()
    assert d["chat"] == {"enabled": True, "people": ["U0123ABCD"], "channels": [], "share": "Meeting times only.", "approvals": True}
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
