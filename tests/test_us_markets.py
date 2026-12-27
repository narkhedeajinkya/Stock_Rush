import json
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from api.routes import app
from config import Settings, US_MARKETS
from helpers.trading_calendar import ET
from main import market_movers
from models import MarketDataError, MarketRequest
from modules.input_validator import validate
from providers.massive_provider import API_URL, GROUPED_PATH, TICKERS_PATH, reference_cursor

DAY = date(2026, 12, 28)
PRIOR = date(2026, 12, 24)
NOW = datetime(2026, 12, 29, 12, tzinfo=ET)


class Reply:
    def __init__(self, payload, status=200, headers=None):
        self.text = json.dumps(payload)
        self.status_code = status
        self.headers = headers or {}

    def json(self, **kwargs):
        return json.loads(self.text, **kwargs)


def listing(ticker, mic, *, figi=None, **extra):
    return {
        "ticker": ticker, "name": f"{ticker} Company", "primary_exchange": mic, "type": "CS",
        "active": True, "currency_name": "usd", "share_class_figi": figi or f"FIGI-{ticker}",
    } | extra


def bars(day, **closes):
    stamp = int(datetime.combine(day, datetime.min.time(), ET).replace(hour=20).timestamp() * 1000)
    return Reply({"status": "OK", "adjusted": True, "results": [
        {"T": ticker, "c": close, "t": stamp} for ticker, close in closes.items()
    ]})


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
def test_market_wide_us_download_matches_listing_and_exact_brackets(market, monkeypatch):
    mic = US_MARKETS[market]
    other_mic = US_MARKETS["NASDAQ" if market == "NYSE" else "NYSE"]
    calls = []
    expected_day = [
        listing("UP", mic), listing("DOWN", mic), listing("EDGE", mic), listing("NEW", mic),
        listing("REUSED", mic, figi="NEW-ID"), listing("CASH", mic, type="ETF"),
        listing("OTHER", other_mic), listing("IDLE", mic), listing("YDAY", mic),
        listing("UNPAIRED", mic), listing("BADPRIOR", mic), listing("BADNOW", mic),
    ]
    expected_prior = [
        listing("UP", mic), listing("DOWN", mic), listing("EDGE", mic),
        listing("REUSED", mic, figi="OLD-ID"), listing("IDLE", mic), listing("YDAY", mic),
        listing("UNPAIRED", mic), listing("BADPRIOR", mic), listing("BADNOW", mic),
    ]

    def get(self, url, params, **kwargs):
        assert self.headers["Authorization"] == "Bearer fixture-key"
        assert not kwargs["allow_redirects"]
        calls.append((url, params))
        if url == f"{API_URL}{GROUPED_PATH}/{DAY}":
            assert params == {"adjusted": "true", "include_otc": "false"}
            return bars(DAY, UP=110, DOWN=85, EDGE=109.999, NEW=150, REUSED=150,
                        CASH=150, OTHER=150, UNPAIRED=120, BADPRIOR=120, BADNOW=0)
        if url == f"{API_URL}{GROUPED_PATH}/{PRIOR}":
            return bars(PRIOR, UP=100, DOWN=100, EDGE=100, REUSED=100, CASH=100,
                        OTHER=100, YDAY=90, BADPRIOR=0)
        assert url == API_URL + TICKERS_PATH
        if params == {"cursor": "page-2"}:
            return Reply({"status": "OK", "results": expected_day[2:]})
        assert params["exchange"] == mic and params["type"] == "CS"
        assert params["active"] == "true" and params["market"] == "stocks"
        if params["date"] == DAY.isoformat():
            return Reply({"status": "OK", "results": expected_day[:2],
                          "next_url": f"{API_URL}{TICKERS_PATH}?cursor=page-2"})
        assert params["date"] == PRIOR.isoformat()
        return Reply({"status": "OK", "results": expected_prior})

    monkeypatch.setattr("requests.Session.get", get)
    settings = Settings(massive_api_key="fixture-key")
    monkeypatch.setattr("api.routes.market_movers",
                        lambda market, date: market_movers(market, date, settings=settings, now=NOW))
    with TestClient(app) as client:
        response = client.get("/api/v1/market-movers", params={"market": market, "date": DAY.isoformat()})
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "PARTIAL_SUCCESS"
    assert result["previous_trading_date"] == "24-DEC-2026"
    assert result["Gainers"]["10%"] == [{"company": "UP Company", "symbol": "UP", "change": 10}]
    assert [row["symbol"] for row in result["Gainers"]["5%"]] == ["EDGE"]
    assert [row["symbol"] for row in result["Losers"]["15%"]] == ["DOWN"]
    assert result["summary"]["total_stocks_analyzed"] == 3
    assert result["summary"]["total_stocks_excluded"] == 5
    assert result["diagnostics"]["filtered_rows"] == 2
    assert result["diagnostics"]["daily_bar_coverage"] == {
        "active_listings": 10, "no_current_session_bar": 2, "no_previous_session_bar": 1,
    }
    assert set(result["Gainers"]) == {"5%", "10%", "15%", "20%", "25%+"}
    assert {issue["symbol"]: issue["reason"] for issue in result["diagnostics"]["exclusions"]} == {
        "NEW": "no_prior_session_listing_on_exchange",
        "REUSED": "listing_identity_unverified",
        "BADPRIOR": "missing_comparable_reference",
        "BADNOW": "missing_current_close",
    }
    assert "split-adjusted" in result["sources"]["daily_bars"]
    assert len(calls) == 5


