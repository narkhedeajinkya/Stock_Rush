from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from gzip import GzipFile
from io import BytesIO
import json
import re
from threading import Lock
from urllib.parse import urlsplit

from modules.finnews import Article, Company, canonical_url, company_key
from providers.finnews import NewsBatch, fetch_bytes, nse_companies, parse_xml, plain_text, timestamp
from providers.finnews_press import SOLICITATION, us_listings

BSE_DIRECTORY = "https://assets.upstox.com/market-quote/instruments/exchange/BSE.json.gz"
DIRECTORY_LOCK = Lock()
HEADLINE_TIP = re.compile(r"\bstocks to (?:buy|sell)\b|\b\d+\s+(?:stocks|shares) to watch\b", re.I)
TOKEN = re.compile(r"[A-Za-z0-9]+")
EXPLICIT_SYMBOL = re.compile(r"\b(NYSE|NASDAQ|NSE|BSE)\s*:\s*([A-Z0-9][A-Z0-9&.-]*)", re.I)
COMMON_WORDS = {
    "bank", "capital", "company", "energy", "finance", "financial", "global", "group", "holdings", "india",
    "dow", "international", "investors", "markets", "media", "nasdaq", "power", "target", "technology", "united", "world",
}
INDIA_ALIASES = {
    "BHARTIARTL": ("Bharti Airtel", "Airtel"), "HDFCBANK": ("HDFC Bank",), "ICICIBANK": ("ICICI Bank",),
    "INFY": ("Infosys",), "LT": ("Larsen and Toubro", "L&T"), "RELIANCE": ("Reliance Industries", "Reliance"),
    "SBIN": ("State Bank of India", "SBI"), "TATAMOTORS": ("Tata Motors",), "TCS": ("TCS",),
    "WIPRO": ("Wipro",), "GROWW": ("Groww",), "TMPV": ("Tata Motors Passenger Vehicles",),
    "DIXON": ("Dixon Tech",), "JKCEMENT": ("JK Cement",),
}
US_ALIASES = {
    "AMZN": ("Amazon",), "AAPL": ("Apple",), "MSFT": ("Microsoft",), "NVDA": ("Nvidia",),
    "META": ("Meta", "Facebook"), "TSLA": ("Tesla",), "AMD": ("AMD",), "AAL": ("American Airlines",),
    "SBUX": ("Starbucks",), "JPM": ("JPMorgan", "JPMorgan Chase"), "JNJ": ("Johnson and Johnson", "J&J"),
    "BRK.B": ("Berkshire Hathaway",), "BABA": ("Alibaba",), "WMT": ("Walmart",),
    "UNH": ("UnitedHealth",), "AVGO": ("Broadcom",), "MU": ("Micron", "Micron Technology"),
    "LLY": ("Eli Lilly",), "NFLX": ("Netflix",), "DIS": ("Disney", "Walt Disney"),
}


@dataclass(frozen=True)
class Feed:
    name: str
    url: str
    domain: str


INDIA_FEEDS = (
    Feed("Mint Markets", "https://www.livemint.com/rss/markets", "livemint.com"),
    Feed("Business Standard Markets", "https://www.business-standard.com/rss/markets-106.rss", "business-standard.com"),
    Feed("Economic Times Stocks", "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms", "economictimes.indiatimes.com"),
    Feed("Moneycontrol Hindi Markets", "https://hindi.moneycontrol.com/news/rss/feeds/markets.xml", "hindi.moneycontrol.com"),
)
US_FEEDS = (
    Feed("CNBC Business", "https://www.cnbc.com/id/10001147/device/rss/rss.html", "cnbc.com"),
    Feed("CNBC Technology", "https://www.cnbc.com/id/19854910/device/rss/rss.html", "cnbc.com"),
    Feed("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories", "marketwatch.com"),
    Feed("Bloomberg Markets", "https://feeds.bloomberg.com/markets/news.rss", "bloomberg.com"),
    Feed("Bloomberg Technology", "https://feeds.bloomberg.com/technology/news.rss", "bloomberg.com"),
)


def bse_listing_rows(body: bytes):
    with GzipFile(fileobj=BytesIO(body)) as archive:
        limit = 24 * 1024 * 1024
        data = archive.read(limit + 1)
        if len(data) > limit:
            raise ValueError("BSE listing directory exceeds the response size limit")
    rows = json.loads(data)
    if not isinstance(rows, list):
        raise ValueError("BSE listing directory schema changed")
    for row in rows:
        if not isinstance(row, dict) or row.get("segment") != "BSE_EQ" or row.get("exchange") != "BSE":
            continue
        code = str(row.get("exchange_token", ""))
        name, ticker = row.get("name"), row.get("trading_symbol")
        if re.fullmatch(r"\d{6}", code) and name and ticker and str(row.get("isin", "")).startswith("INE"):
            yield ticker, Company(symbol=code, name=name)


