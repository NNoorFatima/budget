"""Time zone lookup with a diagnosable failure.

Everything in the app stores UTC and displays Asia/Karachi, so a missing time
zone database breaks every command at once. Windows has no system tz database,
which makes `ZoneInfoNotFoundError` a first-run certainty rather than an edge
case - worth catching and explaining instead of surfacing a bare traceback.
"""

from __future__ import annotations

from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class TimezoneUnavailable(RuntimeError):
    """The configured time zone could not be loaded."""


@lru_cache(maxsize=8)
def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise TimezoneUnavailable(
            f"Time zone {name!r} is not available.\n"
            "Your Python has no time zone database - usual on Windows, and in "
            "a fresh virtual environment. Install it with:\n"
            "  python -m pip install -r requirements.txt\n"
            "(or just: python -m pip install tzdata)"
        ) from exc
