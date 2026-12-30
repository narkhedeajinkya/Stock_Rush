from datetime import date, datetime
from zipfile import ZipFile

import pytest

from config import NSE_ARCHIVE_MIRRORS, NSE_ARCHIVE_URL
from conftest import DAY, NOW, PREVIOUS
from helpers.trading_calendar import IST
from main import market_movers
from providers.base_provider import ArchiveError, ArchiveMissing
from providers.bse_provider import BSEProvider
from providers.nse_provider import NSEProvider


@pytest.mark.parametrize("market", ["NSE", "BSE"])
def test_success_and_empty_movers(market, archive, master, settings):
    archive(market, DAY, [{"ClsPric": "104.999", "SctySrs": "SM" if market == "NSE" else "M"}])
    master(market, DAY, [{"instrument_type": "SME_EQUITY"}])
    result = market_movers(market, DAY, settings=settings, now=NOW)
    assert result.status == "SUCCESS"
    assert result.summary.total_stocks_analyzed == 1
    assert list(result.Gainers.values()) == [[], [], [], [], []]


def test_missing_today_and_historical(settings):
    assert market_movers("BSE", DAY, settings=settings, now=NOW).status == "DATA_UNAVAILABLE"
    after_close = datetime(2026, 12, 24, 18, tzinfo=IST)
    assert market_movers("BSE", DAY, settings=settings, now=after_close).status == "EOD_DATA_PENDING"


@pytest.mark.parametrize("bad", ["date", "source", "segment", "corrupt", "member", "empty"])
def test_reject_mismatched_archive(archive, settings, bad):
    rows = {"source": [{"Src": "NSE"}], "segment": [{"Sgmt": "FO"}], "empty": []}
    path = archive("BSE", DAY, rows.get(bad, [{}]), file_day=PREVIOUS if bad == "date" else None)
    if bad == "corrupt":
        path.write_bytes(b"<html>temporary error</html>")
    if bad == "member":
        with ZipFile(path, mode="w") as zipped:
            zipped.writestr("../wrong.csv", "untrusted")
    result = market_movers("BSE", DAY, settings=settings, now=NOW)
    assert result.status == "DATA_UNAVAILABLE"
    assert not any(result.Gainers.values())


@pytest.mark.parametrize("market,expected_url", [
    ("NSE", "https://archives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20261224_F_0000.csv.zip"),
    ("BSE", "https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_20261224_F_0000.CSV"),
])
def test_downloads_default_exchange_report_without_local_files(market, expected_url, archive, monkeypatch):
    from config import Settings

    path = archive(market, DAY, [{}])
    if market == "BSE":
        with ZipFile(path) as zipped:
            payload = zipped.read(zipped.namelist()[0])
    else:
        payload = path.read_bytes()
    path.unlink()

    for name in ("ARCHIVES", "NSE_URL", "BSE_URL", "NSE_METADATA_URL", "BSE_METADATA_URL"):
        monkeypatch.delenv(f"STOCK_RUSH_{name}", raising=False)
    requested = []

    class Reply:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, chunk_size):
            yield payload

    def download(self, url, **kwargs):
        requested.append(url)
        headers = kwargs["headers"]
        if market == "BSE":
            assert headers["Referer"] == "https://www.bseindia.com/markets/MarketInfo/BhavCopy.aspx"
            assert "StockRush/1.0" in headers["User-Agent"]
            assert "text/csv" in headers["Accept"]
        else:
            assert "StockRush/1.0" in headers["User-Agent"]
        return Reply()

    monkeypatch.setattr("requests.Session.get", download)
    settings = Settings()
    assert settings.archive_dir is None
    result = market_movers(market, DAY, settings=settings, now=NOW)
    assert result.status == "PARTIAL_SUCCESS"
    assert result.Gainers["5%"][0].symbol == "ALPHA"
    assert result.summary.total_stocks_analyzed == 1
    assert requested == [expected_url]
    assert "HTTPS feed" in result.sources["bhavcopy"]


