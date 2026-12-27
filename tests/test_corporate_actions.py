import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.routes import app
from modules.corporate_actions import (
    CorporateActionsError, PublishedAction, action_parts, upcoming_actions,
)
from providers.corporate_actions import (
    BSE_CALENDAR, BSE_RSS, STOCK_EVENTS_ISSUERS, STOCK_EVENTS_UPCOMING,
    ProviderReport, bse_report, calendar_row, json_rows, nse_disclosure,
)

TODAY = date(2026, 12, 27)
FUTURE = date(2027, 1, 8)


def published(description, ex_date=FUTURE, **metadata):
    return PublishedAction("ACME", "ACME", "Acme Limited", description, ex_date, **metadata)


def test_normalizes_combined_amounts_and_ratios():
    parts = action_parts("Special Dividend - Rs. - 20.0000 per share / Bonus Issue 1:2 & "
                         "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")
    assert [(part.name, part.terms) for part in parts] == [
        ("Dividend", "Rs. 20 per share"), ("Bonus", "1:2"), ("Stock Split", "1:10"),
    ]
    assert action_parts("Final Dividend 50%")[0].terms is None
    assert action_parts("Final Dividend 50%", Decimal("10"))[0].terms == "Rs. 5 per share"
    assert action_parts("Dividend 32.5% on face value of Rs 2")[0].terms == "Rs. 0.65 per share"
    assert action_parts("Bonus details to follow 10/01/2027")[0].terms is None


def test_reconciles_ids_and_keeps_distinct_dividends():
    rows = [
        published("Interim Dividend - Rs 5", action_id="1"),
        published("Interim Dividend - Rs 6", action_id="1",
                  updated_at=datetime(2026, 12, 23)),
        published("Special Dividend - Rs 6", action_id="2"),
        published("Special Dividend - Rs 6", action_id="6"),
        published("Final Dividend - Rs 2", action_id="3"),
        published("Final Dividend - Rs 3", action_id="4", supersedes_id="3"),
        published("Bonus 1:2", action_id="5"),
        published("Bonus 1:2", action_id="5", status="cancelled"),
        published("Stock split 1:10", None),
        published("Final Dividend - Rs 7", date(2026, 12, 26)),
        published("Bonus 1:3", date(2029, 1, 1)),
    ]
    rows.append(rows[1])
    actions, ambiguous = upcoming_actions(rows, today=TODAY)
    assert not ambiguous
    assert [(action.date, action.CA) for action in actions] == [
        (FUTURE, "Dividend - Rs. 3 per share"),
        (FUTURE, "Dividend - Rs. 6 per share"),
        (FUTURE, "Dividend - Rs. 6 per share"),
        (FUTURE, "Dividend - Rs. 6 per share"),
        (date(2029, 1, 1), "Bonus - 1:3"),
        (None, "Stock Split - 1:10"),
    ]


def test_pending_disclosures_require_an_announced_action_and_match_calendar():
    row = {"symbol": "ACME", "sm_name": "Acme Limited", "desc": "Dividend",
           "an_dt": "23-Dec-2026 18:21:00", "seq_id": "notice-1", "recDate": "08-Jan-2027",
           "attchmntText": "Its Board of Directors declared Interim Dividend of Rs. 5 per equity share."}
    disclosure = nse_disclosure(row)
    assert disclosure.ex_date is None
    assert nse_disclosure(row | {"attchmntText": "Board to consider a dividend if declared."}) is None
    matching = published("Interim Dividend - Rs. 5", FUTURE)
    distinct = published("Special Dividend - Rs. 5", FUTURE)
    actions, ambiguous = upcoming_actions([disclosure, matching, distinct], TODAY)
    assert not ambiguous
    assert [action.date for action in actions] == [FUTURE, FUTURE]
    pending, _ = upcoming_actions([disclosure], TODAY)
    assert pending[0].date is None


def test_rejects_bad_dates_and_accepts_bse_security_code():
    raw = {"scrip_code": 500001, "long_name": "Acme Limited", "Purpose": "Bonus - 1:2"}
    assert calendar_row("BSE", raw | {"Ex_date": "08 Jan 2027"}).stock == "500001"
    with pytest.raises(CorporateActionsError, match="unreadable ex-date"):
        calendar_row("BSE", raw | {"Ex_date": "invalid"})
    assert calendar_row("BSE", raw | {"RD_Date": "08 Jan 2027"}).ex_date is None


