"""Recurrence rules: five-field cron in an IANA zone, or an ISO 8601 repeating interval."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ._values import CATCH_UP, JobsError, ScheduleSpec, _items, _name

MIN_PERIOD = timedelta(seconds=60)
MAX_YEARS_AHEAD = 8
_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_FIELD = re.compile(r"(\*|\d+(?:-\d+)?)(?:/(\d+))?")
_DURATION = re.compile(
    r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?"
)


class Recurrence(Protocol):
    def next_after(self, after: datetime) -> datetime | None:
        """The first firing strictly after `after`, as an aware UTC datetime."""
        ...


def _field(text: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        match = _FIELD.fullmatch(part)
        if match is None:
            raise JobsError("invalid_request", "when")
        base, step_text = match.groups()
        step = int(step_text) if step_text else 1
        if base == "*":
            start, end = low, high
        else:
            start_text, _, end_text = base.partition("-")
            start = int(start_text)
            end = int(end_text) if end_text else (high if step_text else start)
        if step < 1 or not low <= start <= end <= high:
            raise JobsError("invalid_request", "when")
        values.update(range(start, end + 1, step))
    return frozenset(values)


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 is Sunday
    any_day: bool
    any_weekday: bool
    zone: ZoneInfo

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        in_month = day.day in self.days
        in_week = (day.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:
            return in_month and in_week
        return in_month or in_week

    def _wall_times(self, day: date) -> Iterator[datetime]:
        for hour in sorted(self.hours):
            for minute in sorted(self.minutes):
                naive = datetime(day.year, day.month, day.day, hour, minute)
                local = naive.replace(tzinfo=self.zone)
                utc = local.astimezone(UTC)
                if utc.astimezone(self.zone).replace(tzinfo=None) == naive:
                    yield utc  # a skipped wall time never round-trips; a repeated one fires once

    def next_after(self, after: datetime) -> datetime | None:
        start = after.astimezone(self.zone).date()
        for offset in range(MAX_YEARS_AHEAD * 366):
            day = start + timedelta(days=offset)
            if not self._day_matches(day):
                continue
            for utc in self._wall_times(day):
                if utc > after:
                    return utc
        return None


@dataclass(frozen=True)
class Interval:
    start: datetime
    period: timedelta

    def next_after(self, after: datetime) -> datetime | None:
        if after < self.start:
            return self.start
        steps = (after - self.start) // self.period + 1
        return self.start + steps * self.period


def _cron(when: str, zone: ZoneInfo) -> Cron:
    fields = when.split()
    if len(fields) != 5:
        raise JobsError("invalid_request", "when")
    sets = [_field(text, *bounds) for text, bounds in zip(fields, _RANGES, strict=True)]
    weekdays = frozenset(day % 7 for day in sets[4])
    return Cron(
        sets[0],
        sets[1],
        sets[2],
        sets[3],
        weekdays,
        fields[2].startswith("*"),
        fields[4].startswith("*"),
        zone,
    )


def _duration(text: str) -> timedelta:
    match = _DURATION.fullmatch(text)
    if match is None or text in {"P", "PT"} or text.endswith("T"):
        raise JobsError("invalid_request", "when")
    weeks, days, hours, minutes, seconds = (int(g or 0) for g in match.groups())
    return timedelta(
        weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds
    )


def _interval(when: str) -> Interval:
    parts = when.split("/")
    if len(parts) != 3 or parts[0] != "R":
        raise JobsError("invalid_request", "when")
    try:
        start = datetime.fromisoformat(parts[1])
    except ValueError:
        raise JobsError("invalid_request", "when") from None
    period = _duration(parts[2])
    if start.tzinfo is None or period < MIN_PERIOD:
        raise JobsError("invalid_request", "when")
    return Interval(start.astimezone(UTC), period)


def recurrence(when: str, timezone: str) -> Recurrence:
    """Parse `when`; `timezone` only affects cron. Raises `invalid_request`."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise JobsError("invalid_request", "timezone") from None
    return _interval(when) if when.startswith("R/") else _cron(when, zone)


def next_firings(rule: Recurrence, after: datetime, count: int) -> list[datetime]:
    out: list[datetime] = []
    cursor = after
    while len(out) < count:
        following = rule.next_after(cursor)
        if following is None:
            break
        out.append(following)
        cursor = following
    return out


def parse_schedules(raw: object) -> tuple[ScheduleSpec, ...]:
    """Parse `{schedules: [...]}` or the bare list; recurrence and zone are validated."""
    specs = []
    for item in _items(raw, "schedules"):
        if not set(item) <= {"id", "function", "when", "timezone", "catch_up"}:
            raise JobsError("invalid_request", "schedules")
        when, zone = item.get("when"), item.get("timezone")
        catch_up = item.get("catch_up", "none")
        if (
            not isinstance(when, str)
            or not isinstance(zone, str)
            or catch_up not in CATCH_UP
        ):
            raise JobsError("invalid_request", "schedules")
        spec = ScheduleSpec(
            _name(item.get("id"), "id"),
            _name(item.get("function"), "function"),
            when,
            zone,
            str(catch_up),
        )
        recurrence(spec.when, spec.timezone)  # raises invalid_request
        specs.append(spec)
    if len({spec.id for spec in specs}) != len(specs):
        raise JobsError("invalid_request", "duplicate schedule")
    return tuple(specs)


_WEEKDAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")


def _quartz_list(values: frozenset[int], low: int, high: int) -> str:
    if values == frozenset(range(low, high + 1)):
        return "*"
    return ",".join(str(value) for value in sorted(values))


def _quartz_cron(rule: Cron) -> str:
    day_free = rule.days == frozenset(range(1, 32))
    week_free = rule.weekdays == frozenset(range(7))
    if not day_free and not week_free:
        raise JobsError("unsupported_schedule", "day-of-month and weekday together")
    day, week = "*", "?"
    if not day_free:
        day = _quartz_list(rule.days, 1, 31)
    elif not week_free:
        day, week = "?", ",".join(_WEEKDAYS[d] for d in sorted(rule.weekdays))
    minute = _quartz_list(rule.minutes, 0, 59)
    hour = _quartz_list(rule.hours, 0, 23)
    month = _quartz_list(rule.months, 1, 12)
    return f"0 {minute} {hour} {day} {month} {week}"


def _quartz_interval(rule: Interval) -> str:
    seconds = int(rule.period.total_seconds())
    start = rule.start
    if start.second == 0 and seconds % 60 == 0:
        minutes = seconds // 60
        if minutes < 60 and 60 % minutes == 0 and start.minute % minutes == 0:
            return f"0 {start.minute % minutes}/{minutes} * * * ?"
        hours = seconds // 3600
        aligned = start.minute == 0 and seconds % 3600 == 0
        if aligned and hours < 24 and 24 % hours == 0 and start.hour % hours == 0:
            return f"0 0 {start.hour % hours}/{hours} * * ?"
    raise JobsError("unsupported_schedule", "interval is not a whole-grid period")


def to_quartz(when: str, timezone: str) -> tuple[str, str]:
    """The Quartz cron expression and zone for a platform scheduler such as Databricks Jobs.

    Raises `unsupported_schedule` when Quartz cannot say the same thing: a cron that
    restricts both day-of-month and weekday (Quartz has no "either"), or an interval
    that is not a whole-grid period of minutes or hours aligned to the day.
    """
    rule = recurrence(when, timezone)
    if isinstance(rule, Cron):
        return _quartz_cron(rule), timezone
    if isinstance(rule, Interval):
        return _quartz_interval(rule), "UTC"
    raise JobsError("unsupported_schedule", when)
