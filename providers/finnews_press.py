import csv
from datetime import date, datetime, timedelta
from functools import lru_cache
from itertools import islice
import re
from threading import Lock

import requests

from config import load_massive_api_key
from modules.finnews import Article, Company, canonical_url, company_key
from providers.finnews import NewsBatch, fetch_bytes, plain_text, timestamp
from providers.massive_provider import API_URL, MassiveProvider

NEWS_PATH = "/v2/reference/news"
PRESS_SOURCE = ("Massive publisher news", API_URL + NEWS_PATH)
SYMBOL_DIR = "https://www.nasdaqtrader.com/dynamic/SymDir"
NEWS_LOCK = Lock()
SOLICITATION = re.compile(
    r"\blead plaintiff deadline\b|\blaw firm reminds investors\b|\bcontact .{0,120} before application deadline\b",
    re.I,
)


@lru_cache(maxsize=2)
def us_listings(_day: date) -> dict[str, tuple[str, Company]]:
    directory = {}
    for market, file, symbol_key in (
        ("NASDAQ", "nasdaqlisted.txt", "Symbol"),
        ("NYSE", "otherlisted.txt", "ACT Symbol"),
    ):
        text = fetch_bytes(f"{SYMBOL_DIR}/{file}").decode("utf-8-sig")
        for row in csv.DictReader(text.splitlines(), delimiter="|"):
            if (row.get("Test Issue") != "N" or row.get("ETF") != "N"
                    or (market == "NYSE" and row.get("Exchange") != "N")):
                continue
            name = re.split(r" - | (?:Class [A-Z] )?(?:Common Stock|Ordinary Shares|American Depositary Shares)\b",
                            row["Security Name"], maxsplit=1, flags=re.I)[0].strip()
            symbol = row[symbol_key]
            if symbol and name:
                directory[symbol] = (market, Company(symbol=symbol, name=name))
    if not directory:
        raise ValueError("U.S. exchange symbol directories had no listings")
    return directory


@lru_cache(maxsize=2)
def news_page(minute: datetime):
    key = load_massive_api_key()
    if not key:
        return ()
    with requests.Session() as session:
        provider = MassiveProvider(key, session, minute)
        return tuple(islice(provider.reference_rows(NEWS_PATH, {
            "published_utc.gte": (minute - timedelta(days=2)).isoformat(),
            "sort": "published_utc", "order": "desc", "limit": 100,
        }), 100))


def headline_names_company(headline: str, company: Company) -> bool:
    if re.search(rf"(?:\$|\b(?:NYSE|NASDAQ)\s*:\s*){re.escape(company.symbol)}(?![\w.])", headline, re.I):
        return True
    alias = company_key(company.name)
    return len(alias) >= 4 and f" {alias} " in f" {company_key(headline)} "


class PublisherNewsProvider:
    def fetch(self, market: str, since: datetime, now: datetime) -> NewsBatch:
        # Both U.S. markets use the same bounded page and listing directory.
        with NEWS_LOCK:
            raw_articles = news_page(now.replace(second=0, microsecond=0))
            listings = us_listings(now.date())
        articles = []
        newest = None
        unresolved = invalid = 0
        for row in raw_articles:
            try:
                published = timestamp(row["published_utc"])
                url = canonical_url(row["article_url"])
                headline = plain_text(row["title"])
                publisher = plain_text(row["publisher"]["name"])
                tickers = row["tickers"]
                if not isinstance(tickers, list) or not publisher or not headline:
                    raise ValueError("News item is missing publisher metadata")
            except (KeyError, TypeError, ValueError, AttributeError):
                invalid += 1
                continue
            if not since <= published <= now + timedelta(minutes=10):
                continue
            newest = max(newest or published, published)
            if SOLICITATION.search(headline):
                continue
            tagged = [listings[symbol] for symbol in dict.fromkeys(s for s in tickers if isinstance(s, str))
                      if symbol in listings]
            direct = tuple(company for venue, company in tagged
                           if venue == market and headline_names_company(headline, company))
            if not direct:
                unresolved += any(venue == market for venue, _ in tagged)
                continue
            mentions = tuple(company for _, company in tagged if company not in direct)
            articles.append(Article(
                article_id=str(row.get("id") or url), source=publisher, url=url,
                headline=headline[:350], published_at=published, ingested_at=now,
                companies=direct, mentioned_companies=mentions,
            ))
        return NewsBatch(articles, newest, unresolved, invalid)
