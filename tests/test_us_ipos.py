from decimal import Decimal

from fastapi.testclient import TestClient
import requests

from api.routes import app
from models import MarketDataError
from providers.massive_ipos import IPO_PATH
from providers.massive_provider import MassiveProvider


def test_us_ipo_pending_results_use_published_exchange_and_native_currency(monkeypatch):
    monkeypatch.setattr("providers.massive_ipos.load_massive_api_key", lambda: "test-key")
    rows = [
        {"issuer_name": "NYSE Issuer", "ticker": "EXN", "ipo_status": "pending", "primary_exchange": "XNYS",
         "currency_code": "USD", "listing_date": "2027-03-09", "lowest_offer_price": Decimal("12"),
         "highest_offer_price": Decimal("15"), "total_offer_size": Decimal("15000000")},
        {"issuer_name": "Nasdaq Issuer", "ticker": "EXQ", "ipo_status": "pending", "primary_exchange": "XNAS"},
        {"issuer_name": "NYSE American Issuer", "ticker": "EXA", "ipo_status": "pending", "primary_exchange": "XASE"},
        {"issuer_name": "Unknown Exchange", "ticker": "ZZZ", "ipo_status": "pending"},
        {"issuer_name": "Completed", "ticker": "EXC", "ipo_status": "history", "primary_exchange": "XNYS"},
        {"issuer_name": "Postponed", "ticker": "EXP", "ipo_status": "postponed", "primary_exchange": "XNAS"},
    ]

    def get(_self, path, params):
        assert path == IPO_PATH
        if params == {"cursor": "page2"}:
            return {"results": rows[1:]}
        assert params == {"ipo_status": "pending", "limit": 1000}
        return {"results": rows[:1], "next_url": f"https://api.massive.com{IPO_PATH}?cursor=page2"}

    monkeypatch.setattr(MassiveProvider, "_get", get)
    html = """
    <section><h2>Expected IPOs</h2><table>
    <tr><th>Expected date</th><th>Company</th><th>Ticker</th><th>Exchange</th></tr>
    <tr><td>10 Mar 2099</td><td>NYSE Issuer</td><td>EXN</td><td>NYSE</td></tr>
    <tr><td>12 Mar 2099</td><td>Nasdaq Issuer, Inc.</td><td>EXQ</td><td>NASDAQ</td></tr>
    <tr><td>13 Mar 2099</td><td>Nasdaq Issuer</td><td>EXQ</td><td>NYSE American</td></tr>
    <tr><td>14 Mar 2099</td><td>Different Issuer</td><td>EXQ</td><td>NASDAQ</td></tr>
    <tr><td>15 Mar 2099</td><td>Unknown Exchange</td><td>ZZZ</td><td>NASDAQ</td></tr>
    <tr><td>1 Jan 2000</td><td>Nasdaq Issuer</td><td>EXQ</td><td>NASDAQ</td></tr>
    </table></section>
    """
    calendar = requests.Response()
    calendar.status_code = 200
    calendar.encoding = "utf-8"
    calendar._content = html.encode("utf-8")
    monkeypatch.setattr("providers.us_listing_calendar.requests.get", lambda *_a, **_kw: calendar)

    with TestClient(app) as client:
        response = client.get("/api/v1/ipos", params={"market": "nyse"})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        nyse = response.json()
        offer, = nyse["ipos"]["UPCOMING"]
        assert nyse["total_ipos"] == 1
        assert offer["symbol"] == "EXN"
        assert offer["exchanges"] == ["NYSE"]
        assert offer["listing_date"] == "2027-03-09"
        assert offer["listing_date_estimated"] is True
        assert offer["opening_date"] is None
        assert offer["price_band"] == {"min": 12, "max": 15}
        assert offer["currency"] == "USD"
        assert offer["issue_size"] == 15000000
        assert offer["issue_size_cr"] is None
        assert "without a published exchange" in nyse["warnings"][-1]

        nasdaq = client.get("/api/v1/ipos", params={"market": "NASDAQ"}).json()
        offer, = nasdaq["ipos"]["UPCOMING"]
        assert offer["symbol"] == "EXQ"
        assert offer["listing_date"] == "2099-03-12"
        assert offer["listing_date_estimated"] is True
        assert offer["listing_date_source"] == "Is It Public IPO calendar"
        assert nasdaq["sources"][1]["detail"] == "Filled 1 missing expected listing dates."
        assert nasdaq["coverage"] == "partial"

        calendar.status_code = 403
        response = client.get("/api/v1/ipos", params={"market": "NASDAQ"})
        assert response.status_code == 200
        assert response.json()["ipos"]["UPCOMING"][0]["listing_date"] is None
        assert response.json()["sources"][1]["detail"] == "HTTP 403"


def test_us_ipo_api_distinguishes_empty_and_unavailable(monkeypatch):
    with TestClient(app) as client:
        monkeypatch.setattr("providers.massive_ipos.load_massive_api_key", lambda: None)
        response = client.get("/api/v1/ipos?market=NYSE")
        assert response.status_code == 503
        assert ".env" in response.json()["warnings"][0]

        monkeypatch.setattr("providers.massive_ipos.load_massive_api_key", lambda: "test-key")
        monkeypatch.setattr(MassiveProvider, "_get", lambda *_: {})
        response = client.get("/api/v1/ipos?market=NYSE")
        assert response.status_code == 200
        assert response.json()["sources"][0]["status"] == "ok"
        assert response.json()["total_ipos"] == 0

        def fail(*_):
            raise MarketDataError("DATA_UNAVAILABLE", "Provider unavailable.")

        monkeypatch.setattr(MassiveProvider, "_get", fail)
        response = client.get("/api/v1/ipos?market=NYSE")
        assert response.status_code == 503
        assert response.json()["sources"][0]["detail"] == "Provider unavailable."
