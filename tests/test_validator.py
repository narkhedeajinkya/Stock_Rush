from datetime import datetime

import pytest

from conftest import NOW
from helpers.trading_calendar import IST
from models import MarketDataError, MarketRequest
from modules.input_validator import validate


@pytest.mark.parametrize("market,day,status", [
    ("LSE", "2026-12-24", "INVALID_MARKET"),
    ("NSE", "2026-02-30", "INVALID_DATE"),
    ("NSE", "2026-2-1", "INVALID_DATE"),
    ("NSE", "28-DEC-2026", "FUTURE_DATE"),
    ("BSE", "2026-12-26", "MARKET_CLOSED"),
    ("NSE", "2026-12-25", "MARKET_CLOSED"),
    ("BSE", "2026-01-15", "MARKET_CLOSED"),
    ("NSE", "2024-01-05", "DATA_UNAVAILABLE"),
])
def test_status(market, day, status):
    with pytest.raises(MarketDataError) as error:
        validate(MarketRequest(market=market, date=day), now=NOW)
    assert error.value.status == status


@pytest.mark.parametrize("day,previous", [
    (" 09-nov-2026 ", "2026-11-08"),
    ("2026-02-01", "2026-01-30"),
    ("2025-02-01", "2025-01-31"),
    ("2025-10-23", "2025-10-21"),
    ("2025-01-01", "2024-12-31"),
])
def test_special_sessions_and_previous_day(day, previous):
    checked = validate(MarketRequest(market=" nse ", date=day), now=NOW)
    assert checked.market == "NSE"
    assert checked.previous_day.isoformat() == previous


def test_open_session_is_pending():
    with pytest.raises(MarketDataError) as error:
        validate(MarketRequest(market="BSE", date="2026-12-28"),
                 now=datetime(2026, 12, 28, 15, 35, tzinfo=IST))
    assert error.value.status == "EOD_DATA_PENDING"
