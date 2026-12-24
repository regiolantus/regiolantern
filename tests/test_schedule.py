from datetime import UTC, date, datetime, time

import pytest

from regiolantern.schedule import (
    BadInput,
    describe_repeat,
    find_zones,
    moment,
    next_time,
    parse_repeat,
    parse_time,
    parse_zone,
    plan,
)

NEW_YORK = "America/New_York"
# 3pm on a Wednesday in New York
NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("6:30pm", time(18, 30)),
        ("6 PM", time(18)),
        ("6:30 p.m.", time(18, 30)),
        ("18:30", time(18, 30)),
        ("12am", time(0)),
        ("12pm", time(12)),
        ("noon", time(12)),
        ("midnight", time(0)),
    ],
)
def test_reads_times(typed, expected):
    assert parse_time(typed) == expected


@pytest.mark.parametrize("typed", ["6", "25:00", "13pm", "0am", "6:75pm", "soon", ""])
def test_refuses_unclear_times(typed):
    with pytest.raises(BadInput):
        parse_time(typed)


@pytest.mark.parametrize(
    ("clock", "day", "expected"),
    [
        ("6pm", None, datetime(2026, 12, 23, 18)),
        ("9am", None, datetime(2026, 12, 24, 9)),
        ("6pm", "today", datetime(2026, 12, 23, 18)),
        ("9am", "Tomorrow", datetime(2026, 12, 24, 9)),
        ("9am", "fri", datetime(2026, 12, 25, 9)),
        ("6pm", "wednesday", datetime(2026, 12, 23, 18)),
        ("9am", "wednesday", datetime(2026, 12, 30, 9)),
        ("9am", "dec 30", datetime(2026, 12, 30, 9)),
        ("9am", "30th of December", datetime(2026, 12, 30, 9)),
        ("9am", "Dec. 30, 2027", datetime(2027, 12, 30, 9)),
        ("9am", "jan 5", datetime(2027, 1, 5, 9)),
        ("9am", "dec 23", datetime(2027, 12, 23, 9)),
        ("9am", "feb 29", datetime(2028, 2, 29, 9)),
        ("9am", "2027-01-15", datetime(2027, 1, 15, 9)),
    ],
)
def test_finds_the_next_time_a_date_comes_round(clock, day, expected):
    assert plan(clock, day, None, NEW_YORK, NOW) == (expected, frozenset())


@pytest.mark.parametrize(
    "day", ["today", "2026-12-01", "dec 1 2026", "feb 30", "12/30", "2027-13-01", "9999-01-01", "someday"]
)
def test_refuses_dates_that_are_past_or_unclear(day):
    with pytest.raises(BadInput):
        plan("9am", day, None, NEW_YORK, NOW)


@pytest.mark.parametrize(
    ("typed", "days"),
    [
        ("tue, thu", {1, 3}),
        ("every Tuesday and Thursday", {1, 3}),
        ("tues/thurs", {1, 3}),
        ("Mondays & weds", {0, 2}),
        ("daily", set(range(7))),
        ("weekdays", set(range(5))),
        ("weekends", {5, 6}),
        ("weekly", {2}),
    ],
)
def test_reads_repeats(typed, days):
    assert parse_repeat(typed, date(2026, 12, 23)) == days


@pytest.mark.parametrize("typed", ["tue and sometimes", "monthly", "and", "t"])
def test_refuses_unclear_repeats(typed):
    with pytest.raises(BadInput):
        parse_repeat(typed, date(2026, 12, 23))


def test_a_repeat_starts_on_its_first_day():
    assert plan("6pm", None, "tue, thu", NEW_YORK, NOW)[0] == datetime(2026, 12, 24, 18)
    # today's has passed
    assert plan("9am", None, "weekly", NEW_YORK, NOW)[0] == datetime(2026, 12, 30, 9)
    assert plan("6pm", "jan 1", "tue, thu", NEW_YORK, NOW)[0] == datetime(2027, 1, 5, 18)


def test_a_repeat_cannot_start_in_the_past():
    with pytest.raises(BadInput):
        plan("6pm", "2026-12-01", "daily", NEW_YORK, NOW)


def test_repeats_go_from_one_day_to_the_next():
    tuesday = datetime(2026, 12, 29, 23, 0, tzinfo=UTC)
    days = frozenset({1, 3})
    assert next_time(time(18), days, NEW_YORK, tuesday) == datetime(2026, 12, 31, 18)


def test_repeats_keep_their_hour_when_the_clocks_change():
    # they go forward on march 14th 2027
    before = moment(datetime(2027, 3, 13, 18), NEW_YORK)
    after = next_time(time(18), frozenset(range(7)), NEW_YORK, before)
    assert before.hour == 23
    assert moment(after, NEW_YORK) == datetime(2027, 3, 14, 22, tzinfo=UTC)


def test_a_time_the_clocks_skip_or_repeat_comes_once():
    assert moment(datetime(2027, 3, 14, 2, 30), NEW_YORK) == datetime(2027, 3, 14, 7, 30, tzinfo=UTC)
    first = moment(datetime(2026, 11, 1, 1, 30), NEW_YORK)
    assert first == datetime(2026, 11, 1, 5, 30, tzinfo=UTC)
    assert next_time(time(1, 30), frozenset(range(7)), NEW_YORK, first) == datetime(2026, 11, 2, 1, 30)


def test_the_date_is_the_members_own():
    # already thursday in tokyo
    assert plan("9am", "today", None, "Asia/Tokyo", NOW)[0] == datetime(2026, 12, 24, 9)


@pytest.mark.parametrize(
    ("typed", "zone"),
    [
        ("america/new_york", NEW_YORK),
        ("New York", NEW_YORK),
        ("EST", NEW_YORK),
        ("pacific", "America/Los_Angeles"),
        ("utc", "UTC"),
    ],
)
def test_reads_zones(typed, zone):
    assert parse_zone(typed) == zone


@pytest.mark.parametrize("typed", ["", "Narnia", "/", "../../etc/passwd"])
def test_refuses_unknown_zones(typed):
    with pytest.raises(BadInput):
        parse_zone(typed)


def test_suggests_zones():
    assert find_zones("york")[0] == NEW_YORK
    assert find_zones("est")[0] == NEW_YORK
    assert NEW_YORK in find_zones("")


def test_describes_repeats():
    assert describe_repeat({3, 1}) == "every Tue and Thu"
    assert describe_repeat({0, 2, 4}) == "every Mon, Wed and Fri"
    assert describe_repeat({4}) == "every Fri"
    assert describe_repeat(range(7)) == "every day"
    assert describe_repeat(range(5)) == "every weekday"
