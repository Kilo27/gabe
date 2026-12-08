from datetime import datetime, timedelta, timezone

from gabe.brief_rules import (
    DAILY_FIXED,
    DAILY_OPTIONAL,
    EMPTY_LINE,
    NUDGE_HEADING,
    WEEKLY_OPTIONAL,
    detect_nudges,
    filter_emails,
    filter_events,
    format_brief,
    is_actionable,
    load_surfaced,
    mark_surfaced,
    message_from_gmail,
    new_nudges,
    save_surfaced,
)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)


def _mail(**kw):
    base = {"from": "Lorraine <lorraine@dogpatchlabs.com>", "subject": "Hi", "labels": ["INBOX"],
            "list_unsubscribe": False, "unread": True, "received": NOW - timedelta(hours=2)}
    base.update(kw)
    return base


def _headers(text):
    return [line.strip("*") for line in text.splitlines() if line.startswith("**")]


# ---- email ---------------------------------------------------------------

def test_default_email_mode_is_read():
    msgs = [_mail(unread=True), _mail(unread=False, subject="read one")]
    kept = filter_emails(msgs, {"mode": "read"}, NOW)
    assert [m["subject"] for m in kept] == ["read one"]


def test_the_person_can_choose_unread_both_or_none():
    msgs = [_mail(unread=True), _mail(unread=False)]
    assert len(filter_emails(msgs, {"mode": "unread"}, NOW)) == 1
    assert len(filter_emails(msgs, {"mode": "both"}, NOW)) == 2
    assert filter_emails(msgs, {"mode": "none"}, NOW) == []


def test_daily_window_is_24_hours_plus_old_urgent_unread():
    old = _mail(received=NOW - timedelta(days=3))
    old_urgent = _mail(received=NOW - timedelta(days=3), labels=["INBOX", "IMPORTANT"])
    kept = filter_emails([old, old_urgent, _mail()], {"mode": "both"}, NOW, mode="daily")
    assert len(kept) == 2


def test_weekly_window_is_7_days_and_actionable_only():
    newsletter = _mail(list_unsubscribe=True)
    notification = _mail(**{"from": "Granola <notifications@mail.example.com>"})
    real = _mail(received=NOW - timedelta(days=5))
    too_old = _mail(received=NOW - timedelta(days=9))
    kept = filter_emails([newsletter, notification, real, too_old], {"mode": "both"}, NOW, mode="weekly")
    assert kept == [real]


def test_actionable_drops_promotions_and_noreply():
    assert not is_actionable(_mail(labels=["CATEGORY_PROMOTIONS"]))
    assert not is_actionable(_mail(**{"from": "no-reply@shop.com"}))
    assert is_actionable(_mail())


def test_gmail_dates_are_read_as_times():
    m = message_from_gmail({"date": "Mon, 07 Dec 2026 08:30:00 +0000", "from": "a@b.com"}, NOW)
    assert m["received"] == datetime(2026, 12, 7, 8, 30, tzinfo=timezone.utc)


# ---- calendar ------------------------------------------------------------

def _event(title, start, people=()):
    return {"title": title, "start": start, "attendees": [{"name": p} for p in people]}


def test_vip_only_keeps_meetings_with_that_person():
    events = [_event("Kyle sync", NOW, ["Kyle Joyce"]), _event("Finance", NOW, ["Sam"])]
    assert [e["title"] for e in filter_events(events, {"only": ["Kyle"]})] == ["Kyle sync"]


def test_vip_highlight_keeps_everything_and_sorts_them_first():
    early = _event("Finance", NOW, ["Sam"])
    later = _event("Lorraine 1:1", NOW + timedelta(hours=2), ["Lorraine Curham"])
    kept = filter_events([early, later], {"highlight": ["Lorraine"]})
    assert [e["title"] for e in kept] == ["Lorraine 1:1", "Finance"]
    assert kept[0]["highlight"] is True


# ---- nudges --------------------------------------------------------------

def _chat(text, ts="1733560000.1", sender_id="U_SARAH", name="Sarah"):
    return {"ts": ts, "sender_id": sender_id, "sender_name": name, "text": text,
            "sent": NOW - timedelta(days=1)}


def test_casual_meetup_intent_is_detected():
    for text in ["let's grab coffee", "want to get lunch?", "free for tea on Thursday?", "we should catch up soon"]:
        assert detect_nudges([_chat(text)]), text


def test_ordinary_chat_is_not_a_nudge():
    assert detect_nudges([_chat("the report is attached")]) == []


def test_booked_meetings_are_not_nudged():
    nudges = detect_nudges([_chat("let's grab coffee")])
    assert new_nudges(nudges, [_event("Coffee", NOW, ["Sarah Lee"])], {}) == []


def test_a_nudge_is_shown_once_and_never_again(tmp_path):
    nudges = detect_nudges([_chat("let's grab coffee")])
    assert len(new_nudges(nudges, [], load_surfaced(tmp_path))) == 1
    save_surfaced(tmp_path, mark_surfaced(load_surfaced(tmp_path), nudges, NOW))
    assert new_nudges(nudges, [], load_surfaced(tmp_path)) == []  # remembered across runs


def test_the_same_person_in_a_new_message_is_a_new_nudge():
    surfaced = mark_surfaced({}, detect_nudges([_chat("let's grab coffee", ts="1.0")]), NOW)
    second = detect_nudges([_chat("lunch next week?", ts="2.0")])
    assert len(new_nudges(second, [], surfaced)) == 1


# ---- layout --------------------------------------------------------------

def test_daily_fixed_sections_always_show_and_empty_ones_say_none_today():
    text = format_brief({"Today's meetings": ["09:30 Shea x Lorraine"]})
    assert _headers(text) == DAILY_FIXED
    assert text.count(EMPTY_LINE) == 2  # emails and tasks are empty


def test_optional_sections_only_appear_with_data():
    text = format_brief({"Today's meetings": [], "Overdue": ["Send the deck"]})
    assert _headers(text) == DAILY_FIXED + ["Overdue"]
    assert NUDGE_HEADING not in text
    assert "Quick Action" not in text


def test_the_nudge_heading_is_in_case_you_missed_it():
    text = format_brief({NUDGE_HEADING: ["💬 **Sarah** mentioned coffee"]})
    assert NUDGE_HEADING in _headers(text)
    assert "Unscheduled" not in text


def test_weekly_shows_only_sections_with_data():
    text = format_brief({"Overdue backlog": ["Old report"]}, weekly=True)
    assert _headers(text) == ["Overdue backlog"]
    assert "None today" not in text


def test_no_watch_list_or_owner_metadata_in_the_layout():
    everything = format_brief({name: ["x"] for name in DAILY_FIXED + DAILY_OPTIONAL})
    assert "Watch" not in everything and "Suggested owner" not in everything
    assert set(WEEKLY_OPTIONAL).isdisjoint({"Watch list"})
