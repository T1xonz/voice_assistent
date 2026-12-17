"""Календарные границы и разбор исходной фразы без SDK и Redis."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.temporal import local_instant, parse_time
from app.understanding import Extraction

ZONE = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 12, 17, 16, 27, tzinfo=ZONE)


def test_relative_day_schema():
    fields = Extraction(outcome="create", relative_days=2, at="10:00")
    assert fields.relative_days == parse_time("через два дня в 10", NOW, ZONE).relative_days
    for extra in ({"after_seconds": 172800}, {"day": "завтра"}):
        with pytest.raises(ValidationError):
            Extraction(outcome="create", relative_days=2, at="10:00", **extra)


@pytest.mark.parametrize(("stamp", "text", "day"), [
    ("2027-01-31", "через месяц", "2027-02-28"),
    ("2028-01-31", "через месяц", "2028-02-29"),
    ("2028-02-29", "через год", "2029-02-28"),
    ("2027-12-31", "первого числа следующего месяца", "2028-01-01"),
    ("2026-12-17", "через месяц в пятницу вечером", "2027-01-22"),
])
def test_calendar_edges(stamp, text, day):
    parsed = parse_time(text, datetime.fromisoformat(stamp).replace(tzinfo=ZONE), ZONE)
    assert parsed.day.isoformat() == day


def test_wall_time_and_elapsed_hours_are_different():
    zone = ZoneInfo("Europe/Berlin")
    start = datetime(2026, 3, 28, 10, tzinfo=zone)
    elapsed = parse_time("через 48 часов", start, zone)
    wall = parse_time("через два дня в 10 утра", start, zone)
    assert elapsed.instant.astimezone(zone).hour == 11
    assert elapsed.instant - local_instant(wall.day, wall.clock, zone) == timedelta(hours=1)


@pytest.mark.parametrize(("text", "seconds"), [
    ("через два часа, 15 минут", 8100),
    ("спустя 20 мин", 1200),
    ("через два дня, точнее через три дня", 259200),
    ("через 1 час и пять минут", 3900),
])
def test_intervals(text, seconds):
    assert parse_time(text, NOW, ZONE).instant == NOW + timedelta(seconds=seconds)


def test_evening_choice_applies_to_both_hours():
    options = parse_time("в 9 или 10 вечера", NOW, ZONE)
    assert options.clocks == (time(21), time(22)) and options.clock is None


def test_two_fully_specified_events():
    result = parse_time("завтра в 10:00 встреча, а в 12:00 обед", NOW, ZONE)
    assert result.multiple


def test_clock_with_preposition_na():
    result = parse_time("напомни завтра на 9 часов забрать заказ", NOW, ZONE)
    assert result.clock == time(9) and not result.duration
