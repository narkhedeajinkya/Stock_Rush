from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlparse

import httpx

from config import US_MARKETS
from helpers.trading_calendar import ET
from modules.ipos import FILING_DAYS, IPO_MARKETS, IST, RECENT_DAYS, IPOResponse, IPOSource, group_issues
from providers.ipo_sources import (
    GURU, NSE, bse_calendar, guru_allotment, guru_detail, guru_drafts, guru_schedule, nse_calendar, nse_offerdocs,
)
from providers.massive_ipos import us_upcoming_ipos
from providers.nse_sources import nse_source_urls

USER_AGENT = "Mozilla/5.0 (compatible; StockRush/1.0)"
NSE_CALENDAR = f"{NSE}/market-data/all-upcoming-issues-ipo"
NSE_FILINGS = f"{NSE}/companies-listing/corporate-filings-offer-documents"
NSE_SOURCES = (
    ("NSE upcoming IPOs", f"{NSE}/api/all-upcoming-issues?category=ipo", NSE_CALENDAR, nse_calendar, "upcoming"),
    ("NSE open IPOs", f"{NSE}/api/ipo-current-issue", NSE_CALENDAR, nse_calendar, "open"),
    ("NSE past IPOs", f"{NSE}/api/public-past-issues", NSE_CALENDAR, nse_calendar, "past"),
    ("NSE Mainboard filings", f"{NSE}/api/corporates/offerdocs?index=equities", NSE_FILINGS, nse_offerdocs, "MAINBOARD"),
    ("NSE SME filings", f"{NSE}/api/corporates/offerdocs?index=sme", NSE_FILINGS, nse_offerdocs, "SME"),
)
BSE_SOURCES = ((
    "BSE official IPO calendar",
    "https://api.bseindia.com/BseIndiaAPI/api/GetPublicIssue_par_updated/w?flag=1&status=&exchange=&ir_flag=IPO",
    "https://www.bseindia.com/",
    bse_calendar,
    None,
),)
SUPPLEMENTARY_SOURCES = (
    ("IPO Guru Mainboard calendar", f"{GURU}/mainboard-ipos", None, guru_schedule, "MAINBOARD"),
    ("IPO Guru SME calendar", f"{GURU}/sme-ipos", None, guru_schedule, "SME"),
    ("IPO Guru SME pipeline", f"{GURU}/upcoming-sme-ipo", None, guru_drafts, None),
)
DETAIL_LIMIT = 12
TRANSIENT_HTTP = {502, 503, 504}


def fetch(client, url, referer=None):
    headers = {"Referer": referer, "Accept": "application/json"} if referer else None
    for attempt in range(2):
        try:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as error:
            # Honor provider backoff rather than retrying an explicit rate-limit response immediately.
            if attempt or error.response.status_code not in TRANSIENT_HTTP or error.response.headers.get("Retry-After"):
                raise
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
            if attempt:
                raise


def fetch_source(client, spec, market, today):
    name, primary_url, referer, parse, mode = spec
    failures = []
    candidates = nse_source_urls(primary_url)
    for url in candidates:
        origin = urlparse(url).netloc
        page = referer.replace(urlparse(primary_url).netloc, origin, 1) if referer else None
        try:
            observed = parse(fetch(client, url, page), name, mode)
            if parse is guru_schedule:
                schedule_dates = [o.ipo.closing_date or o.ipo.listing_date for o in observed]
                latest = max((day for day in schedule_dates if day), default=None)
                if latest and latest < today - timedelta(days=30):
                    raise ValueError(f"Most recent calendar date was {latest.isoformat()}")
        except httpx.HTTPStatusError as error:
            detail = f"HTTP {error.response.status_code}"
            if error.response.status_code == 429:
                failures.append((origin, detail))
                break
        except httpx.RequestError:
            detail = "Network request failed"
        except ValueError as error:
            detail = str(error) if type(error) is ValueError else "Could not decode the response"
        else:
            records = [item for item in observed if market in item.ipo.exchanges]
            return records, IPOSource(
                name=name, url=url, status="ok", records=len(records), fetched_at=datetime.now(IST),
            )
        failures.append((origin, detail))

    detail = failures[0][1] if len(failures) == 1 else " ".join(f"{host}: {problem}." for host, problem in failures)
    return [], IPOSource(
        name=name, url=primary_url, status="unavailable", detail=detail, fetched_at=datetime.now(IST),
    )