@pytest.mark.parametrize("market,day,now,status", [
    ("NYSE", "2025-01-09", NOW, "MARKET_CLOSED"),
    ("NASDAQ", "2026-07-03", NOW, "MARKET_CLOSED"),
    ("NYSE", "2026-12-24", datetime(2026, 12, 24, 17, tzinfo=timezone.utc), "EOD_DATA_PENDING"),
    ("NASDAQ", "2026-07-01", datetime(2026, 7, 1, 19, tzinfo=timezone.utc), "EOD_DATA_PENDING"),
    ("NYSE", "2026-07-02", datetime(2026, 7, 2, 1, tzinfo=timezone.utc), "FUTURE_DATE"),
])
def test_exchange_calendar_and_its_local_time(market, day, now, status):
    with pytest.raises(MarketDataError) as error:
        validate(MarketRequest(market=market, date=day), now=now)
    assert error.value.status == status


def test_early_close_is_at_one_eastern():
    request = validate(MarketRequest(market="NYSE", date="2026-12-24"),
                       now=datetime(2026, 12, 24, 18, tzinfo=timezone.utc))
    assert request.previous_day == date(2026, 12, 23)


def test_missing_key_explains_setup():
    response = market_movers("NASDAQ", DAY.isoformat(), settings=Settings(massive_api_key=None), now=NOW)
    assert response.status == "DATA_UNAVAILABLE"
    assert "MASSIVE_API_KEY" in response.warnings[0]


def test_rejects_a_bar_from_another_date(monkeypatch):
    monkeypatch.setattr("requests.Session.get", lambda *args, **kwargs: bars(PRIOR, UP=100))
    response = market_movers("NYSE", DAY.isoformat(), settings=Settings(massive_api_key="fixture"), now=NOW)
    assert response.status == "DATA_UNAVAILABLE"
    assert "invalid ticker or date" in response.warnings[0]


def test_same_day_basic_feed_delay(monkeypatch):
    def get(*args, **kwargs):
        return Reply({"status": "NOT_AUTHORIZED", "message": "Your plan doesn't include this data timeframe."}, 403)

    monkeypatch.setattr("requests.Session.get", get)
    response = market_movers("NASDAQ", DAY.isoformat(), settings=Settings(massive_api_key="fixture"),
                             now=datetime(2026, 12, 28, 19, tzinfo=ET))
    assert response.status == "EOD_DATA_PENDING"


def test_retries_basic_rate_limit(monkeypatch):
    waits = []
    responses = iter([Reply({}, 429, {"Retry-After": "4"}), Reply({"status": "OK", "resultsCount": 0})])
    monkeypatch.setattr("providers.massive_provider.sleep", waits.append)
    monkeypatch.setattr("requests.Session.get", lambda *args, **kwargs: next(responses))
    response = market_movers("NYSE", DAY.isoformat(), settings=Settings(massive_api_key="fixture"), now=NOW)
    assert response.status == "DATA_UNAVAILABLE"
    assert "no US daily bars" in response.warnings[0]
    assert waits == [4]


def test_listing_cursor_cannot_redirect_credentials():
    with pytest.raises(MarketDataError):
        reference_cursor("https://different.example/v3/reference/tickers?cursor=next", TICKERS_PATH)