def test_nse_alternate_archive_is_validated_after_an_upstream_failure(archive, monkeypatch):
    path = archive("NSE", DAY, [{}])
    payload = path.read_bytes()
    seen = []

    class Reply:
        def __init__(self, status, body=b""):
            self.status_code = status
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, chunk_size):
            yield self.body

    def download(self, url, **kwargs):
        seen.append(url)
        replies = (Reply(403), Reply(200, b"<html>temporarily unavailable</html>"), Reply(200, payload))
        return replies[len(seen) - 1]

    monkeypatch.setattr("requests.Session.get", download)
    result = NSEProvider(None, NSE_ARCHIVE_URL).load(date.fromisoformat(DAY))
    assert seen == [url.format(filename=path.name) for url in (NSE_ARCHIVE_URL, *NSE_ARCHIVE_MIRRORS)]
    assert "nsearchives.nseindia.com" in result.source
    assert result.frame.iloc[0]["TradDt"] == DAY


@pytest.mark.parametrize("all_missing", [True, False])
def test_nse_keeps_missing_archives_distinct_from_unavailable_hosts(monkeypatch, all_missing):
    provider = NSEProvider(None, NSE_ARCHIVE_URL)

    def load_url(day, name, url, **options):
        if not all_missing and url == NSE_ARCHIVE_URL:
            raise ArchiveError("HTTP 403")
        raise ArchiveMissing("Report missing")

    monkeypatch.setattr(provider, "_load_archive_url", load_url)
    expected = ArchiveMissing if all_missing else ArchiveError
    with pytest.raises(expected) as error:
        provider.load(date.fromisoformat(DAY))

    assert isinstance(error.value, ArchiveMissing) is all_missing
    assert "nsearchives.nseindia.in" in str(error.value)
    if not all_missing:
        assert "HTTP 403" in str(error.value)


def test_https_fallback_from_local_cache(archive, settings, monkeypatch):
    path = archive("BSE", DAY, [{}])
    payload = path.read_bytes()
    path.unlink()
    provider = BSEProvider(settings.archive_dir, "https://feed.example/{filename}")
    seen = []

    class Reply:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, chunk_size):
            yield payload

    def download(self, url, **kwargs):
        seen.append(url)
        assert kwargs["stream"] and not kwargs["allow_redirects"]
        assert kwargs["headers"] == {}
        return Reply()

    monkeypatch.setattr("requests.Session.get", download)
    result = provider.load(date.fromisoformat(DAY))
    assert seen == [f"https://feed.example/{path.name}"]
    assert "HTTPS feed" in result.source
    assert result.frame.iloc[0]["TckrSymb"] == "ALPHA"


@pytest.mark.parametrize("metadata_day", [DAY, PREVIOUS])
def test_remote_metadata_requires_matching_date(settings, monkeypatch, metadata_day):
    provider = BSEProvider(settings.archive_dir, None, "https://feed.example/{filename}")
    raw = ("isin,instrument_id,company,instrument_type,date\n"
           f"INE123A01011,100,Alpha Industries,EQUITY,{metadata_day}\n").encode()

    def download(day, name, template, size_limit):
        assert name == f"securities_{DAY}.csv"
        return raw

    monkeypatch.setattr(provider, "_download", download)
    day = date.fromisoformat(DAY)
    if metadata_day != DAY:
        with pytest.raises(ArchiveError, match="security master date"):
            provider.load_metadata(day)
    else:
        result = provider.load_metadata(day)
        assert result.frame.iloc[0]["company"] == "Alpha Industries"
        assert "HTTPS feed" in result.source


def test_reject_http_feed(settings):
    provider = BSEProvider(settings.archive_dir, "http://feed.example/{filename}")
    with pytest.raises(ArchiveError, match="HTTPS URL"):
        provider.load(date.fromisoformat(DAY))
