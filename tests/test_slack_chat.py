from gabe.agent import Unfinished
from gabe.slack_chat import ACK, SlackChat, allowed_users, should_answer

ME = "U_ME"
BOT = "U_BOT"


def _dm(**kw):
    base = {"type": "message", "channel_type": "im", "channel": "D1", "user": ME,
            "text": "what's on today?", "ts": "1.0"}
    base.update(kw)
    return base


class FakeWeb:
    def __init__(self):
        self.posted = []

    def chat_postMessage(self, channel, text):
        self.posted.append((channel, text))

    def texts(self):
        return [t for _, t in self.posted]


class FakeAgent:
    def __init__(self, reply="ok", error=None):
        self.reply, self.error, self.sent = reply, error, []

    def send(self, text):
        self.sent.append(text)
        if self.error:
            raise self.error
        return self.reply


def _factory(agent):
    return lambda: agent


def test_allow_list_parses_comma_separated_ids():
    assert allowed_users(" U1, U2 ,,") == {"U1", "U2"}
    assert allowed_users(None) == set()


def test_only_direct_messages_from_allowed_people_are_answered():
    allowed = {ME}
    assert should_answer(_dm(), allowed, BOT)
    assert not should_answer(_dm(user="U_OTHER"), allowed, BOT)  # not on the list
    assert not should_answer(_dm(channel_type="channel"), allowed, BOT)  # channels ignored
    assert not should_answer(_dm(bot_id="B1"), allowed, BOT)  # bots ignored
    assert not should_answer(_dm(subtype="message_changed"), allowed, BOT)  # edits ignored
    assert not should_answer(_dm(text="   "), allowed, BOT)  # empty messages ignored
    assert not should_answer(_dm(user=BOT), {BOT}, BOT)  # never talk to itself


def test_strangers_get_no_reply():
    web = FakeWeb()
    chat = SlackChat(web, BOT, {ME}, _factory(FakeAgent()))
    assert chat.handle(_dm(user="U_OTHER")) == "ignored"
    assert web.posted == []


def test_person_gets_one_acknowledgement_then_the_answer():
    web, agent = FakeWeb(), FakeAgent(reply="Nothing urgent.")
    chat = SlackChat(web, BOT, {ME}, _factory(agent))
    assert chat.handle(_dm()) == "answered"
    assert web.texts() == [ACK, "Nothing urgent."]
    assert all(channel == "D1" for channel, _ in web.posted)
    assert agent.sent == ["what's on today?"]


def test_conversation_is_kept_until_reset():
    made = []

    def make():
        a = FakeAgent()
        made.append(a)
        return a

    chat = SlackChat(FakeWeb(), BOT, {ME}, make)
    chat.handle(_dm(ts="1.0"))
    chat.handle(_dm(ts="2.0", text="and tomorrow?"))
    assert len(made) == 1 and made[0].sent == ["what's on today?", "and tomorrow?"]
    chat.handle(_dm(ts="3.0", text="/reset"))
    chat.handle(_dm(ts="4.0", text="hello again"))
    assert len(made) == 2 and made[1].sent == ["hello again"]


def test_same_message_is_not_answered_twice():
    web = FakeWeb()
    chat = SlackChat(web, BOT, {ME}, _factory(FakeAgent()))
    chat.handle(_dm(ts="5.0"))
    posted_before = len(web.posted)
    assert chat.handle(_dm(ts="5.0")) == "duplicate"
    assert len(web.posted) == posted_before


def test_unexpected_failure_is_reported_not_raised():
    web = FakeWeb()
    chat = SlackChat(web, BOT, {ME}, _factory(FakeAgent(error=RuntimeError("boom"))))
    chat.handle(_dm())
    assert "Something went wrong" in web.texts()[-1]


def test_unfinished_work_sends_partial_answer_and_the_reason():
    web = FakeWeb()
    err = Unfinished("Gabe couldn't do it: Inbox roles are not active.", "Here is your calendar.")
    chat = SlackChat(web, BOT, {ME}, _factory(FakeAgent(error=err)))
    chat.handle(_dm())
    reply = web.texts()[-1]
    assert reply.startswith("Here is your calendar.")
    assert "couldn't finish all of that" in reply
    assert "Inbox roles are not active" in reply
