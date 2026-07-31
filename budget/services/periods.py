"""Calendar months, in the user's local time zone.

Timestamps are stored UTC, but a month must be bounded in local time: a
purchase at 02:00 on 1 August in Karachi is 21:00 on 31 July in UTC, and
grouping by the UTC month would file it under the wrong month.

Bounds are resolved here and passed to the repository as plain UTC ranges, so
no SQL ever has to know about time zones.
"""

from __future__ import annotations

from datetime import datetime, timezone

from ..timeutil import zone

MONTH_FORMAT = "%Y-%m"


def current_month(tz_name: str) -> str:
    """The month we are in right now, e.g. '2026-07'."""
    return datetime.now(zone(tz_name)).strftime(MONTH_FORMAT)


def month_of(moment: datetime, tz_name: str) -> str:
    return moment.astimezone(zone(tz_name)).strftime(MONTH_FORMAT)


def month_bounds(month: str, tz_name: str) -> tuple[str, str]:
    """Half-open [start, end) UTC ISO bounds for a local calendar month."""
    year, number = (int(part) for part in month.split("-"))
    tz = zone(tz_name)
    start = datetime(year, number, 1, tzinfo=tz)
    end = (datetime(year + 1, 1, 1, tzinfo=tz) if number == 12
           else datetime(year, number + 1, 1, tzinfo=tz))
    return (start.astimezone(timezone.utc).isoformat(),
            end.astimezone(timezone.utc).isoformat())


def shift_month(month: str, delta: int) -> str:
    year, number = (int(part) for part in month.split("-"))
    index = year * 12 + (number - 1) + delta
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def month_label(month: str) -> str:
    """'2026-07' -> 'July 2026'."""
    year, number = (int(part) for part in month.split("-"))
    return datetime(year, number, 1).strftime("%B %Y")


def short_label(month: str) -> str:
    """'2026-07' -> 'Jul'. Used where space is tight, e.g. month chips."""
    year, number = (int(part) for part in month.split("-"))
    return datetime(year, number, 1).strftime("%b")


def is_valid(month: str | None) -> bool:
    if not month:
        return False
    try:
        datetime.strptime(month, MONTH_FORMAT)
    except ValueError:
        return False
    return True
