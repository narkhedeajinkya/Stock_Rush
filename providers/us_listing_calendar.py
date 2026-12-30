from collections import defaultdict
from datetime import date
import re

import requests
from bs4 import BeautifulSoup

from modules.ipos import IPO, IPOResponse, IPOSource
from providers.ipo_sources import html_tables, parsed_date

CALENDAR_NAME = "Is It Public IPO calendar"
CALENDAR_URL = "https://www.isitpublic.com/ipo-calendar/"
LISTING_EXCHANGES = {
    "NYSE": "NYSE",
    "NEW YORK STOCK EXCHANGE": "NYSE",
    "NASDAQ": "NASDAQ",
    "NASDAQ CAPITAL": "NASDAQ",
    "NASDAQ CAPITAL MARKET": "NASDAQ",
    "NASDAQ GLOBAL MARKET": "NASDAQ",
    "NASDAQ GLOBAL SELECT MARKET": "NASDAQ",
}


def issuer_name_key(company: str) -> str:
    name = re.sub(r"[^a-z0-9\s]", "", company.lower()).split()
    suffixes = {"inc", "incorporated", "corp", "corporation", "ltd", "limited", "llc", "plc"}
    while len(name) > 1 and name[-1] in suffixes:
        name.pop()
    return "".join(name)


def expected_dates(html: str, market: str, today: date) -> dict[tuple[str, str], set[date]]:
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.find("h2", string=re.compile(r"^\s*Expected IPOs\s*$", re.I))
    section = heading.find_parent("section") if heading else None
    if not section:
        raise ValueError("Expected IPOs section missing")
    required = {"expected date", "company", "ticker", "exchange"}
    for columns, rows in html_tables(section):
        if not required.issubset(columns):
            continue
        dates = defaultdict(set)
        for row in rows:
            if len(row) != len(columns):
                continue
            cells = {key: value.get_text(" ", strip=True) for key, value in zip(columns, row)}
            exchange = LISTING_EXCHANGES.get(cells["exchange"].upper())
            day = parsed_date(cells["expected date"])
            ticker = cells["ticker"].upper()
            company = issuer_name_key(cells["company"])
            if exchange == market and day and day >= today and ticker and company:
                dates[ticker, company].add(day)
        return dict(dates)
    if not section.find("table") and re.search(r"\bno\b[^.]*\b(?:ipo[s]?|scheduled|expected)\b", section.get_text(" ", strip=True), re.I):
        return {}
    raise ValueError("Expected IPOs table missing or changed")


def add_expected_dates(result: IPOResponse, offers: list[IPO]) -> None:
    if not any(ipo.listing_date is None for ipo in offers):
        return

    source = IPOSource(
        name=CALENDAR_NAME, url=CALENDAR_URL, status="unavailable", fetched_at=result.fetched_at,
    )
    result.sources.append(source)
    try:
        response = requests.get(CALENDAR_URL, timeout=(3, 7), headers={
            "User-Agent": "Mozilla/5.0 (compatible; StockRush/1.0)", "Accept": "text/html",
        })
        response.raise_for_status()
        dates = expected_dates(response.text, result.market, result.fetched_at.date())
    except requests.HTTPError as error:
        source.detail = f"HTTP {error.response.status_code}"
    except requests.RequestException:
        source.detail = "Network request failed"
    except ValueError as error:
        source.detail = str(error)
    else:
        source.status = "ok"
        source.records = len(dates)
        matched, conflicting = 0, 0
        for ipo in offers:
            if ipo.listing_date is not None:
                continue
            candidates = dates.get((ipo.symbol, issuer_name_key(ipo.company)), set())
            if len(candidates) == 1:
                ipo.listing_date = next(iter(candidates))
                ipo.listing_date_estimated = True
                ipo.listing_date_source = CALENDAR_NAME
                matched += 1
            elif candidates:
                conflicting += 1
        source.detail = f"Filled {matched} missing expected listing dates."
        if conflicting:
            result.warnings.append(f"The calendar gave conflicting expected listing dates for {conflicting} offers.")
        return

    result.warnings.append(f"{CALENDAR_NAME} unavailable ({source.detail}).")
