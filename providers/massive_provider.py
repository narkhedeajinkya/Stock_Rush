from collections.abc import Iterator
from datetime import date, datetime, time
from decimal import Decimal
from time import sleep
from urllib.parse import parse_qs, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from config import US_MARKETS
from helpers.trading_calendar import ET
from models import DailyBarCoverage, Diagnostics, MarketDataError, SessionRequest
from modules.data_processor import Instrument, price

API_URL = "https://api.massive.com"
TICKERS_PATH = "/v3/reference/tickers"
GROUPED_PATH = "/v2/aggs/grouped/locale/us/market/stocks"


class MassiveUnavailable(MarketDataError):
    def __init__(self, message: str):
        super().__init__("DATA_UNAVAILABLE", message)


class MassiveProvider:
    def __init__(self, api_key: str, session: requests.Session, now: datetime):
        self.session = session
        self.now = now.astimezone(ET)
        session.headers["Authorization"] = f"Bearer {api_key}"
        session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=1, backoff_factor=0.4, status_forcelist=(500, 502, 503, 504),
            allowed_methods={"GET"}, respect_retry_after_header=False,
        )))

    def _get(self, path: str, params: dict, *, session_day: date | None = None) -> dict:
        try:
            response = self.session.get(API_URL + path, params=params,
                                        timeout=(5, 12), allow_redirects=False)
            if response.status_code == 429:
                # Stock Basic accounts reset their five-request allowance each minute.
                retry_after = response.headers.get("Retry-After", "")
                wait = int(retry_after) if retry_after.isdecimal() else 60
                if wait <= 60:
                    sleep(max(1, wait))
                    response = self.session.get(API_URL + path, params=params,
                                                timeout=(5, 12), allow_redirects=False)
        except requests.RequestException as exc:
            raise MassiveUnavailable("The Massive US market data API could not be reached.") from exc

        if response.status_code == 401:
            raise MarketDataError("DATA_UNAVAILABLE", "Massive rejected the US market data API key.")
        if response.status_code == 429:
            raise MassiveUnavailable("Massive rate-limited the request. Try again in one minute.")
        if response.status_code == 403:
            detail = response.text.casefold()
            if session_day == self.now.date() and self.now.time() < time(20, 15) and "timeframe" in detail:
                raise MarketDataError("EOD_DATA_PENDING", "Massive has not released today's final US bars to this plan.")
            raise MarketDataError("DATA_UNAVAILABLE", "Massive denied access. Check the API key and plan's date coverage.")
        if response.status_code in {503, 504}:
            raise MassiveUnavailable(f"Massive returned HTTP {response.status_code}.")
        if response.status_code != 200:
            raise MarketDataError("DATA_UNAVAILABLE", f"Massive returned HTTP {response.status_code}.")
        try:
            payload = response.json(parse_float=Decimal)
        except ValueError as exc:
            raise MarketDataError("DATA_UNAVAILABLE", "Massive returned unreadable JSON.") from exc
        if not isinstance(payload, dict) or payload.get("status") != "OK":
            raise MarketDataError("DATA_UNAVAILABLE", "Massive did not return a completed market-data response.")
        return payload

    def closes(self, day: date) -> dict[str, Decimal | None]:
        response = self._get(f"{GROUPED_PATH}/{day}", {"adjusted": "true", "include_otc": "false"},
                             session_day=day)
        rows = response.get("results", [])
        if not rows:
            status = "EOD_DATA_PENDING" if day == self.now.date() else "DATA_UNAVAILABLE"
            raise MarketDataError(status, f"Massive returned no US daily bars for {day}.")
        if response.get("adjusted") is not True or not isinstance(rows, list):
            raise MarketDataError("DATA_UNAVAILABLE", "Massive did not return split-adjusted US daily bars.")

        closes = {}
        for row in rows:
            try:
                ticker = row["T"]
                timestamp = row["t"]
                trading_day = datetime.fromtimestamp(timestamp / 1000, ET).date()
                if not isinstance(ticker, str) or not ticker or trading_day != day:
                    raise ValueError("Ticker or date mismatch")
            except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
                raise MarketDataError("DATA_UNAVAILABLE", f"Massive returned a bar with an invalid ticker or date for {day}.") from exc
            close = price(str(row.get("c", "")))
            if ticker in closes and closes[ticker] != close:
                closes[ticker] = None
            else:
                closes[ticker] = close
        return closes

    def reference_rows(self, path: str, params: dict) -> Iterator[dict]:
        visited = set()
        for _ in range(20):
            response = self._get(path, params)
            entries = response.get("results", [])
            if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
                raise MarketDataError("DATA_UNAVAILABLE", "Massive returned an invalid reference data page.")
            yield from entries
            if not response.get("next_url"):
                return
            cursor = reference_cursor(response["next_url"], path)
            if cursor in visited or not entries:
                break
            visited.add(cursor)
            params = {"cursor": cursor}
        raise MarketDataError("DATA_UNAVAILABLE", "Massive reference data pagination did not finish.")

    def listings(self, day: date, market: str) -> dict[str, dict]:
        mic = US_MARKETS[market]
        params = {"market": "stocks", "exchange": mic, "type": "CS", "active": "true",
                  "date": day.isoformat(), "limit": 1000}
        listings = {}
        for entry in self.reference_rows(TICKERS_PATH, params):
            ticker = entry.get("ticker")
            if (not isinstance(ticker, str) or not ticker or entry.get("primary_exchange") != mic
                    or entry.get("type") != "CS" or entry.get("currency_name") != "usd"
                    or entry.get("active") is not True):
                continue
            if ticker in listings and listings[ticker] != entry:
                raise MarketDataError("DATA_UNAVAILABLE", f"Massive returned conflicting listings for {ticker}.")
            listings[ticker] = entry
        if not listings:
            raise MarketDataError("DATA_UNAVAILABLE", f"Massive returned no {market} common-stock listings for {day}.")
        return listings


