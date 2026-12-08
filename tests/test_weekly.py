from datetime import datetime, timezone

from gabe.briefing import next_targets
from gabe.integrations.preferences import DEFAULT_WEEKLY, load_prefs

MON = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)  # a Monday


def test_weekly_brief_is_off_by_default(tmp_path):
    assert load_prefs(tmp_path)["weekly"] == DEFAULT_WEEKLY
    assert DEFAULT_WEEKLY["on"] is False


def test_unscheduled_weekly_brief_is_never_due():
    daily, weekly_at = next_targets(MON, "08:00", ["mon", "tue", "wed", "thu", "fri"],
                                    {"on": False, "day": "fri"})
    assert weekly_at is None
    assert daily.hour == 8


def test_scheduled_weekly_brief_is_due_on_its_day_at_the_brief_time():
    daily, weekly_at = next_targets(MON, "08:00", ["mon", "tue", "wed", "thu", "fri"],
                                    {"on": True, "day": "fri"})
    assert weekly_at.weekday() == 4  # Friday
    assert (weekly_at.hour, weekly_at.minute) == (8, 0)
    assert weekly_at > MON


def test_weekly_brief_can_be_scheduled_for_another_day(tmp_path):
    from gabe.integrations._store import JsonStore
    from gabe.integrations.preferences import prefs_path, _fresh

    store = JsonStore(prefs_path(tmp_path), _fresh())
    store.update(lambda d: d.update(weekly={"on": True, "day": "mon"}))
    assert load_prefs(tmp_path)["weekly"] == {"on": True, "day": "mon"}
