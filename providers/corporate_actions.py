import json
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from helpers.trading_calendar import IST
from modules.corporate_actions import (
    ACTION, CorporateActionsError, PublishedAction, parse_ex_date, positive_number,
)
from modules.data_processor import NSE_EQUITY_SERIES

NSE = "https://www.nseindia.in"
NSE_CALENDAR = f"{NSE}/api/corporates-corporateActions"
NSE_DISCLOSURES = f"{NSE}/api/corporate-announcements"
BSE = "https://www.bseindia.com"
BSE_CALENDAR = "https://api.bseindia.com/BseIndiaAPI/api/DefaultData/w"
BSE_RSS = f"{BSE}/data/XML/CorpActionFeed.aspx"
NSE_PAGE = f"{NSE}/companies-listing/corporate-filings-actions"
BSE_PAGE = f"{BSE}/corporates/corporate_act"
DISCLOSURE_DAYS = 30
RELEASE = re.compile(r"\b(?:declar(?:ed|es)|approv(?:ed|es)|recommend(?:ed|s))\b", re.IGNORECASE)
CONDITIONAL = re.compile(r"\b(?:if declared|if approved|to consider|not (?:declared|approved))\b",
                         re.IGNORECASE)
EX_DATE = re.compile(r"\bex[\s-]*date\s*(?:(?:is|of|as)\s+|[:=-]\s*)*(\d{1,2}-[A-Za-z]{3}-\d{4}|\d{4}-\d{2}-\d{2})",
                     re.IGNORECASE)
RSS_TITLE = re.compile(r"(.+?)\s+\((\d+)\)\s*[-–]\s*ex\s*date\s*:\s*(.*)$", re.IGNORECASE)


@dataclass
class ProviderReport:
    records: list[PublishedAction]
    source: str
    warnings: list[str] = field(default_factory=list)


def text(row: dict, *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, (str, int)) and str(value).strip() not in {"", "-", "--"}:
            return str(value).strip()
    return ""


def timestamp(value: str) -> datetime | None:
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        try:
            result = datetime.strptime(value, "%d-%b-%Y %H:%M:%S")
        except ValueError:
            return None
    return result.astimezone(IST).replace(tzinfo=None) if result.tzinfo else result


def calendar_row(market: str, row: dict) -> PublishedAction | None:
    if market == "NSE":
        series = text(row, "series")
        if series and series not in NSE_EQUITY_SERIES:
            return None
        symbol = code = text(row, "symbol", "stock")
        company = text(row, "comp", "company_name")
    else:
        segment = text(row, "segment", "Segment").casefold()
        if segment and segment not in {"0", "equity", "equities"}:
            return None
        code = text(row, "scrip_code", "scrip_cd", "security_code", "stock")
        symbol = text(row, "symbol", "scrip_id", "stock") or code
        company = text(row, "long_name", "company_name", "short_name")
    description = text(row, "subject", "Purpose", "purpose", "description", "CA")
    if not description:
        raise CorporateActionsError(502, f"{market} returned a corporate-action row without a description.")
    if ACTION.search(description) is None:
        return None
    if not symbol or not code or not company:
        raise CorporateActionsError(502, f"{market} returned a corporate action without a stock or company name.")
    return PublishedAction(
        security_id=code.upper(), stock=symbol.upper(), company=company, description=description,
        ex_date=parse_ex_date(text(row, "exDate", "Ex_date", "ex_date", "date")),
        face_value=positive_number(text(row, "faceVal", "face_value")),
        action_id=text(row, "action_id", "actionId"),
        supersedes_id=text(row, "supersedes_id"),
        updated_at=timestamp(text(row, "updated_at", "caBroadcastDate")),
        status=text(row, "status"),
    )


