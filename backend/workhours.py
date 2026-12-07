"""When people are expected to look: the fleet's working hours.

Agents run around the clock; the people who answer them do not. A wait that is
measured on the clock expires a request made on Friday afternoon before anyone
could see it, so waits for a person count working hours only.

One window for the whole fleet, from BEACON_WORK_HOURS:
"Mon-Fri 08:00-17:00 Europe/Berlin" (days, hours, IANA time zone), or "always"
for clock time. Holidays and per-person hours are not known.
"""

import datetime
import os
import zoneinfo

ENV = "BEACON_WORK_HOURS"
DEFAULT = "Mon-Fri 08:00-17:00 UTC"
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def window() -> tuple[set[int], datetime.time, datetime.time, zoneinfo.ZoneInfo] | None:
    """(weekdays, start, end, zone), or None for "always". A bad value raises."""
    spec = (os.environ.get(ENV) or "").strip() or DEFAULT
    if spec.casefold() == "always":
        return None
    try:
        days, hours, zone = spec.split()
        first, _, last = days.casefold().partition("-")
        first, last = _DAYS.index(first), _DAYS.index(last or first)
        start, end = (datetime.time.fromisoformat(part) for part in hours.split("-"))
        if start >= end:
            raise ValueError("the window must start before it ends, on the same day")
        return ({(first + i) % 7 for i in range((last - first) % 7 + 1)}, start, end, zoneinfo.ZoneInfo(zone))
    except (ValueError, zoneinfo.ZoneInfoNotFoundError) as exc:
        raise ValueError(f'{ENV}={spec!r} is not "Mon-Fri 08:00-17:00 Europe/Berlin" or "always": {exc}') from exc


def day_seconds() -> int:
    """The length of one working day; 24 hours when the clock counts."""
    hours = window()
    if hours is None:
        return 24 * 3600
    _, start, end, _ = hours
    return (end.hour - start.hour) * 3600 + (end.minute - start.minute) * 60


def after(start: float, seconds: float) -> float:
    """The time at which `seconds` of working time have passed since `start`."""
    hours = window()
    if hours is None:
        return start + seconds
    days, opens, closes, zone = hours
    day = datetime.datetime.fromtimestamp(start, zone).date()
    while True:
        if day.weekday() in days:
            begin = max(start, datetime.datetime.combine(day, opens, zone).timestamp())
            left = datetime.datetime.combine(day, closes, zone).timestamp() - begin
            if left >= seconds:
                return begin + seconds
            seconds -= max(left, 0)
        day += datetime.timedelta(days=1)


CHECK_IN_ENV = "BEACON_STATUS_TIMES"
CHECK_IN_DEFAULT = "08:00,16:00"


def check_in_times() -> list[datetime.time]:
    """When project owners are asked for a status, from BEACON_STATUS_TIMES ("08:00,16:00"), in the
    working hours' time zone. A bad value raises."""
    spec = (os.environ.get(CHECK_IN_ENV) or "").strip() or CHECK_IN_DEFAULT
    try:
        times = sorted({datetime.time.fromisoformat(part.strip()) for part in spec.split(",")})
    except ValueError as exc:
        raise ValueError(f'{CHECK_IN_ENV}={spec!r} is not a list of times such as "08:00,16:00": {exc}') from exc
    return times


def last_review(now: float) -> float:
    """The latest weekly review time at or before `now`: the first check-in time on the first working day of
    the week (Monday, with the default hours; Monday UTC when the clock counts). Ongoing work is reviewed once
    a week, not asked for twice a day."""
    hours = window()
    days, zone = (hours[0], hours[3]) if hours else (set(range(7)), datetime.timezone.utc)
    local = datetime.datetime.fromtimestamp(now, zone)
    monday = local.date() - datetime.timedelta(days=local.weekday())
    for back in (0, 7):
        moment = datetime.datetime.combine(monday - datetime.timedelta(days=back) + datetime.timedelta(days=min(days)),
                                           check_in_times()[0], zone).timestamp()
        if moment <= now:
            return moment
    raise AssertionError("a week has a first working day")


def last_check_in(now: float) -> float | None:
    """The latest check-in time at or before `now`, on a working day (any day, in UTC, when the clock
    counts): the moment owners were last due to say where their project stands."""
    hours = window()
    days, zone = (hours[0], hours[3]) if hours else (set(range(7)), datetime.timezone.utc)
    local = datetime.datetime.fromtimestamp(now, zone)
    times = check_in_times()
    for back in range(8):
        day = local.date() - datetime.timedelta(days=back)
        if day.weekday() not in days:
            continue
        for at in reversed(times):
            moment = datetime.datetime.combine(day, at, zone).timestamp()
            if moment <= now:
                return moment
    return None
