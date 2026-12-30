from datetime import datetime

import httpx
import requests

from helpers.trading_calendar import IST
from providers import corporate_actions, finnews
from providers.ipos import NSE_SOURCES, fetch_source

NOW = datetime(2026, 12, 30, 18, tzinfo=IST)


def test_nse_ipo_uses_alternate_official_site_after_primary_denial():
    calls = []

    def handle(request):
        calls.append((request.url.host, request.headers["Referer"]))
        if request.url.host == "www.nseindia.in":
            return httpx.Response(403)
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        rows, source = fetch_source(client, NSE_SOURCES[0], "NSE", NOW.date())

    assert rows == []
    assert source.status == "ok"
    assert source.url.startswith("https://www.nse.in/")
    assert [host for host, _ in calls] == ["www.nseindia.in", "www.nse.in"]
    assert calls[1][1].startswith("https://www.nse.in/")


def test_nse_corporate_actions_preserve_parameters_using_alternate_site(monkeypatch):
    calls = []

    def collect(session, url, params, referer):
        calls.append((url, params, referer))
        if url.startswith(corporate_actions.NSE):
            raise corporate_actions.CorporateActionsError(502, "Corporate-actions source returned HTTP 403.")
        return [{"symbol": "TEST"}]

    monkeypatch.setattr(corporate_actions, "json_rows", collect)
    params = {"index": "sme"}
    result = corporate_actions.nse_rows(None, corporate_actions.NSE_CALENDAR, params, corporate_actions.NSE_PAGE)
    assert result == [{"symbol": "TEST"}]
    assert calls[1] == (
        "https://www.nse.in/api/corporates-corporateActions",
        params, "https://www.nse.in/companies-listing/corporate-filings-actions",
    )


def test_nse_finnews_listing_falls_back_to_official_archive(monkeypatch):
    calls = []

    def download(url):
        calls.append(url)
        if "nsearchives.nseindia.com" in url:
            response = requests.Response()
            response.status_code = 403
            raise requests.HTTPError(response=response)
        return b"SYMBOL,NAME OF COMPANY\nTEST,Example Limited\n"

    monkeypatch.setattr(finnews, "fetch_bytes", download)
    listing, = finnews.nse_document(finnews.NSE_REGISTRY[0], finnews.nse_listing_csv)
    assert listing.symbol == "TEST"
    assert "nsearchives.nseindia.in" in calls[1]
