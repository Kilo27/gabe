"""Approve from Slack: DMs to the owner, owner-only buttons, messages closed when decided."""

from gabe.slack_approvals import APPROVE, REJECT, SlackApprovals, describe
from gabe.web.state import ApprovalQueue

OWNER = "UOWNER"


class FakeWeb:
    def __init__(self):
        self.posted, self.updated, self.ephemeral = [], [], []

    def chat_postMessage(self, **kw):
        self.posted.append(kw)
        return {"ok": True, "channel": "D1", "ts": f"1.{len(self.posted)}"}

    def chat_update(self, **kw):
        self.updated.append(kw)

    def chat_postEphemeral(self, **kw):
        self.ephemeral.append(kw)


class State:
    def __init__(self, tmp_path):
        self.approvals = ApprovalQueue(tmp_path / "a.json")
        self.records = []

    def audit(self):
        return self

    def record(self, **kw):
        self.records.append(kw)


def setup(tmp_path, on=True):
    st, web = State(tmp_path), FakeWeb()
    sa = SlackApprovals(st, web=lambda: web, owner=lambda: OWNER, enabled=lambda: on, path=lambda: tmp_path / "sent.json")
    return st, web, sa


def press(action, aid, user=OWNER):
    return {"type": "block_actions", "user": {"id": user}, "channel": {"id": "D1"},
            "actions": [{"action_id": action, "value": aid}]}


EMAIL = {"to": ["aoife@venue.ie"], "subject": "Offsite", "body": "Hi Aoife, the 12th works."}


def test_new_approval_is_sent_once_with_full_text(tmp_path):
    st, web, sa = setup(tmp_path)
    rec = st.approvals.create(agent="Communications", tool="send_email", args=EMAIL)
    st.approvals.create(kind="question", tool="ask_user", args={"question": "Which room?"})
    sa.tick()
    sa.tick()
    assert len(web.posted) == 1 and web.posted[0]["channel"] == OWNER
    text = str(web.posted[0]["blocks"])
    assert "Hi Aoife, the 12th works." in text and rec["id"] in text and "aoife@venue.ie" in text


def test_owner_approves_and_message_closes(tmp_path):
    st, web, sa = setup(tmp_path)
    rec = st.approvals.create(tool="send_email", args=EMAIL)
    sa.tick()
    assert sa.handle(press(APPROVE, rec["id"])) == "approved"
    assert st.approvals.get(rec["id"])["status"] == "approved"
    assert "Approved in Slack" in web.updated[-1]["text"]
    assert sa.handle(press(REJECT, rec["id"])) == "already_decided"
    assert st.approvals.get(rec["id"])["status"] == "approved"


def test_someone_else_cannot_decide(tmp_path):
    st, web, sa = setup(tmp_path)
    rec = st.approvals.create(tool="send_email", args=EMAIL)
    sa.tick()
    assert sa.handle(press(APPROVE, rec["id"], user="USOMEONE")) == "not_owner"
    assert st.approvals.get(rec["id"])["status"] == "pending"
    assert web.ephemeral


def test_decided_in_the_app_updates_slack(tmp_path):
    st, web, sa = setup(tmp_path)
    rec = st.approvals.create(tool="send_email", args=EMAIL)
    sa.tick()
    st.approvals.decide(rec["id"], False, None, "", "You (web app)")
    sa.tick()
    assert "Turned down in the Gabe app" in web.updated[-1]["text"]
    sa.tick()
    assert len(web.updated) == 1


def test_off_or_already_waiting_sends_nothing(tmp_path):
    st, web, sa = setup(tmp_path, on=False)
    st.approvals.create(tool="send_email", args=EMAIL)
    sa.tick()
    assert web.posted == []
    st2, web2, _ = setup(tmp_path / "x")
    st2.approvals.create(tool="send_email", args=EMAIL)
    sa2 = SlackApprovals(st2, web=lambda: web2, owner=lambda: OWNER, enabled=lambda: True, path=lambda: tmp_path / "s2.json")
    sa2.tick()
    assert web2.posted == []  # waiting before the app started


def test_describe_keeps_it_readable():
    title, body = describe({"agent": "Scheduler", "tool": "create_event",
                            "args": {"title": "Sync", "attendees": ["a@b.co"], "start": "2026-12-05T10:00"}})
    assert title == "Scheduler needs your OK"
    assert "*Guests:* a@b.co" in body


def test_one_paste_saves_each_token_where_it_belongs(config_file, monkeypatch):
    from fastapi.testclient import TestClient

    from gabe.web.server import create_app

    saved = {}
    monkeypatch.setattr("gabe.desktop.set_secret", lambda name, value: saved.__setitem__(name, value))

    def offline(token):
        raise RuntimeError("offline")

    c = TestClient(create_app(config_file, run_slack=False, slack_reader_factory=offline))
    assert c.post("/api/slack/connect", json={"text": "nothing here"}).status_code == 400
    pasted = "App token: xapp-test\nBot User OAuth Token xoxb-test\nUser OAuth Token: xoxp-test"
    r = c.post("/api/slack/connect", json={"text": pasted}).json()
    assert sorted(r["saved"]) == ["app_token", "bot_token", "user_token"]
    assert saved == {"SLACK_ASSISTANT_BOT_TOKEN": "xoxb-test", "SLACK_ASSISTANT_APP_TOKEN": "xapp-test",
                     "SLACK_USER_TOKEN": "xoxp-test"}
    assert r["enabled"] is True
