from datetime import datetime, timedelta, timezone

import pytest

from gabe.briefing import brief_request
from gabe.integrations import preferences as prefs
from gabe.integrations.checklist import add_items, check, remove, render, uncheck, week_label
from gabe.plans_scan import find_plan_mentions

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)  # a Monday in ISO week 2026-W50
LAST_WEEK = NOW - timedelta(days=7)


# ---- checklist -------------------------------------------------------------

def test_items_are_added_in_the_persons_own_words_and_not_repeated():
    data = {"items": []}
    added = add_items(data, ["Send Lorraine the deck", "  send   Lorraine the deck ", ""], NOW)
    assert added == ["Send Lorraine the deck"]
    assert add_items(data, ["send lorraine the deck"], NOW) == []  # already open


def test_check_then_uncheck_by_text_and_id():
    data = {"items": []}
    add_items(data, ["Book the venue"], NOW)
    assert check(data, "venue", NOW) == "Checked off: Book the venue."
    assert data["items"][0]["done"] is not None
    assert uncheck(data, data["items"][0]["id"]) == "Unchecked: Book the venue."
    assert data["items"][0]["done"] is None


def test_ambiguous_match_changes_nothing_and_asks():
    data = {"items": []}
    add_items(data, ["Email Alex about budget", "Email Sam about budget"], NOW)
    answer = check(data, "budget", NOW)
    assert "More than one item matches" in answer
    assert all(i["done"] is None for i in data["items"])


def test_remove_deletes_an_item():
    data = {"items": []}
    add_items(data, ["Old idea"], NOW)
    assert remove(data, "old idea") == "Removed: Old idea."
    assert data["items"] == []


def test_render_is_neutral_and_shows_what_was_carried_over():
    data = {"items": []}
    add_items(data, ["This week's task"], NOW)
    add_items(data, ["Left from last week"], LAST_WEEK)
    text = render(data, NOW)
    assert "**To do**" in text and "- [ ] This week's task" in text
    assert "**Carried over from earlier weeks**" in text and "- [ ] Left from last week" in text
    for judging_word in ("overdue", "behind", "missed", "should have", "you didn't"):
        assert judging_word not in text.lower()


def test_items_from_notes_keep_where_they_came_from():
    data = {"items": []}
    add_items(data, ["Share the pricing sheet"], NOW, source_note="Granola: Monday all hands")
    assert "(Granola: Monday all hands)" in render(data, NOW)


def test_week_label_is_iso_week():
    assert week_label(NOW) == "2026-W50"


def test_empty_checklist_has_a_plain_message():
    assert "empty" in render({"items": []}, NOW)


# ---- preferences -----------------------------------------------------------

def test_defaults_turn_on_only_calendar_and_email(tmp_path):
    p = prefs.load_prefs(tmp_path)
    assert p["onboarded"] is False
    assert p["sources"]["calendar"] and p["sources"]["email"]
    assert not p["sources"]["slack_plans"] and "granola" not in p["sources"]


def test_choices_are_saved_per_person(tmp_path):
    from gabe.integrations._store import JsonStore

    store = JsonStore(prefs.prefs_path(tmp_path), prefs._fresh())
    store.update(lambda d: d["sources"].update({"slack_plans": True}))
    assert prefs.enabled(tmp_path, "slack_plans") is True
    assert prefs.enabled(tmp_path, "slack_messages") is False


def test_brief_leaves_out_sources_the_person_turned_off():
    text = brief_request(None, None, None, ["calendar", "email"])
    assert "turned these off" in text and "calendar" in text and "email" in text


def test_brief_without_turned_off_sources_has_no_such_note():
    assert "turned these off" not in brief_request(None, None, None, [])


def test_calendar_error_is_not_reported_in_the_brief():
    text = brief_request(None, None, "boom")
    assert "couldn't be checked" not in text


# ---- Slack plan words ------------------------------------------------------

@pytest.mark.parametrize("word", ["coffee", "lunch", "dinner", "meet", "meeting", "let's meet up"])
def test_plan_words_are_found(word):
    msgs = [{"channel": "C1", "user": "U2", "ts": "1.0", "text": f"hey, {word} sometime?"}]
    found = find_plan_mentions(msgs)
    assert len(found) == 1 and found[0]["word"] in word


def test_ordinary_messages_are_ignored():
    msgs = [{"channel": "C1", "user": "U2", "ts": "1.0", "text": "the report is attached"}]
    assert find_plan_mentions(msgs) == []


def test_only_a_short_excerpt_is_kept():
    long = "x" * 500 + " coffee " + "y" * 500
    excerpt = find_plan_mentions([{"text": long}])[0]["excerpt"]
    assert "coffee" in excerpt and len(excerpt) < 200
