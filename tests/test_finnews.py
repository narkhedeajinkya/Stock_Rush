from datetime import datetime, timedelta, timezone
import json

import pytest
from fastapi.testclient import TestClient
import requests

from api.routes import app
from modules.finnews import Article, Company, assess, canonical_url, priority_for
from modules.finnews_service import NewsMonitor
from providers.finnews import (
    SEC_FEED, SEC_REGISTRY, DisclosureProvider, EdgarAccessError, EdgarFeed, NewsBatch, fetch_bytes,
    india_articles, sec_articles,
)
from providers.finnews_press import PublisherNewsProvider

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
ISSUER = Company(symbol="DEMO", name="Example Limited")
NSE_RSS = b"""<rss><channel>
  <item><title>Example Ltd</title><link>https://nsearchives.nseindia.in/corporate/DEMO_results.pdf?utm_source=rss</link>
  <description>Example Ltd issued quarterly results and cuts guidance. |SUBJECT: Financial Results</description>
  <pubDate>30-Dec-2026 17:00:00</pubDate></item>
  <item><title>Unresolved company</title><link>https://nsearchives.nseindia.in/other</link>
  <description>Contract award</description><pubDate>30-Dec-2026 17:01:00</pubDate></item>
</channel></rss>"""


def article(**overrides):
    data = {
        "article_id": "demo-filing", "source": "NSE Corporate Announcements",
        "url": "https://nsearchives.nseindia.in/corporate/DEMO_filing.pdf",
        "headline": "Quarterly financial results", "summary": "Issuer cuts guidance.",
        "published_at": NOW - timedelta(hours=1), "ingested_at": NOW,
        "companies": (ISSUER,), "official": True,
    }
    return Article(**(data | overrides))


def test_normalization_and_exchange_resolution():
    batch = india_articles(NSE_RSS, "NSE", NOW, {"example": (ISSUER,)})
    row, = batch.articles
    assert row.companies == (ISSUER,)
    assert row.published_at == datetime(2026, 12, 30, 11, 30, tzinfo=timezone.utc)
    assert row.url.endswith("/DEMO_results.pdf")
    assert batch.unresolved == 1
    assert canonical_url("https://EXAMPLE.com/story?z=2&utm_medium=rss&a=1#link") == "https://example.com/story?a=1&z=2"
    with pytest.raises(ValueError):
        canonical_url("http://example.com/")
    with pytest.raises(ValueError):
        india_articles(b"<!DOCTYPE rss><rss/>", "NSE", NOW, {})


def test_edgar_contact_reads_dotenv_and_process_override(monkeypatch, tmp_path):
    from config import load_sec_user_agent

    monkeypatch.setattr("config.__file__", str(tmp_path / "config.py"))
    monkeypatch.delenv("FINNEWS_SEC_USER_AGENT", raising=False)
    monkeypatch.delenv("FINNEWS_SEC_CONTACT", raising=False)
    (tmp_path / ".env").write_text("FINNEWS_SEC_CONTACT=filings@example.com\n", encoding="utf-8")
    assert load_sec_user_agent() == "Stock Rush FinNEWS filings@example.com"

    monkeypatch.setenv("FINNEWS_SEC_USER_AGENT", "Example Monitor <sec@example.org>")
    assert load_sec_user_agent() == "Example Monitor <sec@example.org>"
    monkeypatch.setenv("FINNEWS_SEC_USER_AGENT", "Example Monitor https://example.org")
    assert load_sec_user_agent() is None


def test_edgar_shares_requests_and_keeps_market_mapping(monkeypatch):
    fixture = b"""<feed xmlns="http://www.w3.org/2005/Atom">
    <entry><title>8-K - Example (0000123456) (Filer)</title>
    <link href="https://www.sec.gov/Archives/filing.htm"/>
    <id>example-1</id><updated>2026-12-30T06:30:00-05:00</updated>
    <summary>Item 2.02: Results of Operations and Financial Condition</summary></entry></feed>"""
    registry = json.dumps({
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [[123456, "Example Limited", "DEMO", "NYSE"]],
    }).encode()
    calls = []

    def get(url, *, sec_agent):
        calls.append((url, sec_agent))
        return {SEC_REGISTRY: registry, SEC_FEED: fixture}[url]

    monkeypatch.setattr("providers.finnews.fetch_bytes", get)
    monkeypatch.setattr("providers.finnews.load_sec_user_agent", lambda: "Example Monitor sec@example.com")
    provider = DisclosureProvider()
    since = NOW - timedelta(days=1)
    row, = provider.fetch("NYSE", since, NOW).articles
    assert row.companies == (ISSUER,)
    assert row.official
    assert not provider.fetch("NASDAQ", since, NOW).articles
    assert calls == [(SEC_REGISTRY, "Example Monitor sec@example.com"), (SEC_FEED, "Example Monitor sec@example.com")]


