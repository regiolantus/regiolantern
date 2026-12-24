"""Works out when a reminder is due, from what someone typed and the clock where they live.

A reminder is kept as the local time it was set for, so "6pm" stays 6pm when the clocks change.
"""

import re
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, time, timedelta
from functools import cache
from zoneinfo import ZoneInfo, available_timezones

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip
EVERY_DAY = frozenset(range(7))
WEEKDAYS = frozenset(range(5))
WEEKENDS = EVERY_DAY - WEEKDAYS

MAX_YEARS_AHEAD = 10

# what people call their zone. abbreviations like EST exist as zones of their own, but those
# ignore daylight saving, which is never what someone typing one means
ZONE_NICKNAMES = {
    "eastern": "America/New_York", "est": "America/New_York", "edt": "America/New_York",
    "central": "America/Chicago", "cst": "America/Chicago", "cdt": "America/Chicago",
    "mountain": "America/Denver", "mst": "America/Denver", "mdt": "America/Denver",
    "pacific": "America/Los_Angeles", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "uk": "Europe/London", "bst": "Europe/London",
    "cet": "Europe/Paris", "cest": "Europe/Paris",
    "ist": "Asia/Kolkata", "india": "Asia/Kolkata",
    "china": "Asia/Shanghai",
    "jst": "Asia/Tokyo", "japan": "Asia/Tokyo",
    "aest": "Australia/Sydney", "aedt": "Australia/Sydney",
    "gmt": "UTC",
}  # fmt: skip


class BadInput(ValueError):
    """Something typed can't be used. The message is shown to whoever typed it."""


# --- time zones ------------------------------------------------------------------


@cache
def zone_names() -> tuple[str, ...]:
    """Zones named after a place, plus UTC."""
    places = (z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/")))
    return (*sorted(places), "UTC")


def find_zones(typed: str) -> list[str]:
    """Zones that fit what was typed, likeliest first. Nothing typed gives the common ones."""
    query = typed.strip().lower().replace(" ", "_")
    if not query:
        return list(dict.fromkeys(ZONE_NICKNAMES.values()))
    nicknamed = [zone for name, zone in ZONE_NICKNAMES.items() if name.startswith(query)]
    matches = [zone for zone in zone_names() if query in zone.lower()]
    # "york" should find New_York before anything that has it mid-word
    matches.sort(key=lambda zone: not re.search(rf"(^|[/_]){re.escape(query)}", zone.lower()))
    return list(dict.fromkeys(nicknamed + matches))


def parse_zone(typed: str) -> str:
    query = typed.strip().lower().replace(" ", "_")
    if query in ZONE_NICKNAMES:
        return ZONE_NICKNAMES[query]
    for zone in zone_names():
        if zone.lower() == query:
            return zone
    # just the city
    cities = [zone for zone in zone_names() if query and zone.lower().endswith(f"/{query}")]
    if len(cities) == 1:
        return cities[0]
    raise BadInput(
        f"I don't know the time zone “{typed[:50]}”. Pick one from the list that appears as you type, "
        "such as `America/New_York`."
    )


# --- times, dates and repeats ----------------------------------------------------


def parse_time(typed: str) -> time:
    text = typed.strip().lower()
    if text in ("noon", "midnight"):
        return time(12 if text == "noon" else 0)
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(?:([ap])\.?m\.?)?", text, re.ASCII)
    # a bare "6" could be morning or evening
    if match and (match[2] or match[3]):
        hour, minute, half = int(match[1]), int(match[2] or 0), match[3]
        if half and 1 <= hour <= 12:
            hour = hour % 12 + (12 if half == "p" else 0)
        elif half:
            hour = 24
        if hour < 24 and minute < 60:
            return time(hour, minute)
    raise BadInput(f"I can't read “{typed[:50]}” as a time. Try `6:30pm` or `18:30`.")


def weekday(word: str) -> int | None:
    """tu, tue, tues, tuesday and tuesdays are all 1."""
    word = word.removesuffix("s")
    return next((n for n, name in enumerate(DAYS) if len(word) >= 2 and name.lower().startswith(word)), None)


def month(word: str) -> int | None:
    return next(
        (n for n, name in enumerate(MONTHS, 1) if len(word) >= 3 and name.lower().startswith(word)), None
    )


def possible_dates(typed: str | None, today: date) -> Iterator[date]:
    """The dates something typed could mean, soonest first and none before today."""
    text = (typed or "").strip().lower()
    if not text:
        yield today
        yield today + timedelta(days=1)
        return
    if text in ("today", "tomorrow"):
        yield today + timedelta(days=text == "tomorrow")
        return
    if (day := weekday(text)) is not None:
        ahead = (day - today.weekday()) % 7
        yield today + timedelta(days=ahead)
        yield today + timedelta(days=ahead + 7)
        return

    problem = BadInput(
        f"I can't read “{typed[:50]}” as a date. Try `tomorrow`, `friday`, `dec 30` or `2027-01-15`."
    )
    year = None
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text, re.ASCII):
        year, month_number, day = (int(part) for part in match.groups())
    else:
        ordinal = r"(\d{1,2})(?:st|nd|rd|th)?"
        with_year = r"(?:,?\s+(\d{4}))?"
        if match := re.fullmatch(rf"([a-z]+)\.?\s*{ordinal}{with_year}", text, re.ASCII):
            word, day, typed_year = match.groups()
        elif match := re.fullmatch(rf"{ordinal}\s*(?:of\s+)?([a-z]+)\.?{with_year}", text, re.ASCII):
            day, word, typed_year = match.groups()
        else:
            raise problem
        month_number, day = month(word), int(day)
        if month_number is None:
            raise problem
        year = int(typed_year) if typed_year else None

    if year is not None and year > today.year + MAX_YEARS_AHEAD:
        raise BadInput(f"That's too far away. I can remember up to {MAX_YEARS_AHEAD} years ahead.")
    found = False
    for candidate in [year] if year is not None else range(today.year, today.year + MAX_YEARS_AHEAD):
        try:
            day_found = date(candidate, month_number, day)
        except ValueError:
            # february 29th, most years
            continue
        found = True
        if day_found >= today:
            yield day_found
    if not found:
        raise problem


