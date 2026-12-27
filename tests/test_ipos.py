from datetime import date, datetime

from fastapi.testclient import TestClient
import httpx

from api.routes import app
from modules.ipos import IST, IPO, IPO_STAGES, Observation, group_issues
from providers.ipos import upcoming_ipos

TODAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 28, 12, tzinfo=IST)
SCHEDULE = """
<table><tr><th>IPO</th><th>Dates</th><th>Price band</th><th>Lot size</th>
<th>Issue size</th><th>Subscribed</th></tr>
<tr><td><a href="https://www.ipoguru.in/ipo/example-ipo">Example IPO</a>
<span>BSE SME · Services</span></td><td>28 Dec – 30 Dec 2026</td><td>₹71 – 75</td>
<td>1,600 shares ₹120,000</td><td>₹18.8 Cr</td><td>-</td></tr>
<tr><td><a href="https://www.ipoguru.in/ipo/unverified-ipo">BSE Name IPO</a>
<span>Manufacturing</span></td><td>28 Dec – 30 Dec 2026</td><td>₹71 – 75</td>
<td>1,600 shares ₹120,000</td><td>₹18.8 Cr</td><td>-</td></tr></table>
"""
DETAIL = """
<table><tr><td>IPO Dates</td><td>28 to 30 Dec, 2026</td></tr>
<tr><td>Listing On</td><td>BSE SME</td></tr>
<tr><td>Fresh Issue</td><td>2,000 shares</td></tr></table>
<table><tr><th>Application</th><th>Lots</th><th>Shares</th><th>Amount</th></tr>
<tr><td>Retail (min)</td><td>2</td><td>3,200</td><td>₹2,40,000</td></tr></table>
"""


def test_bse_fallback_requires_exchange_label_and_reads_minimum_application():
    def handler(request):
        if request.url.path == "/sme-ipos":
            return httpx.Response(200, text=SCHEDULE)
        if request.url.path == "/ipo/example-ipo":
            return httpx.Response(200, text=DETAIL)
        return httpx.Response(403)

    result = upcoming_ipos(" bse ", now=NOW, transport=httpx.MockTransport(handler))

    assert result.coverage == "partial"
    assert result.total_ipos == 1
    assert tuple(result.ipos) == IPO_STAGES
    ipo, = result.ipos["OPEN"]
    assert ipo.exchanges == ["BSE"]
    assert ipo.issue_size_cr == 18.8
    assert ipo.lot_size == 1600
    assert ipo.minimum_quantity == 3200
    assert ipo.minimum_investment == 240000
    assert ipo.fresh_issue_cr is None
    assert any("BSE official IPO calendar unavailable (HTTP 403)" in warning for warning in result.warnings)


def test_bse_allotment_requires_announcement_in_addition_to_date():
    closed_schedule = SCHEDULE.replace("28 Dec – 30 Dec 2026", "21 Dec – 23 Dec 2026")
    detail = DETAIL + '<a href="https://www.ipoguru.in/ipo-allotment/example-ipo">Allotment</a>'
    announcement = "<main><span>Allotment announced</span><p>Example IPO allotment was finalised on 24 Dec 2026.</p></main>"

    for status_page, expected in (
        ("<main><span>Allotment pending</span><p>Expected on 24 Dec 2026.</p></main>", "CLOSED"),
        (announcement, "ALLOTTED"),
    ):
        def handler(request):
            pages = {
                "/sme-ipos": closed_schedule,
                "/ipo/example-ipo": detail,
                "/ipo-allotment/example-ipo": status_page,
            }
            if page := pages.get(request.url.path):
                return httpx.Response(200, text=page)
            return httpx.Response(403)

        result = upcoming_ipos("BSE", now=NOW, transport=httpx.MockTransport(handler))
        ipo, = result.ipos[expected]
        if expected == "ALLOTTED":
            assert ipo.allotment_date == date(2026, 12, 24)
        else:
            assert not result.ipos["ALLOTTED"]


def test_classification_uses_evidence_and_preserves_price_precedence():
    official = Observation(
        IPO(
            company="Example Limited", type="MAINBOARD", exchanges=["NSE"],
            opening_date=date(2026, 12, 21), closing_date=date(2026, 12, 24),
            allotment_date=date(2026, 12, 26), listing_date=date(2026, 12, 28),
            price_band={"min": 75, "max": 80},
        ),
        "Exchange", 50, evidence_date=date(2026, 12, 21),
    )
    secondary = Observation(
        IPO(company="Example", type="MAINBOARD", exchanges=["NSE", "BSE"],
            price_band={"min": 75, "max": 81}),
        "Supplement", 20,
    )

    groups, conflicts = group_issues([official, secondary], "NSE", TODAY)
    ipo, = groups["CLOSED"]
    assert ipo.exchanges == ["BSE", "NSE"]
    assert ipo.price_band.max == 80
    assert conflicts == 1
    assert not groups["ALLOTTED"]

    listed = Observation(secondary.ipo, "Supplement", 20, "LISTED", TODAY)
    groups, _ = group_issues([official, secondary, listed], "NSE", TODAY)
    assert not any(groups.values())


def test_api_distinguishes_empty_sources_from_failure_and_validates_market(monkeypatch):
    def invoke(market):
        return upcoming_ipos(market, now=NOW, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=[])
            if request.url.host == "www.nseindia.in" else httpx.Response(403)
        ))

    monkeypatch.setattr("api.routes.upcoming_ipos", invoke)
    client = TestClient(app)
    assert client.get("/api/v1/ipos", params={"market": "NYSE"}).status_code == 400
    assert client.get("/api/v1/ipos").status_code == 400

    no_results = client.get("/api/v1/ipos", params={"market": "NSE"})
    assert no_results.status_code == 200
    assert no_results.json()["total_ipos"] == 0
    assert no_results.json()["coverage"] == "partial"
    assert no_results.json()["sources"][0]["status"] == "ok"

    unavailable = client.get("/api/v1/ipos", params={"market": "BSE"})
    assert unavailable.status_code == 503
    assert unavailable.json()["coverage"] == "unavailable"