def test_edgar_honors_retry_after_and_allows_a_corrected_declaration(monkeypatch):
    calls = []
    agent = ["Example Monitor sec@example.com"]

    def get(url, *, sec_agent):
        calls.append(sec_agent)
        raise EdgarAccessError("SEC rate-limited EDGAR access. HTTP 403.", "600")

    monkeypatch.setattr("providers.finnews.fetch_bytes", get)
    monkeypatch.setattr("providers.finnews.load_sec_user_agent", lambda: agent[0])
    feed = EdgarFeed()
    with pytest.raises(EdgarAccessError, match="HTTP 403"):
        feed.read(NOW)
    with pytest.raises(EdgarAccessError, match="12:10 UTC"):
        feed.read(NOW + timedelta(minutes=6))
    assert len(calls) == 1

    agent[0] = "Example Monitor corrected@example.com"
    with pytest.raises(EdgarAccessError, match="HTTP 403"):
        feed.read(NOW + timedelta(minutes=6))
    assert calls[-1] == agent[0]
    assert len(calls) == 2


def test_edgar_reports_undeclared_tool_and_disables_redirects(monkeypatch):
    class BlockedResponse:
        status_code = 403
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def iter_content(self, _):
            yield b"<title>Your Request Originates from an Undeclared Automated Tool</title>"

    def get(url, **options):
        assert url == SEC_FEED
        assert options["headers"]["User-Agent"] == "Example Monitor sec@example.com"
        assert options["allow_redirects"] is False
        return BlockedResponse()

    monkeypatch.setattr("providers.finnews.requests.get", get)
    with pytest.raises(EdgarAccessError, match="rejected the EDGAR contact declaration"):
        fetch_bytes(SEC_FEED, sec_agent="Example Monitor sec@example.com")


def test_missing_edgar_contact_does_not_request_sec(monkeypatch):
    monkeypatch.setattr("providers.finnews.load_sec_user_agent", lambda: None)

    def unexpected(*_, **__):
        pytest.fail("EDGAR request made without a contact")

    monkeypatch.setattr("providers.finnews.fetch_bytes", unexpected)
    with pytest.raises(EdgarAccessError, match="FINNEWS_SEC_CONTACT"):
        EdgarFeed().read(NOW)


def test_sec_uses_explicit_exchange_registration():
    feed = b"""<feed xmlns="http://www.w3.org/2005/Atom">
    <entry><title>8-K - Example (0000123456) (Filer)</title>
    <link href="https://www.sec.gov/Archives/filing.htm"/>
    <id>example-1</id><updated>2026-12-30T06:30:00-05:00</updated>
    <summary>Item 2.02: Results of Operations and Financial Condition</summary></entry></feed>"""
    registry = {(123456, "NYSE"): (ISSUER,)}
    row, = sec_articles(feed, "NYSE", NOW, registry).articles
    assert row.companies == (ISSUER,)
    assert "Results of Operations" in row.headline
    assert not sec_articles(feed, "NASDAQ", NOW, registry).articles


@pytest.mark.parametrize(("score", "expected"), [
    (24.99, "INFORMATIONAL"), (25, "LOW"), (49.99, "LOW"), (50, "MEDIUM"),
    (74.99, "MEDIUM"), (75, "HIGH"), (89.99, "HIGH"), (90, "CRITICAL"),
])
def test_priority_boundaries(score, expected):
    assert priority_for(score, confirmed=True) == expected
    assert priority_for(100, confirmed=False) == "HIGH"


def test_unverified_claim_and_indirect_companies():
    source = article(
        summary="Proposed restrictions could affect sales. Issuer cuts guidance.",
        official=False, companies=(ISSUER, Company(symbol="OTHER", name="Other Company")),
    )
    alert = assess(source, ISSUER, "NSE", NOW)
    assert alert.sentiment == "UNCERTAIN"
    assert alert.verification_status == "DEVELOPING"
    assert alert.priority != "CRITICAL"
    assert alert.related_companies[0].relationship == "CO_MENTIONED"
    assert alert.missing_factors


def test_deduplication_and_corrections_keep_alert_identity():
    monitor = NewsMonitor()
    state = monitor.markets["NSE"]
    original = article()
    monitor.ingest(state, "NSE", original, NOW)
    monitor.ingest(state, "NSE", original, NOW)
    duplicate = article(article_id="duplicate", url="https://nsearchives.nseindia.in/corporate/copy.pdf")
    monitor.ingest(state, "NSE", duplicate, NOW)
    original_id, = state.alerts
    corrected = article(
        article_id="correction", url="https://nsearchives.nseindia.in/corporate/correction.pdf",
        headline="Correction: Quarterly financial results",
        summary="Issuer raises guidance.", published_at=NOW,
    )
    monitor.ingest(state, "NSE", corrected, NOW)
    monitor.ingest(state, "NSE", original, NOW)
    alert, = state.alerts.values()
    assert alert.alert_id == original_id
    assert alert.sentiment == "POSITIVE"
    assert state.events[-1].type == "CORRECTED"
    assert alert.history