def parse_repeat(typed: str, start: date) -> frozenset[int]:
    """The weekdays a reminder repeats on. "weekly" is the weekday it starts on."""
    words = [w for w in re.split(r"[\s,;/&+]+", typed.lower()) if w not in ("", "and", "every", "each", "on")]
    days: set[int] = set()
    for word in words:
        if word in ("day", "daily", "everyday"):
            days |= EVERY_DAY
        elif word in ("weekday", "weekdays"):
            days |= WEEKDAYS
        elif word in ("weekend", "weekends"):
            days |= WEEKENDS
        elif word in ("week", "weekly"):
            days.add(start.weekday())
        elif (number := weekday(word)) is not None:
            days.add(number)
        else:
            days.clear()
            break
    if not days:
        raise BadInput(
            f"I can't read “{typed[:50]}” as days to repeat on. Try `tue, thu`, `daily`, `weekdays` or `weekly`."
        )
    return frozenset(days)


def describe_repeat(days: Iterable[int]) -> str:
    days = frozenset(days)
    if days == EVERY_DAY:
        return "every day"
    if days == WEEKDAYS:
        return "every weekday"
    *rest, last = (DAYS[d][:3] for d in sorted(days))
    return f"every {', '.join(rest)} and {last}" if rest else f"every {last}"


# --- putting them together -------------------------------------------------------


def moment(local: datetime, zone: str) -> datetime:
    """When a clock in the zone shows a local time. One skipped when the clocks go forward
    counts from before the change (2:30 becomes 3:30)."""
    return local.replace(tzinfo=ZoneInfo(zone)).astimezone(UTC)


def local_date(now: datetime, zone: str) -> date:
    return now.astimezone(ZoneInfo(zone)).date()


def next_time(
    clock: time, days: frozenset[int], zone: str, now: datetime, start: date | None = None
) -> datetime:
    """The next local time a repeating reminder falls on, not before the start date."""
    day = max(start or date.min, local_date(now, zone))
    while day.weekday() not in days or moment(datetime.combine(day, clock), zone) <= now:
        day += timedelta(days=1)
    return datetime.combine(day, clock)


def plan(
    typed_time: str, typed_date: str | None, typed_repeat: str | None, zone: str, now: datetime
) -> tuple[datetime, frozenset[int]]:
    """The local time a new reminder is first due, and the weekdays it repeats on (none if once)."""
    clock = parse_time(typed_time)
    dates = list(possible_dates(typed_date, local_date(now, zone)))
    if typed_repeat and dates:
        days = parse_repeat(typed_repeat, dates[0])
        return next_time(clock, days, zone, now, start=dates[0]), days
    for day in dates:
        local = datetime.combine(day, clock)
        if moment(local, zone) > now:
            return local, frozenset()
    raise BadInput("That time has already passed.")
