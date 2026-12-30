import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
import io
import json
import re
from threading import Lock
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup

from config import load_sec_user_agent
from helpers.trading_calendar import IST
from models import MarketDataError
from modules.finnews import Article, Company, canonical_url, company_key

NSE_FEED = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
BSE_FEED = "https://www.bseindia.com/data/xml/announcements.aspx"
SEC_FEED = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&owner=exclude&count=100&output=atom"
SEC_REGISTRY = "https://www.sec.gov/files/company_tickers_exchange.json"
NSE_REGISTRY = (
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv",
)
SOURCE_INFO = {
    "NSE": ("NSE Corporate Announcements", NSE_FEED),
    "BSE": ("BSE Corporate Announcements", BSE_FEED),
    "NYSE": ("SEC EDGAR 8-K", SEC_FEED),
    "NASDAQ": ("SEC EDGAR 8-K", SEC_FEED),
}
ATOM = "{http://www.w3.org/2005/Atom}"


@dataclass(frozen=True)
class NewsBatch:
    articles: list[Article]
    newest: datetime | None
    unresolved: int = 0
    invalid: int = 0


class EdgarAccessError(MarketDataError):
    def __init__(self, message: str, retry_after: str = ""):
        super().__init__("DATA_UNAVAILABLE", message)
        self.retry_after = retry_after


def fetch_bytes(url: str, *, sec_agent: str | None = None) -> bytes:
    agent = sec_agent or "Mozilla/5.0 (compatible; StockRush/1.0)"
    with requests.get(
        url, headers={"User-Agent": agent}, timeout=(4, 8), stream=True, allow_redirects=sec_agent is None,
    ) as response:
        if sec_agent and response.status_code in {403, 429}:
            content = next(response.iter_content(8192), b"").lower()
            if response.status_code == 429 or b"rate threshold" in content:
                explanation = "SEC rate-limited EDGAR access."
            elif b"undeclared automated tool" in content:
                explanation = "SEC rejected the EDGAR contact declaration. Check FINNEWS_SEC_CONTACT or FINNEWS_SEC_USER_AGENT."
            else:
                explanation = "SEC denied access to EDGAR."
            raise EdgarAccessError(
                f"{explanation} HTTP {response.status_code}.", response.headers.get("Retry-After", ""),
            )
        if sec_agent and 300 <= response.status_code < 400:
            raise EdgarAccessError(f"SEC redirected a configured EDGAR endpoint. HTTP {response.status_code}.")
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_content(65536):
            body.extend(chunk)
            if len(body) > 5 * 1024 * 1024:
                raise ValueError("Disclosure feed exceeded the response size limit")
        return bytes(body)


def parse_xml(body: bytes):
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("Unsupported XML declaration")
    return ET.fromstring(body)


def timestamp(value: str) -> datetime:
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00") if value.endswith("Z") else value)
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except ValueError:
            stamp = datetime.strptime(value, "%d-%b-%Y %H:%M:%S")
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=IST)).astimezone(timezone.utc)


def plain_text(value: str) -> str:
    if "<" in value and ">" in value:
        value = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    return " ".join(value.split())


@lru_cache(maxsize=2)
def nse_companies(_day: date) -> dict[str, tuple[Company, ...]]:
    registry = {}
    for url in NSE_REGISTRY:
        text = fetch_bytes(url).decode("utf-8-sig")
        for row in csv.DictReader(io.StringIO(text)):
            fields = {key.strip(): value for key, value in row.items() if key and value}
            name = (fields.get("NAME OF COMPANY") or fields.get("NAME_OF_COMPANY") or "").strip()
            symbol = fields.get("SYMBOL", "").strip()
            if name and symbol:
                registry.setdefault(company_key(name), {})[symbol] = Company(symbol=symbol, name=name)
    if not registry:
        raise ValueError("NSE listing registry had no companies")
    return {key: tuple(companies.values()) for key, companies in registry.items()}


