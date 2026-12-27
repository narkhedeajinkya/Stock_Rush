from datetime import date
from decimal import Decimal

import pytest

from conftest import DAY, NOW, PREVIOUS
from helpers.data_recovery_engine import DataRecoveryEngine
from main import market_movers
from models import SessionRequest
from modules.data_fetcher import select_provider
from modules.data_processor import Instrument


def test_dedupe_and_non_equity(archive, master, settings):
    archive("NSE", DAY, [{}, {}, {"ISIN": "INF123A01011", "FinInstrmId": "200", "TckrSymb": "FUND"},
                         {"ISIN": "INE124A01011", "FinInstrmId": "300", "TckrSymb": "BETA"},
                         {"ISIN": "INE124A01011", "FinInstrmId": "300", "TckrSymb": "BETA",
                          "ClsPric": "120"}])
    master("NSE", DAY, [{}])
    result = market_movers("NSE", DAY, settings=settings, now=NOW)
    assert result.status == "PARTIAL_SUCCESS"
    assert result.summary.total_stocks_analyzed == 1
    assert result.summary.total_stocks_excluded == 1
    assert result.diagnostics.duplicate_rows == 2
    assert result.diagnostics.filtered_rows == 1
    assert result.diagnostics.exclusions[0].reason == "conflicting_duplicate_instrument"


@pytest.mark.parametrize("bad", ["", "-1", "0", "NaN", "Infinity", "text"])
def test_invalid_reference_and_current(archive, master, settings, bad):
    archive("BSE", DAY, [{"PrvsClsgPric": bad}, {"ISIN": "INE124A01011", "FinInstrmId": "200",
                                             "TckrSymb": "BETA", "ClsPric": bad}])
    master("BSE", DAY, [{}])
    result = market_movers("BSE", DAY, settings=settings, now=NOW)
    assert result.status == "PARTIAL_SUCCESS"
    assert {item.reason for item in result.diagnostics.exclusions} == {
        "missing_comparable_reference", "missing_current_close",
    }


def test_previous_close_recovery_is_dated_and_has_provenance(archive, master, settings):
    archive("NSE", DAY, [{"PrvsClsgPric": "", "ClsPric": "118"}])
    archive("NSE", PREVIOUS, [{"ClsPric": "100"}])
    master("NSE", DAY, [{}])
    result = market_movers("NSE", DAY, settings=settings, now=NOW)
    assert result.Gainers["15%"][0].change == 18.0
    assert result.diagnostics.quality_flags["previous_archive_recovery"] == 1
    assert "20261223" in result.diagnostics.price_sources["INE123A01011"]["reference"]


def test_previous_close_requires_corporate_action_verification(archive, settings):
    archive("NSE", DAY, [{"PrvsClsgPric": ""}])
    archive("NSE", PREVIOUS, [{"ClsPric": "100"}])
    result = market_movers("NSE", DAY, settings=settings, now=NOW)
    assert result.diagnostics.exclusions[0].reason == "missing_comparable_reference"
    assert result.diagnostics.quality_flags["corporate_action_status_unverified"] == 1


@pytest.mark.parametrize("action,reference,listing,change,reason", [
    ("SPLIT", "100", "", 5.0, None),
    ("SPLIT", "", "", None, "corporate_action_reference_unavailable"),
    ("NON_COMPARABLE", "100", "", None, "non_comparable_corporate_action"),
    ("NONE", "100", DAY, None, "new_listing_without_comparable_close"),
])
def test_action_comparability(archive, master, settings, action, reference, listing, change, reason):
    archive("NSE", DAY, [{"PrvsClsgPric": "200"}])
    master("NSE", DAY, [{"action": action, "reference_close": reference, "listing_date": listing}])
    result = market_movers("NSE", DAY, settings=settings, now=NOW)
    if change is None:
        assert result.diagnostics.exclusions[0].reason == reason
    else:
        assert result.Gainers["5%"][0].change == change
        assert "security master" in result.diagnostics.price_sources["INE123A01011"]["reference"]


def test_missing_company_and_unverified_mover(archive, settings):
    archive("BSE", DAY, [{"FinInstrmNm": ""}])
    result = market_movers("BSE", DAY, settings=settings, now=NOW)
    assert result.status == "PARTIAL_SUCCESS"
    assert result.Gainers["5%"][0].company is None
    assert result.diagnostics.quality_flags["mover_corporate_action_unverified"] == 1


@pytest.mark.parametrize("prior,expected", [(Decimal("100.000001"), Decimal("110")),
                                           (Decimal("100.01"), None)])
def test_yahoo_requires_matching_price_basis(settings, prior, expected):
    request = SessionRequest("NSE", date.fromisoformat(DAY), date.fromisoformat(PREVIOUS))
    provider = select_provider("NSE", settings)
    row = Instrument("100", "INE123A01011", "ALPHA", "Alpha", None, Decimal("100"),
                     "NONE", "", "ALPHA.NS")
    engine = DataRecoveryEngine(provider, request, yahoo_budget=1,
                                yahoo_fetch=lambda symbol, request: (prior, Decimal("110")))
    engine.recover(row)
    assert row.current == expected
    assert ("current" in row.sources) == (expected is not None)
