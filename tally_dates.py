"""tally_dates.py - Educational TallyPrime: we only use voucher dates on the 1st or 2nd of a month.
(The documented "last day of the month" was rejected by the real Tally on 30-Nov-2026, so it is NOT treated as allowed.)"""
import calendar
from datetime import date, timedelta

import config


def is_edu_allowed(d: date) -> bool:
    return d.day in (1, 2)


def latest_allowed_on_or_before(d: date) -> date:
    while not is_edu_allowed(d):
        d -= timedelta(days=1)
    return d


def voucher_date(today: date | None = None) -> date:
    """Date to put on a voucher we create. 2026-12-12 -> 2026-12-02 in Educational mode."""
    today = today or config.demo_today()
    return latest_allowed_on_or_before(today) if config.TALLY_EDU_DATES else today