def sec_companies(body: bytes) -> dict[tuple[int, str], tuple[Company, ...]]:
    registry = {}
    data = json.loads(body)
    if not isinstance(data, dict) or data.get("fields") != ["cik", "name", "ticker", "exchange"]:
        raise ValueError("SEC exchange registry schema changed")
    for cik, name, ticker, exchange in data["data"]:
        market = str(exchange).upper()
        if market in {"NASDAQ", "NYSE"} and ticker and name:
            registry.setdefault((int(cik), market), {})[ticker] = Company(symbol=ticker, name=name)
    if not registry:
        raise ValueError("SEC exchange registry had no companies")
    return {key: tuple(companies.values()) for key, companies in registry.items()}


def india_articles(body: bytes, market: str, now: datetime, registry) -> NewsBatch:
    channel = parse_xml(body).find("channel")
    if channel is None:
        raise ValueError("Corporate announcement RSS channel missing")
    source, _ = SOURCE_INFO[market]
    result = []
    newest = None
    unresolved = invalid = 0
    for item in channel.findall("item"):
        try:
            published = timestamp(item.findtext("pubDate", ""))
            if published > now + timedelta(minutes=10):
                invalid += 1
                continue
            newest = max(newest or published, published)
            company = plain_text(item.findtext("title", ""))
            description = plain_text(item.findtext("description", ""))
            url = canonical_url(item.findtext("link", ""))
        except (ValueError, TypeError):
            invalid += 1
            continue
        if market == "NSE":
            companies = registry.get(company_key(company), ())
            # Where the filing URL names the exact symbol, it can resolve same-name listings.
            basename = urlsplit(url).path.rsplit("/", 1)[-1].split("_", 1)[0].upper()
            exact = tuple(c for c in companies if c.symbol == basename)
            companies = exact or companies
            host_ok = urlsplit(url).hostname in {"nsearchives.nseindia.in", "nsearchives.nseindia.com", "www.nseindia.in"}
        else:
            code = item.findtext("scripcode", "").strip()
            if re.fullmatch(r"\d{7}", code):
                continue
            name = re.sub(r"\s*\(\d{6}\)\s*$", "", company).strip()
            companies = (Company(symbol=code, name=name),) if re.fullmatch(r"\d{6}", code) and name else ()
            host_ok = urlsplit(url).hostname in {"www.bseindia.com", "bseindia.com"}
        if len(companies) != 1:
            unresolved += 1
            continue
        if not description or not host_ok:
            invalid += 1
            continue
        summary, _, subject = description.partition("|SUBJECT:")
        subject = subject.strip()
        if "trading window" in (subject or summary[:100]).casefold():
            continue
        headline = subject if subject and subject.casefold() not in {"updates", "press release", "general updates"} else summary
        result.append(Article(
            article_id=item.findtext("guid") or url, source=source, url=url,
            headline=headline[:350], summary=summary.strip()[:1000], published_at=published,
            ingested_at=now, companies=companies, official=True,
        ))
    return NewsBatch(result, newest, unresolved, invalid)


SEC_MATERIAL_ITEMS = {
    "1.01", "1.02", "1.03", "1.05", "2.01", "2.02", "2.03", "2.04", "2.05",
    "2.06", "3.01", "3.02", "4.01", "4.02", "5.01", "5.02", "5.03",
}


