from gabe.brief_rules import DAILY_FIXED, EMPTY_LINE, format_meetings, tidy
from gabe.integrations.brief import set_last_brief, take_last_briefs


def _ev(title, start, end, guests=(), **kw):
    e = {"title": title, "start": start, "end": end,
         "attendees": [{"name": g, "email": f"{g.lower().replace(' ', '.')}@x.com"} for g in guests]}
    e.update(kw)
    return e


def test_meetings_are_grouped_by_day_with_clean_times():
    events = [
        _ev("Kyle sync", "2026-12-07T09:30:00+00:00", "2026-12-07T09:45:00+00:00", ["Kyle Joyce"]),
        _ev("All hands", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00"),
        _ev("Invoice", "2026-12-13T12:30:00+00:00", "2026-12-13T12:45:00+00:00"),
    ]
    text = format_meetings(events)
    assert text.splitlines()[0] == "**Mon 7 Dec**"
    assert "• **09:30–09:45**  Kyle sync — with Kyle Joyce" in text
    assert "**Sun 13 Dec**" in text
    assert "2026-12-07T" not in text  # no raw timestamps


def test_meetings_needing_an_answer_or_declined_are_marked():
    text = format_meetings([_ev("Party", "2026-12-10T18:15:00+00:00", "2026-12-10T23:15:00+00:00",
                                my_response="needsAction")])
    assert "_(answer needed)_" in text


def test_all_day_events_say_so():
    text = format_meetings([_ev("Conference", "2026-12-09T00:00:00+00:00", "2026-12-10T00:00:00+00:00",
                                all_day=True)])
    assert "**All day**" in text


def test_no_meetings_gives_no_block():
    assert format_meetings([]) == ""


def test_empty_optional_sections_are_removed_and_bullets_made_consistent():
    text = tidy("**Emails**\n- Lorraine: deck\n\n**Overdue**\n- • None\n\n**Quick Action**\n- None", DAILY_FIXED)
    assert "**Overdue**" not in text
    assert "**Quick Action**" not in text
    assert "• Lorraine: deck" in text


def test_empty_fixed_sections_keep_one_clean_line():
    text = tidy("**Emails**\n- None\n\n**Today's meetings**\n\n**Today's tasks**\n- Book venue", DAILY_FIXED)
    assert "**Emails**\n" + EMPTY_LINE in text
    assert "**Today's meetings**\n" + EMPTY_LINE in text
    assert "• Book venue" in text


def test_each_brief_written_for_a_message_is_handed_to_slack_once_in_order():
    set_last_brief("**Emails**\n• one")
    set_last_brief("**Emails**\n• two")
    assert take_last_briefs() == ["**Emails**\n• one", "**Emails**\n• two"]
    assert take_last_briefs() == []


def test_meeting_guests_leave_out_the_person_and_show_readable_names():
    events = [_ev("Sync", "2026-12-07T10:00:00+00:00", "2026-12-07T10:30:00+00:00")]
    events[0]["attendees"] = [{"email": "shea.mascarenhas@dogpatchlabs.com"},
                              {"email": "kyle.joyce@dogpatchlabs.com"},
                              {"email": "25439626@studentmail.ul.ie"}]
    text = format_meetings(events, me=["shea.mascarenhas@dogpatchlabs.com"])
    assert "Kyle Joyce" in text and "a guest" in text
    assert "shea" not in text.lower()


def test_stray_block_tags_are_removed_from_the_brief():
    text = tidy("<meetings>\n**Emails**\n- one\n</meetings>", DAILY_FIXED)
    assert "<meetings>" not in text and "</meetings>" not in text
