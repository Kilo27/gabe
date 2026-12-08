"""Follow-ups from the brief and email sorting, and acting on them."""

import json

from fastapi.testclient import TestClient

from gabe.followups import FollowUps, email_item, from_brief, write_draft
from gabe.web.server import create_app

MAIL = {"id": "m1", "account": "", "from": "Aoife Byrne <aoife@venue.ie>", "subject": "Offsite venue"}


def test_brief_follow_ups_are_parsed_and_checked():
    reply = json.dumps([
        {"kind": "task", "title": "Send the board pack", "detail": "Due Friday."},
        {"kind": "reply", "title": "Answer Aoife about dates", "email_id": "m1"},
        {"kind": "reply", "title": "Answer the caterer", "email_id": ""},
        {"kind": "shout", "title": "Nope"},
        {"kind": "prepare", "title": ""},
    ])
    items = from_brief("brief text", lambda prompt: "Here you go:\n" + reply, {"m1": MAIL})
    assert [(i["kind"], i["title"]) for i in items] == [
        ("task", "Send the board pack"), ("reply", "Answer Aoife about dates"), ("task", "Answer the caterer")]
    assert items[1]["email"] == MAIL


def test_store_skips_repeats(tmp_path):
    f = FollowUps(tmp_path / "f.json")
    assert len(f.add([email_item(MAIL, "Wants dates confirmed")])) == 1
    assert f.add([email_item(MAIL)]) == []  # the same email again
    f.close(f.open()[0]["id"])
    assert f.add([email_item(MAIL)]) == []  # even once dealt with
    assert f.open() == []


def test_draft_goes_back_to_the_sender():
    d = write_draft(email_item(MAIL), lambda p: '{"subject": "Offsite venue", "body": "Hi Aoife, yes."}')
    assert d == {"to": ["aoife@venue.ie"], "subject": "Re: Offsite venue", "body": "Hi Aoife, yes."}
    assert write_draft(email_item(MAIL), lambda p: "no json") is None


def test_send_and_dismiss_from_needs_you(config_file):
    c = TestClient(create_app(config_file))
    store = FollowUps(config_file.parent / "data" / "web" / "followups.json")
    reply, task = store.add([email_item(MAIL), {"source": "brief", "kind": "task", "title": "Book the caterer"}])
    assert {i["id"] for i in c.get("/api/followups").json()} == {reply["id"], task["id"]}
    assert c.post(f"/api/followups/{reply['id']}/send", json={"to": [], "body": ""}).status_code == 400
    r = c.post(f"/api/followups/{reply['id']}/send", json={"to": ["aoife@venue.ie"], "subject": "Re: Offsite", "body": "Yes."})
    assert r.json()["status"] == "done", r.json()
    outbox = config_file.parent / "data" / "email" / "outbox"
    assert '"subject": "Re: Offsite"' in next(outbox.glob("*.json")).read_text()
    assert c.post(f"/api/followups/{task['id']}", json={"action": "dismiss"}).json()["status"] == "dismissed"
    assert c.get("/api/followups").json() == []
    assert c.post(f"/api/followups/{task['id']}", json={}).status_code == 404


def test_approve_from_notification_only_simple_items(tmp_path):
    from gabe.desktop import approvable, approve_from_notification
    from gabe.web.state import ApprovalQueue

    class State:
        approvals = ApprovalQueue(tmp_path / "a.json")
        records = []

        def audit(self):
            return self

        def record(self, **kw):
            self.records.append(kw)

    st = State()
    meeting = st.approvals.create(tool="create_event", args={"title": "Sync"})
    email = st.approvals.create(tool="send_email", args={"to": ["a@b.co"]})
    question = st.approvals.create(kind="question", tool="ask_user", args={"question": "?"})
    assert approvable(meeting) and not approvable(email) and not approvable(question)
    assert approve_from_notification(st, meeting["id"])
    assert st.approvals.get(meeting["id"])["status"] == "approved"
    assert not approve_from_notification(st, meeting["id"])  # already decided
    assert not approve_from_notification(st, email["id"])
    assert st.approvals.get(email["id"])["status"] == "pending"
