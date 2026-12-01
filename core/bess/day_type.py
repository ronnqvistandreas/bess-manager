"""Day-type classification for consumption profiles."""

from datetime import date

import holidays

_SWEDISH_HOLIDAYS = holidays.Sweden()


def is_weekend_day(day: date) -> bool:
    """True for Saturdays, Sundays and Swedish public holidays."""
    return day.weekday() >= 5 or day in _SWEDISH_HOLIDAYS