def sec_articles(body: bytes, market: str, now: datetime, registry) -> NewsBatch:
    root = parse_xml(body)
    if root.tag != f"{ATOM}feed":
        raise ValueError("EDGAR Atom feed missing")
    result = []
    newest = None
    unresolved = invalid = 0
    for entry in root.findall(f"{ATOM}entry"):
        title = entry.findtext(f"{ATOM}title", "")
        cik = re.search(r"\((\d{10})\)", title)
        link = entry.find(f"{ATOM}link")
        if not cik or link is None:
            invalid += 1
            continue
        try:
            published = timestamp(entry.findtext(f"{ATOM}updated", ""))
            if published > now + timedelta(minutes=10):
                invalid += 1
                continue
            newest = max(newest or published, published)
            url = canonical_url(link.get("href", ""))
        except (ValueError, TypeError):
            invalid += 1
            continue
        if urlsplit(url).hostname != "www.sec.gov":
            invalid += 1
            continue
        companies = registry.get((int(cik[1]), market), ())
        if not companies:
            continue
        if len(companies) > 1:
            unresolved += 1
            continue
        summary = plain_text(entry.findtext(f"{ATOM}summary", ""))
        items = [(number, label.strip()) for number, label in
                 re.findall(r"Item\s+(\d+\.\d+):\s*(.*?)(?=Item\s+\d+\.\d+:|$)", summary)
                 if number in SEC_MATERIAL_ITEMS]
        if not items:
            continue
        event = " · ".join(label for _, label in items)
        form = title.split(" - ", 1)[0]
        headline = f"8-K · {event} (amended)" if form == "8-K/A" else f"{form} · {event}"
        result.append(Article(
            article_id=entry.findtext(f"{ATOM}id") or url, source=SOURCE_INFO[market][0], url=url,
            headline=headline[:350], summary=f"EDGAR filing items: {event}"[:1000],
            published_at=published, ingested_at=now, companies=companies, official=True,
        ))
    return NewsBatch(result, newest, unresolved, invalid)


class EdgarFeed:
    def __init__(self):
        self.lock = Lock()
        self.agent: str | None = None
        self.registry = None
        self.registry_date: date | None = None
        self.feed: bytes | None = None
        self.fetched_at: datetime | None = None
        self.retry_at: datetime | None = None
        self.problem: str | None = None

    def read(self, now: datetime):
        agent = load_sec_user_agent()
        if not agent:
            raise EdgarAccessError("EDGAR requires a contact email. Set FINNEWS_SEC_CONTACT in Stock Rush's .env file.")
        with self.lock:
            if agent != self.agent:
                self.agent = agent
                self.retry_at = None
                self.fetched_at = None
            if self.retry_at and now < self.retry_at:
                raise EdgarAccessError(f"{self.problem} Next check after {self.retry_at:%H:%M UTC}.")
            if self.fetched_at and now - self.fetched_at < timedelta(seconds=60):
                return self.feed, self.registry

            try:
                if self.registry_date != now.date():
                    self.registry = sec_companies(fetch_bytes(SEC_REGISTRY, sec_agent=agent))
                    self.registry_date = now.date()
                body = fetch_bytes(SEC_FEED, sec_agent=agent)
            except EdgarAccessError as error:
                retry = timedelta(minutes=5)
                if error.retry_after.isdecimal():
                    retry = max(retry, timedelta(seconds=int(error.retry_after[:10])))
                elif error.retry_after:
                    try:
                        retry = max(retry, parsedate_to_datetime(error.retry_after) - now)
                    except (ValueError, TypeError, OverflowError):
                        pass
                self.retry_at = now + retry
                self.problem = str(error)
                raise EdgarAccessError(f"{error} Next check after {self.retry_at:%H:%M UTC}.") from error

            self.feed = body
            self.fetched_at = now
            self.retry_at = None
            self.problem = None
            return self.feed, self.registry


class DisclosureProvider:
    def __init__(self):
        self.edgar = EdgarFeed()

    def fetch(self, market: str, since: datetime, now: datetime) -> NewsBatch:
        _, url = SOURCE_INFO[market]
        if market in {"NYSE", "NASDAQ"}:
            body, registry = self.edgar.read(now)
            batch = sec_articles(body, market, now, registry)
        else:
            body = fetch_bytes(url)
            registry = nse_companies(now.date()) if market == "NSE" else {}
            batch = india_articles(body, market, now, registry)
        return NewsBatch(
            [article for article in batch.articles if article.published_at >= since],
            batch.newest, batch.unresolved, batch.invalid,
        )