@lru_cache(maxsize=8)
def market_directory(market: str, day: date):
    if market == "NSE":
        listed = [(company.symbol, company) for companies in nse_companies(day).values() for company in companies]
    elif market == "BSE":
        listed = list(bse_listing_rows(fetch_bytes(BSE_DIRECTORY)))
    else:
        listed = [(symbol, company) for symbol, (venue, company) in us_listings(day).items() if venue == market]
    if not listed:
        raise ValueError("Exchange listing directory returned no companies")
    return company_lookup(listed, market)


def alias_tokens(name: str) -> tuple[str, ...]:
    return tuple(company_key(name).split())


def company_lookup(listed, market):
    registry = defaultdict(dict)
    symbols = defaultdict(dict)
    custom = INDIA_ALIASES if market in {"NSE", "BSE"} else US_ALIASES
    for ticker, company in listed:
        symbols[ticker.upper()][company.symbol] = company
        symbols[company.symbol.upper()][company.symbol] = company
        for alias in (company.name, *custom.get(ticker.upper(), ())):
            tokens = alias_tokens(alias)
            if len(tokens) == 1 and tokens[0] in COMMON_WORDS:
                tokens = tuple(token.lower() for token in TOKEN.findall(alias))
            if tokens and (len(tokens) > 1 or (len(tokens[0]) >= 3 and tokens[0] not in COMMON_WORDS)):
                registry[tokens][company.symbol] = company
    return registry, symbols, max((len(alias) for alias in registry), default=0)


def match_headline(headline: str, market: str, directory):
    registry, symbols, width = directory
    matches = {}
    ambiguous = False
    mentions = list(EXPLICIT_SYMBOL.finditer(headline))
    for tag in mentions:
        candidates = symbols.get(tag[2].upper(), {}) if tag[1].upper() == market else {}
        if len(candidates) == 1:
            matches.update(candidates)
        ambiguous |= len(candidates) > 1
    if mentions:
        return tuple(matches.values()), ambiguous

    tokens = TOKEN.findall(headline.replace("&", " and "))
    lowered = tuple(token.lower() for token in tokens)
    index = 0
    while index < len(tokens):
        for length in range(min(width, len(tokens) - index), 0, -1):
            candidates = registry.get(lowered[index:index + length])
            if candidates and (length > 1 or tokens[index][0].isupper()):
                if len(candidates) == 1:
                    matches.update(candidates)
                else:
                    ambiguous = True
                index += length
                break
        else:
            index += 1
    return tuple(matches.values()), ambiguous


def rss_articles(body: bytes, feed: Feed, market: str, since: datetime, now: datetime, directory) -> NewsBatch:
    channel = parse_xml(body).find("channel")
    if channel is None:
        raise ValueError("Publisher RSS channel missing")
    articles = []
    newest = None
    unresolved = invalid = 0
    for item in channel.findall("item"):
        try:
            headline = plain_text(item.findtext("title", ""))
            when = timestamp(item.findtext("pubDate", ""))
            url = canonical_url(item.findtext("link", ""))
        except (ValueError, TypeError):
            invalid += 1
            continue
        host = urlsplit(url).hostname or ""
        if (not headline or when > now + timedelta(minutes=10)
                or not (host == feed.domain or host.endswith("." + feed.domain))):
            invalid += 1
            continue
        newest = max(newest or when, when)
        if when < since or HEADLINE_TIP.search(headline) or SOLICITATION.search(headline):
            continue
        companies, ambiguous = match_headline(headline, market, directory)
        unresolved += ambiguous
        if companies:
            articles.append(Article(
                article_id=item.findtext("guid") or url, headline=headline[:350], source=feed.name, url=url,
                published_at=when, ingested_at=now, companies=companies,
            ))
        # RSS descriptions and article bodies stay with the publisher.
    return NewsBatch(articles, newest, unresolved, invalid)


class RssPublisher:
    def __init__(self, feed: Feed):
        self.feed = feed
        self.lock = Lock()
        self.body: bytes | None = None
        self.fetched_at: datetime | None = None

    def fetch(self, market: str, since: datetime, now: datetime) -> NewsBatch:
        with self.lock:
            if self.body is None or now - self.fetched_at >= timedelta(seconds=60):
                self.body = fetch_bytes(self.feed.url)
                self.fetched_at = now
            body = self.body
        with DIRECTORY_LOCK:
            directory = market_directory(market, now.date())
        return rss_articles(body, self.feed, market, since, now, directory)