def reference_cursor(next_url: str, path: str) -> str:
    try:
        link = urlsplit(next_url)
        values = parse_qs(link.query).get("cursor", [])
        if link.scheme == "https" and link.hostname in {"api.massive.com", "api.polygon.io"}:
            if link.path == path and len(values) == 1:
                return values[0]
    except (ValueError, AttributeError) as exc:
        raise MarketDataError("DATA_UNAVAILABLE", "Massive returned an invalid reference data continuation.") from exc
    raise MarketDataError("DATA_UNAVAILABLE", "Massive returned an invalid reference data continuation.")


def identity(listing: dict) -> str | None:
    # The symbol distinguishes share classes when only the issuer's CIK is available.
    figi = listing.get("share_class_figi") or listing.get("composite_figi")
    if figi:
        return figi
    cik = listing.get("cik")
    return f'{cik}/{listing["ticker"]}' if cik else None


def load_us_session(request: SessionRequest, api_key: str | None, now: datetime,
                    diagnostics: Diagnostics) -> tuple[list[Instrument], dict[str, str]]:
    if not api_key or not api_key.strip():
        raise MarketDataError("DATA_UNAVAILABLE", "Set MASSIVE_API_KEY in Stock Rush's .env file or process environment to load NYSE or NASDAQ.")
    with requests.Session() as session:
        provider = MassiveProvider(api_key.strip(), session, now)
        prices = provider.closes(request.day)
        previous_prices = provider.closes(request.previous_day)
        listings = provider.listings(request.day, request.market)
        previous_listings = provider.listings(request.previous_day, request.market)

    instruments = []
    diagnostics.filtered_rows = len(prices.keys() - listings.keys())
    coverage = DailyBarCoverage(
        active_listings=len(listings),
        no_current_session_bar=len(listings.keys() - prices.keys()),
    )
    diagnostics.daily_bar_coverage = coverage
    comparable = 0
    for ticker, listing in listings.items():
        if ticker not in prices:
            continue
        security_id = identity(listing)
        company = listing.get("name")
        row = Instrument(
            instrument_id=security_id or ticker, security_id=security_id or ticker, symbol=ticker,
            company=company if isinstance(company, str) and company.strip() else None,
            current=prices[ticker], reference=None, action="SPLIT_ADJUSTED",
            listing_date="", yahoo_symbol="",
        )
        if row.current is None:
            diagnostics.exclusions.append(row.exclusion("missing_current_close"))
            continue
        if ticker not in previous_listings:
            diagnostics.exclusions.append(row.exclusion("no_prior_session_listing_on_exchange"))
            continue
        if not security_id or security_id != identity(previous_listings[ticker]):
            diagnostics.exclusions.append(row.exclusion("listing_identity_unverified"))
            continue
        if ticker not in previous_prices:
            coverage.no_previous_session_bar += 1
            continue
        row.reference = previous_prices[ticker]
        if row.reference is not None:
            comparable += 1
        if not row.company:
            row.flags.add("missing_company_name")
        instruments.append(row)

    if not comparable:
        raise MarketDataError("DATA_UNAVAILABLE", f"No comparable {request.market} daily closes for {request.day}.")
    return instruments, {
        "daily_bars": f"Massive US Grouped Daily / {request.day} / split-adjusted",
        "previous_daily_bars": f"Massive US Grouped Daily / {request.previous_day} / split-adjusted",
        "security_master": f"Massive All Tickers / {US_MARKETS[request.market]} / {request.previous_day} and {request.day}",
    }
