from datetime import date, datetime
from decimal import Decimal

import requests

from config import US_MARKETS, load_massive_api_key
from models import MarketDataError
from modules.ipos import IPO, IPOResponse, IPOSource, PriceBand
from providers.ipo_sources import clean, parsed_date
from providers.massive_provider import API_URL, MassiveProvider
from providers.us_listing_calendar import add_expected_dates

IPO_PATH = "/vX/reference/ipos"
SOURCE = "Massive US IPOs"


def positive_number(value):
    if type(value) is int:
        value = Decimal(value)
    if isinstance(value, Decimal) and value.is_finite() and value > 0:
        return value
    return None


def pending_ipo(row, market):
    if row.get("ipo_status") != "pending" or row.get("primary_exchange") != US_MARKETS[market]:
        return None
    company, ticker = clean(row.get("issuer_name")), clean(row.get("ticker"))
    if not company or not ticker:
        return None

    low = positive_number(row.get("lowest_offer_price"))
    high = positive_number(row.get("highest_offer_price"))
    band = PriceBand(min=low, max=high) if low and high and low <= high else None
    listing = parsed_date(row.get("listing_date"))
    currency = (clean(row.get("currency_code")) or "").upper()
    shares = positive_number(row.get("max_shares_offered"))
    return IPO(
        company=company,
        symbol=ticker.upper(),
        exchanges=[market],
        isin=clean(row.get("isin")),
        security_type=clean(row.get("security_description")) or clean(row.get("security_type")),
        announced_date=parsed_date(row.get("announced_date")),
        listing_date=listing,
        listing_date_estimated=True if listing else None,
        listing_date_source=SOURCE if listing else None,
        price_band=band,
        final_offer_price=positive_number(row.get("final_issue_price")),
        currency=currency if len(currency) == 3 and currency.isascii() and currency.isalpha() else None,
        issue_size=positive_number(row.get("total_offer_size")),
        max_shares_offered=int(shares) if shares and shares == int(shares) else None,
        sources=[SOURCE],
    )


def us_upcoming_ipos(market: str, now: datetime) -> IPOResponse:
    result = IPOResponse(
        market=market,
        coverage="unavailable",
        fetched_at=now,
        warnings=[
            "Coverage is limited to IPOs Massive marks as pending with an explicit NYSE or Nasdaq listing venue.",
            "Pending IPOs may have no listing date. Published listing dates are estimates and use U.S. Eastern Time.",
        ],
    )
    source = IPOSource(
        name=SOURCE, url=API_URL + IPO_PATH, status="unavailable", fetched_at=now,
    )
    result.sources.append(source)

    api_key = load_massive_api_key()
    if not api_key:
        source.detail = "Set MASSIVE_API_KEY in Stock Rush's .env file to load U.S. IPOs."
        result.warnings.insert(0, source.detail)
        return result

    by_ticker = {}
    skipped = 0
    try:
        with requests.Session() as session:
            provider = MassiveProvider(api_key, session, now)
            for row in provider.reference_rows(IPO_PATH, {"ipo_status": "pending", "limit": 1000}):
                if row.get("ipo_status") == "pending" and not clean(row.get("primary_exchange")):
                    skipped += 1
                if ipo := pending_ipo(row, market):
                    updated = parsed_date(row.get("last_updated"))
                    previous = by_ticker.get(ipo.symbol)
                    if previous is None or (updated and (previous[0] is None or updated > previous[0])):
                        by_ticker[ipo.symbol] = (updated, ipo)
    except MarketDataError as error:
        source.detail = str(error)
        result.warnings.insert(0, source.detail)
        if not by_ticker:
            return result
        result.warnings.append("The result includes the IPOs retrieved before the source stopped responding.")
    else:
        source.status = "ok"

    offers = [ipo for _, ipo in by_ticker.values()]
    add_expected_dates(result, offers)
    result.ipos["UPCOMING"] = sorted(
        offers,
        key=lambda ipo: (ipo.listing_date or date.max, -(ipo.announced_date or date.min).toordinal(), ipo.symbol),
    )
    result.total_ipos = len(result.ipos["UPCOMING"])
    source.records = result.total_ipos
    result.coverage = "partial"
    if skipped:
        result.warnings.append(f"Skipped {skipped} pending U.S. offers without a published exchange.")
    return result