def enrich_details(client, executor, groups, today, warnings):
    offers = [
        ipo for stage in ("UPCOMING", "OPEN", "CLOSED", "ALLOTTED") for ipo in groups[stage]
        if urlparse(ipo.documents.get("issue_page", "")).hostname == "www.ipoguru.in"
    ]

    def enrich(ipo):
        try:
            return guru_detail(fetch(client, ipo.documents["issue_page"]), ipo)
        except (httpx.HTTPError, ValueError):
            return None

    updates = {id(ipo): enriched for ipo, enriched in zip(
        offers, executor.map(enrich, offers[:DETAIL_LIMIT])
    ) if enriched}
    for records in groups.values():
        records[:] = [updates.get(id(ipo), ipo) for ipo in records]
    missing = len(offers) - len(updates)
    if missing:
        warnings.append(f"Additional application or issue terms were unavailable for {missing} offers.")

    def fetch_allotment(ipo):
        link = ipo.documents.get("allotment_status")
        if not link or (ipo.allotment_date and ipo.allotment_date > today):
            return None, False
        try:
            day = guru_allotment(fetch(client, link))
        except (httpx.HTTPError, ValueError):
            return None, True
        if day and ipo.closing_date <= day <= today:
            return ipo.model_copy(update={"allotment_date": day}), False
        return None, False

    closed = []
    unavailable = 0
    for ipo, (allotted, failed) in zip(groups["CLOSED"], executor.map(fetch_allotment, groups["CLOSED"])):
        unavailable += failed
        if allotted:
            groups["ALLOTTED"].append(allotted)
        else:
            closed.append(ipo)
    groups["CLOSED"] = closed
    if unavailable:
        warnings.append(f"Allotment status could not be verified for {unavailable} closed offers.")


def upcoming_ipos(market: str, *, now: datetime | None = None, transport=None) -> IPOResponse:
    market = market.strip().upper()
    timezone = ET if market in US_MARKETS else IST
    now = (now or datetime.now(timezone)).astimezone(timezone)
    if market in US_MARKETS:
        return us_upcoming_ipos(market, now)
    if market not in IPO_MARKETS:
        return IPOResponse(
            market=market, coverage="unsupported", fetched_at=now,
            warnings=[f"IPO coverage is available for {', '.join(IPO_MARKETS)}."],
        )

    exchange_sources = NSE_SOURCES if market == "NSE" else BSE_SOURCES
    specs = (*exchange_sources, *SUPPLEMENTARY_SOURCES)
    warnings = [
        f"Coverage is partial. The tracker looks back up to {FILING_DAYS} days for dated filings "
        f"and {RECENT_DAYS} days for unlisted closed offers.",
        "IPO bidding dates use India Standard Time. Intraday bidding times and independent SEBI review are not tracked.",
        "Published allotment and listing dates may be tentative.",
    ]
    if market == "BSE":
        warnings.append(
            "IPO Guru provides supplementary BSE records with published exchange labels. "
            "BSE Mainboard filings and approvals are not covered."
        )
    with httpx.Client(
        transport=transport, headers={"User-Agent": USER_AGENT}, timeout=httpx.Timeout(7, connect=4),
        follow_redirects=True,
    ) as client, ThreadPoolExecutor(max_workers=8) as executor:
        sources_and_records = list(executor.map(
            lambda spec: fetch_source(client, spec, market, now.date()), specs
        ))
        sources = [source for _, source in sources_and_records]
        for source in sources:
            if source.detail:
                warnings.append(f"{source.name} unavailable ({source.detail}).")
        if all(source.status == "unavailable" for source in sources):
            return IPOResponse(
                market=market, coverage="unavailable", fetched_at=now, sources=sources,
                warnings=["No usable IPO source responded.", *warnings],
            )
        observations = [item for records, _ in sources_and_records for item in records]
        groups, conflicts = group_issues(observations, market, now.date())
        if conflicts:
            warnings.append(f"{conflicts} discrepancies were found in issue type, schedule or price across source records.")
        enrich_details(client, executor, groups, now.date(), warnings)

    return IPOResponse(
        market=market, coverage="partial", warnings=warnings, sources=sources, fetched_at=now,
        total_ipos=sum(map(len, groups.values())), ipos=groups,
    )