def test_pagination_follows_cursor_and_fails_on_incomplete_result(monkeypatch):
    payloads = iter([
        {"items": [{"id": 1}], "next_url": "?cursor=2"},
        {"items": [{"id": 2}]},
    ])
    visited = []

    def download(session, url, params, referer):
        visited.append((url, params.copy()))
        return json.dumps(next(payloads)).encode()

    monkeypatch.setattr("providers.corporate_actions.download", download)
    result = json_rows(None, "https://feed.example/actions", {"market": "NSE"}, "https://feed.example")
    assert result == [{"id": 1}, {"id": 2}]
    assert visited[1] == ("https://feed.example/actions?cursor=2", {})

    monkeypatch.setattr("providers.corporate_actions.download",
                        lambda *args: b'{"items":[{}],"next_url":"https://different.example/actions"}')
    with pytest.raises(CorporateActionsError, match="invalid continuation"):
        json_rows(None, "https://feed.example/actions", {}, "https://feed.example")

    monkeypatch.setattr("providers.corporate_actions.download",
                        lambda *args: b'{"Table":[],"Table1":[{"ROWCNT":7}]}')
    with pytest.raises(CorporateActionsError, match="pagination"):
        json_rows(None, "https://feed.example/actions", {}, "https://feed.example")


def test_bse_403_uses_online_calendar_with_verified_scrip_codes(monkeypatch):
    base = {
        "iss": "INE123A", "inst": "INE123A01012", "sym": "NSE-TICKER", "nm": "Acme Limited",
        "cl": "equity", "ex_": ["BSE", "NSE"], "ex": FUTURE.isoformat(),
    }
    events = [
        base | {"id": "1", "t": "split", "d": "FV 10 to 1"},
        base | {"id": "2", "t": "dividend", "st": "interim", "d": "Rs 2 per share"},
        base | {"id": "3", "t": "bonus", "d": "Bonus 3:2", "fl": ["ex_from_record"]},
        base | {"id": "4", "t": "dividend", "st": "unspecified", "d": ""},
        base | {"id": "5", "t": "bonus", "d": "1:1", "ex_": ["NSE"]},
        base | {"id": "6", "t": "bonus", "d": "1:1", "cl": "debt"},
        base | {"id": "7", "t": "split", "d": "FV 5 to 1", "ex": "2026-12-26"},
        base | {"id": "8", "t": "split", "d": "FV 10 to 2", "inst": "INE123A01099"},
    ]
    calls = []

    def download(session, url, params, referer):
        calls.append(url)
        if url == BSE_CALENDAR:
            raise CorporateActionsError(502, "Corporate-actions source returned HTTP 403.")
        if url == STOCK_EVENTS_UPCOMING:
            return json.dumps({
                "asOf": TODAY.isoformat(), "to": "2027-04-26", "count": len(events), "events": events,
            }).encode()
        assert url == STOCK_EVENTS_ISSUERS
        return json.dumps([[
            "NSE-TICKER", "INE123A", "Acme Limited", ["NSE-TICKER"], ["INE123A01012"], "500001",
        ]]).encode()

    monkeypatch.setattr("providers.corporate_actions.download", download)
    report = bse_report(None, TODAY)
    assert calls == [BSE_CALENDAR, STOCK_EVENTS_UPCOMING, STOCK_EVENTS_ISSUERS]
    assert report.source == "Stock Events BSE-sourced calendar"
    assert "HTTP 403" in report.diagnostics[0]
    assert "2027-04-26" in report.warnings[0]
    assert "HTTP 403" not in " ".join(report.warnings)
    assert report.diagnostics[1].startswith("2 calendar entries")
    actions, _ = upcoming_actions(report.records, TODAY)
    assert [(item.stock, item.CA, item.date) for item in actions] == [
        ("500001", "Dividend - Rs. 2 per share", FUTURE),
        ("500001", "Stock Split - 1:10", FUTURE),
        ("500001", "Bonus - 3:2", None),
    ]


