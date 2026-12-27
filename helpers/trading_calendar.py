from datetime import date, time, timedelta, timezone
from zoneinfo import ZoneInfo

from config import US_MARKETS

# Indian cash-market sessions in the supported period use UTC+05:30 year round.
IST = timezone(timedelta(hours=5, minutes=30), "IST")
ET = ZoneInfo("America/New_York")

# Both exchanges published the same cash-market closure dates for these years.
# See Readme.md for circulars and amendments.
HOLIDAYS = {
    2025: frozenset("02-26 03-14 03-31 04-10 04-14 04-18 05-01 08-15 "
                    "08-27 10-02 10-22 11-05 12-25".split()),
    2026: frozenset("01-15 01-26 03-03 03-26 03-31 04-03 04-14 05-01 05-28 "
                    "06-26 09-14 10-02 10-20 11-10 11-24 12-25".split()),
    2027: frozenset("01-26 03-10 03-22 03-26 04-14 04-15 04-19 05-17 "
                    "06-16".split()),
}
SPECIAL_CLOSES = {
    date(2025, 2, 1): time(15, 30),
    date(2025, 10, 21): time(14, 45),
    date(2026, 2, 1): time(15, 30),
    date(2026, 11, 8): time(15, 30),
}
US_HOLIDAYS = {
    2025: frozenset("01-01 01-09 01-20 02-17 04-18 05-26 06-19 07-04 "
                    "09-01 11-27 12-25".split()),
    2026: frozenset("01-01 01-19 02-16 04-03 05-25 06-19 07-03 "
                    "09-07 11-26 12-25".split()),
    2027: frozenset("01-01 01-18 02-15 03-26 05-31 06-18 07-05 "
                    "09-06 11-25 12-24".split()),
}
US_EARLY_CLOSES = {
    date(2025, 7, 3), date(2025, 11, 28), date(2025, 12, 24),
    date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26),
}
FIRST_SESSION = date(2025, 1, 1)


class TradingCalendar:
    def __init__(self, market: str):
        self.market = market
        self.is_us = market in US_MARKETS
        self.timezone = ET if self.is_us else IST
        self.holidays = US_HOLIDAYS if self.is_us else HOLIDAYS
        self.timezone_label = "ET" if self.is_us else "IST"

    def supports(self, day: date) -> bool:
        return day.year in self.holidays

    def is_session(self, day: date) -> bool:
        if not self.supports(day):
            raise ValueError(f"No {self.market} calendar for {day.year}.")
        if not self.is_us and day in SPECIAL_CLOSES:
            return True
        return day.weekday() < 5 and day.strftime("%m-%d") not in self.holidays[day.year]

    def previous_session(self, day: date) -> date:
        # 31 December 2024 is included as the recovery session for 1 January 2025.
        previous = day - timedelta(days=1)
        while previous >= FIRST_SESSION and not self.is_session(previous):
            previous -= timedelta(days=1)
        return previous

    def close(self, day: date) -> time:
        if self.is_us:
            return time(13) if day in US_EARLY_CLOSES else time(16)
        if day in SPECIAL_CLOSES:
            return SPECIAL_CLOSES[day]
        if day >= date(2026, 12, 7):
            return time(15, 40)
        if day >= date(2026, 8, 3):
            return time(15, 35)
        return time(15, 30)