def test_monitoring_api_websocket_and_replay(monkeypatch):
    class FixtureProvider:
        def fetch(self, market, since, now):
            if market == "BSE":
                raise requests.ConnectionError("upstream down")
            return NewsBatch([article()], NOW - timedelta(hours=1))

    monitor = NewsMonitor(provider=FixtureProvider(), clock=lambda: NOW)
    monkeypatch.setattr("api.finnews.NewsMonitor", lambda: monitor)
    with TestClient(app) as client:
        assert client.get("/api/v1/health").json() == {"status": "OK"}
        assert client.post("/api/v1/monitoring", json={"market": "UNKNOWN"}).status_code == 400
        assert client.post("/api/v1/monitoring", json={}).status_code == 422
        assert client.post("/api/v1/monitoring", json={"market": " nse "}).status_code == 202
        assert "already" in client.post("/api/v1/monitoring", json={"market": "NSE"}).json()["message"]
        with client.websocket_connect("/ws/alerts?market=NSE") as socket:
            ready = socket.receive_json()
            event = socket.receive_json()
        assert ready["type"] == "READY"
        assert event["type"] == "CREATED"
        assert event["alert"]["symbol"] == "DEMO"

        with client.websocket_connect("/ws/alerts?market=NSE&cursor=0&stream_id=old-process") as socket:
            assert socket.receive_json()["type"] == "RESET"
            assert socket.receive_json()["cursor"] == event["cursor"]
        with client.websocket_connect("/ws/alerts?market=NSE&cursor=0") as socket:
            assert socket.receive_json()["type"] == "READY"
            assert socket.receive_json() == event

        result = client.get("/api/v1/alerts?market=NSE&category=EARNINGS&limit=1&q=demo").json()
        assert result["total"] == 1
        alert, = result["alerts"]
        assert alert["source_url"].endswith("DEMO_filing.pdf")
        assert alert["published_at"]
        assert client.get(f"/api/v1/alerts/{alert['alert_id']}").status_code == 200
        assert client.get("/api/v1/alerts?market=NSE&limit=0").status_code == 422


def test_publisher_news_uses_exchange_and_headline_evidence(monkeypatch):
    nyse = Company(symbol="BIG", name="Big Company Inc")
    nasdaq = Company(symbol="PEER", name="Peer Holdings")
    monkeypatch.setattr("providers.finnews_press.us_listings", lambda _: {
        "BIG": ("NYSE", nyse), "PEER": ("NASDAQ", nasdaq),
    })
    headline = {
        "id": "story", "title": "Big Company cuts guidance",
        "article_url": "https://publisher.example/story?utm_campaign=rss",
        "publisher": {"name": "Example Publisher"},
        "published_utc": "2026-12-30T11:05:00Z", "tickers": ["BIG", "PEER"],
    }
    monkeypatch.setattr("providers.finnews_press.news_page", lambda _: (headline,))
    provider = PublisherNewsProvider()
    item, = provider.fetch("NYSE", NOW - timedelta(days=1), NOW).articles
    assert item.companies == (nyse,)
    assert item.mentioned_companies == (nasdaq,)
    assert not provider.fetch("NASDAQ", NOW - timedelta(days=1), NOW).articles
    alert = assess(item, nyse, "NYSE", NOW)
    assert alert.verification_status == "UNVERIFIED"
    assert alert.related_companies[0].symbol == "PEER"

    solicitor = headline | {"title": "Big Company lead plaintiff deadline reminder"}
    monkeypatch.setattr("providers.finnews_press.news_page", lambda _: (solicitor,))
    assert not provider.fetch("NYSE", NOW - timedelta(days=1), NOW).articles


def test_disputed_updates_keep_original_alert_id():
    monitor = NewsMonitor()
    state = monitor.markets["NSE"]
    headline = "Example Company publishes updated guidance"
    monitor.ingest(state, "NSE", article(headline=headline, summary="Issuer raises guidance."), NOW)
    monitor.ingest(state, "NSE", article(
        article_id="different-source", headline=headline, summary="Issuer cuts guidance.",
        source="Example Publisher", url="https://publisher.example/guidance", official=False,
    ), NOW)
    alert, = state.alerts.values()
    assert alert.verification_status == "DISPUTED"
    assert alert.sentiment == "UNCERTAIN"
    assert len(alert.evidence) == 2


@pytest.mark.parametrize("market", ["NSE", "BSE", "NYSE", "NASDAQ"])
def test_unavailable_source_is_reported(market):
    import asyncio

    class Outage:
        def fetch(self, *_):
            raise requests.Timeout("timeout")

    monitor = NewsMonitor(provider=Outage(), clock=lambda: NOW)
    assert asyncio.run(monitor.refresh(market)) is False
    assert monitor.markets[market].health.status == "UNAVAILABLE"
    assert monitor.markets[market].health.last_success is None