def test_bse_rss_fallback_exposes_limitations(monkeypatch):
    def download(session, url, params, referer):
        if url == BSE_CALENDAR:
            raise CorporateActionsError(502, "Corporate-actions source returned HTTP 403.")
        if url == STOCK_EVENTS_UPCOMING:
            raise CorporateActionsError(503, "Fixture calendar unavailable.")
        assert url == BSE_RSS
        return b"""<rss version="2.0"><channel>
          <item><title>Acme Limited (500001) - EX Date : 08 Jan, 2027</title>
          <description>SEGMENT : Equity | PURPOSE : Interim Dividend - Rs. 5 | RD Date : 09 Jan 2027</description></item>
          <item><title>Acme Debt (999001) - EX Date : 08 Jan, 2027</title>
          <description>SEGMENT : Debt/Others | PURPOSE : Interest Payment</description></item>
        </channel></rss>"""

    monkeypatch.setattr("providers.corporate_actions.download", download)
    report = bse_report(None, TODAY)
    assert report.source == "BSE corporate actions RSS"
    assert "HTTP 403" in report.diagnostics[0]
    assert "HTTP 403" not in " ".join(report.warnings)
    assert report.records[0].stock == "500001"
    assert report.records[0].ex_date == FUTURE
    assert len(report.records) == 1


@pytest.mark.parametrize("status", [502, 503])
def test_api_propagates_source_errors(monkeypatch, status):
    def fail(*args):
        raise CorporateActionsError(status, "Source error.")

    monkeypatch.setattr("api.routes.fetch_corporate_actions", fail)
    with TestClient(app) as client:
        assert client.get("/api/v1/corporate-actions?market=NASDAQ").status_code == 400
        response = client.get("/api/v1/corporate-actions?market=NSE")
        assert response.status_code == status
        assert response.json() == {"detail": "Source error."}


def test_api_handles_empty_coverage(monkeypatch):
    with TestClient(app) as client:
        monkeypatch.setattr("api.routes.fetch_corporate_actions",
                            lambda *args: ProviderReport([], "Fixture provider"))
        response = client.get("/api/v1/corporate-actions?market=BSE")
        assert response.json() == [] and response.status_code == 200
        monkeypatch.setattr("api.routes.fetch_corporate_actions",
                            lambda *args: ProviderReport([], "Fixture provider", ["RSS only."]))
        response = client.get("/api/v1/corporate-actions?market=BSE")
        assert response.status_code == 503 and "RSS only." in response.json()["detail"]


def test_dashboard_displays_actions_and_coverage(monkeypatch):
    monkeypatch.setattr("api.routes.fetch_corporate_actions", lambda *args: ProviderReport(
        [published("Interim Dividend - Rs 5", None)], "Fixture provider",
        warnings=["Actions awaiting an ex-date may be missing."],
        diagnostics=["The official calendar returned HTTP 403."],
    ))

    with TestClient(app) as client:
        def get(url, params, timeout):
            incoming = client.get("/api/v1/corporate-actions", params=params)
            response = requests.Response()
            response.status_code = incoming.status_code
            response.headers.update(incoming.headers)
            response._content = incoming.content
            assert response.headers["X-CA-Coverage"] == "partial"
            assert "HTTP 403" not in response.headers["X-CA-Warning"]
            assert "HTTP 403" in response.headers["X-CA-Diagnostics"]
            return response

        monkeypatch.setattr("requests.get", get)
        path = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
        dashboard = AppTest.from_file(str(path)).run()
        next(button for button in dashboard.button if button.label == "Refresh actions").click().run()
        assert not dashboard.exception
        assert [metric.value for metric in dashboard.metric] == ["1", "0", "0"]
        assert dashboard.dataframe[0].value["Ex-date"].tolist() == ["Awaiting ex-date"]
        assert not dashboard.warning
        assert any(caption.value == "Actions awaiting an ex-date may be missing." for caption in dashboard.caption)
        details = next(expander for expander in dashboard.expander if expander.label == "Source details")
        assert details.text[0].value == "The official calendar returned HTTP 403."
