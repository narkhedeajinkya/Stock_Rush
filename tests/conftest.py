import csv
import io
from datetime import date, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from config import Settings
from helpers.trading_calendar import IST
from modules.data_fetcher import select_provider

DAY = "2026-12-24"
PREVIOUS = "2026-12-23"
NOW = datetime(2026, 12, 27, 12, tzinfo=IST)


@pytest.fixture
def dashboard_session(monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr("dashboard.readiness.api_is_ready", lambda _: True)

    path = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
    return lambda: AppTest.from_file(str(path)).run()


@pytest.fixture
def signed_in_dashboard(dashboard_session, monkeypatch):
    def sign_in():
        key = "stock-rush-test-access"
        monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", key)
        dashboard = dashboard_session()
        dashboard.text_input[0].input(key)
        dashboard.button[0].click().run()
        return dashboard

    return sign_in


@pytest.fixture
def settings(tmp_path):
    return Settings(archive_dir=tmp_path, nse_url=None, bse_url=None, nse_metadata_url=None,
                    bse_metadata_url=None, yahoo_enabled=False)


@pytest.fixture
def archive(settings):
    def write(market, day, rows, *, file_day=None):
        provider = select_provider(market, settings)
        name = provider.filename(date.fromisoformat(day))
        provider.root.mkdir(exist_ok=True)
        defaults = {"TradDt": file_day or day, "Sgmt": "CM", "Src": market,
                    "FinInstrmId": "100", "ISIN": "INE123A01011", "TckrSymb": "ALPHA",
                    "SctySrs": "EQ", "FinInstrmNm": "Alpha Industries",
                    "ClsPric": "105.00", "PrvsClsgPric": "100.00"}
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=defaults)
        writer.writeheader()
        writer.writerows(defaults | row for row in rows)
        path = provider.root / name
        with ZipFile(path, mode="w", compression=ZIP_DEFLATED) as zipped:
            zipped.writestr(name.removesuffix(".zip"), buffer.getvalue())
        return path
    return write


@pytest.fixture
def master(settings):
    def write(market, day, rows):
        folder = settings.archive_dir / market
        folder.mkdir(exist_ok=True)
        defaults = {"isin": "INE123A01011", "instrument_id": "100", "company": "Alpha Industries",
                    "instrument_type": "EQUITY", "action": "NONE", "reference_close": "",
                    "listing_date": "", "yahoo_symbol": ""}
        with (folder / f"securities_{day}.csv").open("w", newline="", encoding="utf-8") as output:
            writer = csv.DictWriter(output, fieldnames=defaults)
            writer.writeheader()
            writer.writerows(defaults | row for row in rows)
    return write
