import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.routes import app
from config import US_MARKETS
from helpers.trading_calendar import ET
from providers.massive_corporate_actions import DIVIDENDS_PATH, SPLITS_PATH
from providers.massive_provider import API_URL, TICKERS_PATH


def reply(payload):
    response = requests.Response()
    response.status_code = 200
    response.encoding = "utf-8"
    response._content = json.dumps(payload).encode()
    return response


@pytest.mark.parametrize("market", ["NYSE", "NASDAQ"])
def test_us_corporate_actions_use_exchange_listings_and_dated_bulk_feeds(monkeypatch, market):
    monkeypatch.setattr("api.routes.load_massive_api_key", lambda: "fixture-key")
    mic = US_MARKETS[market]
    other_mic = next(value for value in US_MARKETS.values() if value != mic)
    today = datetime.now(ET).date()
    future = (today + timedelta(days=3)).isoformat()
    calls = []

    def listing(symbol, exchange, kind="CS"):
        return {"ticker": symbol, "name": f"{symbol} Company", "primary_exchange": exchange,
                "type": kind, "currency_name": "usd", "active": True}

    def get(self, url, params, **kwargs):
        assert self.headers["Authorization"] == "Bearer fixture-key"
        assert not kwargs["allow_redirects"]
        path = urlsplit(url).path
        assert url.startswith(API_URL + "/")
        calls.append(path)
        if path == TICKERS_PATH:
            assert params["exchange"] == mic
            assert params["date"] == today.isoformat()
            return reply({"status": "OK", "results": [
                listing("ALPHA", mic), listing("REVERSE", mic), listing("FOREIGN", mic),
                listing("OTHER", other_mic), listing("FUND", mic, "ETF"),
            ]})
        if path == DIVIDENDS_PATH and params == {"cursor": "page-2"}:
            return reply({"status": "OK", "results": [
                {"ticker": "FOREIGN", "ex_dividend_date": future, "cash_amount": 0.5, "currency": "CAD"},
            ]})
        if path == DIVIDENDS_PATH:
            assert params["ex_dividend_date.gte"] == today.isoformat()
            return reply({"status": "OK", "next_url": f"{API_URL}{DIVIDENDS_PATH}?cursor=page-2",
                          "results": [
                              {"ticker": "ALPHA", "ex_dividend_date": future, "currency": "USD",
                               "cash_amount": 0.26, "id": "div-1"},
                              {"ticker": "ALPHA", "ex_dividend_date": future, "currency": "USD",
                               "cash_amount": 0.26, "id": "div-1"},
                              {"ticker": "ALPHA", "cash_amount": 5, "currency": "USD"},
                              {"ticker": "ALPHA", "ex_dividend_date": future, "cash_amount": 10,
                               "currency": "USD", "declaration_date": future},
                              {"ticker": "OTHER", "ex_dividend_date": future, "cash_amount": 7, "currency": "USD"},
                              {"ticker": "FUND", "ex_dividend_date": future, "cash_amount": 8, "currency": "USD"},
                          ]})
        assert path == SPLITS_PATH
        assert params["execution_date.gte"] == today.isoformat()
        return reply({"status": "OK", "results": [
            {"ticker": "ALPHA", "execution_date": future, "adjustment_type": "stock_dividend",
             "split_from": 1, "split_to": 4, "id": "bonus-1"},
            {"ticker": "ALPHA", "execution_date": future, "adjustment_type": "forward_split",
             "split_from": 2, "split_to": 3, "id": "split-1"},
            {"ticker": "REVERSE", "execution_date": future, "adjustment_type": "reverse_split",
             "split_from": 20, "split_to": 1, "id": "split-2"},
        ]})

    monkeypatch.setattr("requests.Session.get", get)
    with TestClient(app) as client:
        response = client.get("/api/v1/corporate-actions", params={"market": market})
        assert response.status_code == 200
        assert response.headers["X-CA-Source"] == f"Massive US corporate actions ({market})"
        assert "published" in response.headers["X-CA-Scope"]
        assert response.headers["X-CA-Coverage"] == "complete"
        rows = response.json()
        assert [(row["stock"], row["CA"], row["date"]) for row in rows] == [
            ("ALPHA", "Bonus - 3:1", future),
            ("ALPHA", "Dividend - $0.26 per share", future),
            ("ALPHA", "Stock Split - 2:3", future),
            ("FOREIGN", "Dividend - CAD 0.5 per share", future),
            ("REVERSE", "Stock Split - 20:1", future),
        ]
        assert all(row["company_name"] == f'{row["stock"]} Company' for row in rows)

        if market == "NASDAQ":
            def dashboard_request(url, params, timeout):
                assert urlsplit(url).path == "/api/v1/corporate-actions"
                api_response = client.get(urlsplit(url).path, params=params)
                result = reply(api_response.json())
                result.headers.update(api_response.headers)
                return result

            monkeypatch.setattr("requests.get", dashboard_request)
            file = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
            dashboard = AppTest.from_file(str(file)).run()
            dashboard.selectbox(key="ca_market").select(market).run()
            next(button for button in dashboard.button if button.label == "Refresh actions").click().run()
            assert not dashboard.exception
            assert [metric.value for metric in dashboard.metric] == ["2", "1", "2"]
            assert dashboard.metric[1].label == "Stock dividends"
    expected_calls = [TICKERS_PATH, DIVIDENDS_PATH, DIVIDENDS_PATH, SPLITS_PATH]
    assert calls == expected_calls * (2 if market == "NASDAQ" else 1)


def test_us_corporate_actions_require_a_configured_key(monkeypatch):
    monkeypatch.setattr("api.routes.load_massive_api_key", lambda: None)
    with TestClient(app) as client:
        response = client.get("/api/v1/corporate-actions?market=NYSE")
    assert response.status_code == 503
    assert ".env" in response.json()["detail"]
