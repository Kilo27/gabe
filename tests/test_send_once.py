from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from gabe.briefing import _record_sent, _sent_recently

NOW = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)


def test_the_same_brief_is_not_sent_twice_within_ten_minutes(tmp_path):
    cfg = SimpleNamespace(data_dir=tmp_path)
    assert not _sent_recently(cfg, "daily", NOW)
    _record_sent(cfg, "daily", NOW)
    assert _sent_recently(cfg, "daily", NOW + timedelta(minutes=1))
    assert not _sent_recently(cfg, "daily", NOW + timedelta(minutes=11))


def test_daily_and_weekly_are_tracked_separately(tmp_path):
    cfg = SimpleNamespace(data_dir=tmp_path)
    _record_sent(cfg, "daily", NOW)
    assert not _sent_recently(cfg, "weekly", NOW + timedelta(minutes=1))
