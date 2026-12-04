"""Approvals waiting when the app closes are kept for the chat that resumes."""

import threading

from gabe.web.state import ApprovalQueue


def pending(q, **kw):
    return q.create(session_id="s1", message_id="m1", tool="send_email", args={"to": ["a@x.ie"]}, **kw)


def test_chat_approval_survives_restart_and_is_picked_up(tmp_path):
    path = tmp_path / "approvals.json"
    old = pending(ApprovalQueue(path))
    q = ApprovalQueue(path)  # restart
    assert q.get(old["id"])["status"] == "pending"
    assert q.is_live(old["id"])
    again = q.create(session_id="s1", message_id="m2", tool="send_email", args={"to": ["b@x.ie"]})
    assert again["id"] == old["id"]
    assert q.get(old["id"])["args"] == {"to": ["b@x.ie"]}
    threading.Timer(0.05, lambda: q.decide(old["id"], True, None, "", "me")).start()
    assert q.wait(old["id"])["status"] == "approved"


def test_decided_while_closed_returns_at_once(tmp_path):
    path = tmp_path / "approvals.json"
    old = pending(ApprovalQueue(path))
    q = ApprovalQueue(path)
    q.decide(old["id"], False, None, "not now", "me")
    rec = q.create(session_id="s1", message_id="m2", tool="send_email", args={})
    assert rec["id"] == old["id"]
    assert q.wait(rec["id"])["note"] == "not now"


def test_unclaimed_is_expired_when_resumed_chat_finishes(tmp_path):
    path = tmp_path / "approvals.json"
    old = pending(ApprovalQueue(path))
    q = ApprovalQueue(path)
    q.release("s1")
    assert q.get(old["id"])["status"] == "expired"
    assert not q.is_live(old["id"])


def test_approval_without_a_chat_still_expires(tmp_path):
    path = tmp_path / "approvals.json"
    rec = ApprovalQueue(path).create(tool="send_email", args={})
    assert ApprovalQueue(path).get(rec["id"])["status"] == "expired"


def test_member_rules_only_make_things_stricter():
    from gabe.policy import Decision, Policy
    from gabe.team import Member
    from gabe.tools.registry import Risk, Tool

    send = Tool("send_email", "", {}, lambda **k: None, Risk.EXTERNAL, "gmail")
    note = Tool("remember", "", {}, lambda **k: None, Risk.WRITE, "memory")
    company = Policy.from_config({"tools": {"send_email": "allow"}})
    m = Member(id="x", name="X", freedom="trusted", rules={"send_email": "ask", "remember": "deny"})
    assert m.policy(company).decide(send) is Decision.ASK
    assert m.policy(company).decide(note) is Decision.DENY
    strict = Policy.from_config({"tools": {"send_email": "deny"}})
    assert m.policy(strict).decide(send) is Decision.DENY  # can't loosen the company rule
