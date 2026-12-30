import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
import io
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import requests
from bs4 import BeautifulSoup

from helpers.trading_calendar import IST
from models import MarketDataError
from modules.finnews import Article, Company, canonical_url, company_key
from providers.nse_sources import nse_source_urls

NSE_FEED = "https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml"
BSE_FEED = "https://www.bseindia.com/data/xml/announcements.aspx"
NSE_REGISTRY = (
    "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
    "https://nsearchives.nseindia.com/emerge/corporates/content/SME_EQUITY_L.csv",
)
DISCLOSURE_SOURCES = {
    "NSE": ("NSE Corporate Announcements", NSE_FEED),
    "BSE": ("BSE Corporate Announcements", BSE_FEED),
}


@dataclass(frozen=True)
class NewsBatch:
    articles: list[Article]
    newest: datetime | None
    unresolved: int = 0
    invalid: int = 0


def fetch_bytes(url: str) -> bytes:
    with requests.get(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; StockRush/1.0)"}, timeout=(4, 8), stream=True,
    ) as response:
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


def nse_document(url: str, parse):
    failures = []
    for candidate in nse_source_urls(url):
        try:
            return parse(fetch_bytes(candidate))
        except requests.HTTPError as error:
            code = error.response.status_code if error.response is not None else None
            if code == 429:
                raise
            detail = f"HTTP {code}" if code else "HTTP request failed"
        except requests.RequestException:
            detail = "Network request failed"
        except (ValueError, SyntaxError, csv.Error):
            detail = "Unexpected document format"
        failures.append(f"{urlsplit(candidate).hostname}: {detail}")
    raise MarketDataError("DATA_UNAVAILABLE", f"NSE {urlsplit(url).path} unavailable. " + ". ".join(failures))


def nse_listing_csv(body: bytes) -> list[Company]:
    companies = []
    for row in csv.DictReader(io.StringIO(body.decode("utf-8-sig"))):
        fields = {key.strip(): value for key, value in row.items() if key and value}
        name = (fields.get("NAME OF COMPANY") or fields.get("NAME_OF_COMPANY") or "").strip()
        symbol = fields.get("SYMBOL", "").strip()
        if name and symbol:
            companies.append(Company(symbol=symbol, name=name))
    if not companies:
        raise ValueError("NSE listing registry had no companies")
    return companies


@lru_cache(maxsize=2)
def nse_companies(_day: date) -> dict[str, tuple[Company, ...]]:
    registry = {}
    for url in NSE_REGISTRY:
        for company in nse_document(url, nse_listing_csv):
            registry.setdefault(company_key(company.name), {})[company.symbol] = company
    return {key: tuple(companies.values()) for key, companies in registry.items()}


def india_articles(body: bytes, market: str, now: datetime, registry) -> NewsBatch:
    channel = parse_xml(body).find("channel")
    if channel is None:
        raise ValueError("Corporate announcement RSS channel missing")
    source, _ = DISCLOSURE_SOURCES[market]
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


class DisclosureProvider:
    def fetch(self, market: str, since: datetime, now: datetime) -> NewsBatch:
        _, url = DISCLOSURE_SOURCES[market]
        if market == "NSE":
            registry = nse_companies(now.date())
            batch = nse_document(url, lambda body: india_articles(body, market, now, registry))
        else:
            batch = india_articles(fetch_bytes(url), market, now, {})
        return NewsBatch(
            [article for article in batch.articles if article.published_at >= since],
            batch.newest, batch.unresolved, batch.invalid,
        )