def nse_disclosure(row: dict) -> PublishedAction | None:
    category = text(row, "desc")
    description = text(row, "attchmntText")
    if (not ACTION.fullmatch(category) or not ACTION.search(description)
            or not RELEASE.search(description) or CONDITIONAL.search(description)):
        return None
    stock = text(row, "symbol").upper()
    company = text(row, "sm_name")
    published = timestamp(text(row, "an_dt", "sort_date"))
    if not stock or not company or not published:
        raise CorporateActionsError(502, "NSE returned an action filing without an issuer or publication date.")
    date_match = EX_DATE.search(description)
    return PublishedAction(
        security_id=stock, stock=stock, company=company, description=description,
        ex_date=parse_ex_date(date_match[1]) if date_match else None, updated_at=published,
        action_id=text(row, "seq_id"), supersedes_id=text(row, "supersedes_id"),
        status=text(row, "status"), disclosure=True,
    )


def download(session: requests.Session, url: str, params: dict, referer: str) -> bytes:
    try:
        with session.get(url, params=params, stream=True, allow_redirects=False, timeout=(5, 15),
                         headers={"Referer": referer, "Accept": "application/json, application/rss+xml, */*"}) as reply:
            if reply.status_code != 200:
                code = 503 if reply.status_code in {429, 503, 504} else 502
                raise CorporateActionsError(code, f"Corporate-actions source returned HTTP {reply.status_code}.")
            payload = bytearray()
            for chunk in reply.iter_content(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > 32 * 1024 * 1024:
                    raise CorporateActionsError(502, "Corporate-actions source returned an oversized response.")
            return bytes(payload)
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise CorporateActionsError(503, "Corporate-actions source did not respond in time.") from exc
    except requests.RequestException as exc:
        raise CorporateActionsError(502, "Corporate-actions source could not be read.") from exc


def page_url(url: str, href: str) -> str:
    try:
        target = urljoin(url, href)
        first, following = urlsplit(url), urlsplit(target)
        if (following.scheme == "https" and following.netloc == first.netloc
                and following.hostname and not following.username and not following.password):
            return target
    except (TypeError, ValueError):
        pass
    raise CorporateActionsError(502, "Corporate-actions source returned an invalid continuation.")


def json_rows(session: requests.Session, url: str, params: dict, referer: str) -> list[dict]:
    records: list[dict] = []
    visited = set()
    endpoint = page_url(url, url)
    query = params.copy()
    for page in range(1, 51):
        request_id = endpoint, tuple(query.items())
        if request_id in visited:
            break
        visited.add(request_id)
        try:
            payload = json.loads(download(session, endpoint, query, referer))
        except (ValueError, UnicodeError) as exc:
            raise CorporateActionsError(502, "Corporate-actions source returned unreadable JSON.") from exc
        if isinstance(payload, list):
            rows, next_url, count = payload, None, None
        elif isinstance(payload, dict):
            if payload.get("success") is False or payload.get("error") or payload.get("complete") is False:
                raise CorporateActionsError(502, "Corporate-actions source reported an incomplete response.")
            rows = payload.get("items", payload.get("Table"))
            next_url = payload.get("next_url")
            count = payload.get("total")
            summary = payload.get("Table1")
            if count is None and isinstance(summary, list) and summary and isinstance(summary[0], dict):
                count = summary[0].get("ROWCNT")
        else:
            rows, next_url, count = None, None, None
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise CorporateActionsError(502, "Corporate-actions source returned an unexpected response format.")
        records.extend(rows)
        if next_url:
            endpoint, query = page_url(endpoint, next_url), {}
        elif count is not None:
            if not str(count).isdigit():
                raise CorporateActionsError(502, "Corporate-actions source returned an invalid row count.")
            if len(records) >= int(count):
                return records
            if not rows:
                break
            query["pageno"] = page + 1
        else:
            return records
    raise CorporateActionsError(502, "Corporate-actions source did not complete pagination.")


def nse_report(session: requests.Session, today: date) -> ProviderReport:
    rows = []
    notes = [
        f"Pending NSE actions are limited to structured filings from the last {DISCLOSURE_DAYS} days."
    ]
    start = (today - timedelta(days=DISCLOSURE_DAYS - 1)).strftime("%d-%m-%Y")
    yesterday = (today - timedelta(days=1)).strftime("%d-%m-%Y")
    for index in ("equities", "sme"):
        for row in json_rows(session, NSE_CALENDAR, {"index": index}, NSE_PAGE):
            if action := calendar_row("NSE", row):
                rows.append(action)
        try:
            # Recent dated actions prevent an already-completed notice from reappearing as pending.
            recent = [action for row in json_rows(
                session, NSE_CALENDAR, {"index": index, "from_date": start, "to_date": yesterday}, NSE_PAGE)
                      if (action := calendar_row("NSE", row)) is not None]
            disclosures = [action for row in json_rows(
                session, NSE_DISCLOSURES, {"index": index, "from_date": start, "to_date": today.strftime("%d-%m-%Y")},
                f"{NSE}/companies-listing/corporate-filings-announcements")
                           if (action := nse_disclosure(row)) is not None]
        except CorporateActionsError:
            notes.append(f"NSE {index} pending-action filings could not be reconciled.")
        else:
            rows.extend(recent)
            rows.extend(disclosures)
    return ProviderReport(rows, "NSE calendar and disclosures", notes)


def bse_rss_rows(payload: bytes) -> list[PublishedAction]:
    if b"<!DOCTYPE" in payload.upper():
        raise CorporateActionsError(502, "BSE corporate-actions RSS returned an unsupported document.")
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as exc:
        raise CorporateActionsError(502, "BSE corporate-actions RSS could not be parsed.") from exc
    channel = root.find("channel")
    if channel is None or root.tag != "rss":
        raise CorporateActionsError(502, "BSE corporate-actions RSS returned an unexpected response.")
    records = []
    for item in channel.findall("item"):
        fields = (entry.partition(":") for entry in item.findtext("description", "").split("|"))
        details = {key.strip().casefold(): value.strip() for key, separator, value in fields if separator}
        if details.get("segment", "").casefold() != "equity":
            continue
        title = RSS_TITLE.fullmatch(item.findtext("title", "").strip())
        if title is None or "purpose" not in details:
            raise CorporateActionsError(502, "BSE returned an unreadable equity action in its RSS feed.")
        company, code, ex_date = title.groups()
        if action := calendar_row("BSE", {
            "company_name": company, "scrip_code": code, "ex_date": ex_date.replace(",", ""),
            "purpose": details["purpose"],
        }):
            records.append(action)
    return records


def bse_report(session: requests.Session) -> ProviderReport:
    try:
        entries = json_rows(session, BSE_CALENDAR, {
            "Fdate": "", "Purposecode": "", "TDate": "", "ddlcategorys": "E",
            "ddlindustrys": "", "segment": "0", "strSearch": "D",
        }, BSE_PAGE)
    except CorporateActionsError as error:
        rss = bse_rss_rows(download(session, BSE_RSS, {}, f"{BSE}/rss-feed"))
        return ProviderReport(rss, "BSE corporate actions RSS", [
            f"BSE calendar unavailable. {error} The public RSS feed covers recent updates only.",
            "BSE pending ex-date coverage is incomplete.",
        ])
    rows = [action for entry in entries if (action := calendar_row("BSE", entry)) is not None]
    return ProviderReport(rows, "BSE corporate actions calendar", [
        "BSE pending ex-date coverage is limited to entries published in the calendar."
    ])


def fetch_corporate_actions(market: str, today: date) -> ProviderReport:
    override = os.getenv(f"STOCK_RUSH_{market}_CA_URL")
    with requests.Session() as session:
        session.headers["User-Agent"] = "Mozilla/5.0 (compatible; StockRush/1.0)"
        session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=1, status_forcelist=(500, 502, 503, 504), allowed_methods={"GET"},
            backoff_factor=0.5, respect_retry_after_header=False,
        )))
        if override:
            entries = json_rows(session, override, {}, NSE_PAGE if market == "NSE" else BSE_PAGE)
            rows = [action for entry in entries if (action := calendar_row(market, entry)) is not None]
            return ProviderReport(rows, f"{market} configured corporate actions feed")
        if market == "NSE":
            return nse_report(session, today)
        return bse_report(session)
