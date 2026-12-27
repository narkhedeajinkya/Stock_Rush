import re
from datetime import date, datetime

from config import MARKETS
from helpers.trading_calendar import TradingCalendar
from models import MarketDataError, MarketRequest, SessionRequest

MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def parse_date(value: str) -> date:
    normalized = value.strip().upper()
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", normalized):
        return date.fromisoformat(normalized)
    match = re.fullmatch(r"([0-9]{2})-([A-Z]{3})-([0-9]{4})", normalized)
    if not match:
        raise ValueError("Use YYYY-MM-DD or DD-MMM-YYYY.")
    day, month, year = match.groups()
    return date(int(year), MONTHS.index(month) + 1, int(day))


def display_date(day: date) -> str:
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year:04d}"


def validate(request: MarketRequest, *, now: datetime | None = None) -> SessionRequest:
    market = request.market.strip().upper()
    if market not in MARKETS:
        raise MarketDataError("INVALID_MARKET", f"Choose from {', '.join(MARKETS)}.")
    try:
        day = parse_date(request.date)
    except ValueError as exc:
        raise MarketDataError("INVALID_DATE", "Enter a valid YYYY-MM-DD or DD-MMM-YYYY date.") from exc

    calendar = TradingCalendar(market)
    local_now = now.astimezone(calendar.timezone) if now is not None else datetime.now(calendar.timezone)
    if day > local_now.date():
        raise MarketDataError("FUTURE_DATE", f"The requested date is in the future for {market}.")
    if not calendar.supports(day):
        raise MarketDataError("DATA_UNAVAILABLE", f"No verified {market} calendar for {day.year}.")
    if not calendar.is_session(day):
        raise MarketDataError("MARKET_CLOSED", f"{market} had no cash-market session on {display_date(day)}.")
    if day == local_now.date() and local_now.time() < calendar.close(day):
        raise MarketDataError("EOD_DATA_PENDING", f"The {market} session has yet to close.")
    return SessionRequest(market, day, calendar.previous_session(day))
