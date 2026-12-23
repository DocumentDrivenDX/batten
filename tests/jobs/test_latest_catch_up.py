"""`catch_up: latest` must find the current slot without walking every missed firing."""

from datetime import UTC, datetime, timedelta

from batten.jobs import due_firings
from batten.jobs._cron import recurrence


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def test_due_firings_latest_finds_the_current_slot_without_a_long_walk():
    # A schedule armed long ago must not walk every missed slot (CONTRACT-020 rule 2).
    now = utc(2026, 12, 21, 12, 0, 30)
    armed = now - timedelta(days=80, seconds=30)  # 115,200 minutely slots behind
    latest = utc(2026, 12, 21, 12, 0)
    assert due_firings(recurrence("* * * * *", "UTC"), "latest", armed, None, now) == [
        latest
    ]
    assert due_firings(
        recurrence(f"R/{armed.isoformat()}/PT1M", "UTC"), "latest", armed, None, now
    ) == [latest]
    stale_last = utc(2026, 12, 10, 22, 40)
    assert due_firings(
        recurrence("*/10 * * * *", "UTC"), "latest", armed, stale_last, now
    ) == [utc(2026, 12, 21, 12, 0)]
    quiet = utc(2026, 12, 21, 11, 59, 50)  # annual rule: nothing due in range
    assert (
        due_firings(recurrence("0 0 1 1 *", "UTC"), "latest", armed, None, quiet) == []
    )


def test_due_firings_latest_survives_firings_under_a_minute_apart():
    # Africa/Bissau changed offset at this instant, so two real firings land under a
    # minute apart; the latest is the one at 01:00:00, not the stray before it.
    rule = recurrence("* * * * *", "Africa/Bissau")
    armed = datetime(1912, 1, 1, 0, 59, 19, tzinfo=UTC)
    now = datetime(1912, 1, 1, 1, 0, 0, tzinfo=UTC)
    assert due_firings(rule, "latest", armed, None, now) == [now]
