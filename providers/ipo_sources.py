from datetime import date, datetime
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from modules.ipos import Application, IPO, Observation, PriceBand

NSE = "https://www.nseindia.in"
GURU = "https://www.ipoguru.in"


def clean(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value if value.casefold() not in {"", "-", "—", "na", "n/a", "null"} else None


def parsed_date(value) -> date | None:
    value = clean(value)
    if not value:
        return None
    for pattern in ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d %b, %Y", "%d %B %Y"):
        try:
            return datetime.strptime(value.split("T")[0].split(" 00:")[0], pattern).date()
        except ValueError:
            continue
    return None


def number(value) -> float | None:
    match = re.search(r"\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match[0]) if match and float(match[0]) > 0 else None


def crore(value) -> float | None:
    value = str(value).replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(crores?|cr\b|lakhs?|lacs?)", value, re.I)
    if not match:
        return None
    size = float(match[1])
    return round(size / 100 if match[2].lower().startswith("la") else size, 6) or None


def price_band(value) -> PriceBand | None:
    prices = re.findall(r"\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not 1 <= len(prices) <= 2:
        return None
    low, high = float(prices[0]), float(prices[-1])
    return PriceBand(min=low, max=high) if 0 < low <= high else None


def public_link(value) -> str | None:
    value = clean(value)
    if value:
        parsed = urlparse(value)
        if parsed.scheme == "https" and parsed.hostname:
            return value
    return None


def json_rows(response):
    payload = response.json()
    if not isinstance(payload, list) or any(not isinstance(row, dict) for row in payload):
        raise ValueError("Unexpected exchange response")
    return payload


def nse_calendar(response, source, mode):
    rows = json_rows(response)
    result = []
    for row in rows:
        company = clean(row.get("companyName") or row.get("company") or row.get("name"))
        if not company:
            continue
        start = parsed_date(row.get("issueStartDate") or row.get("ipoStartDate") or row.get("orderStartDate"))
        end = parsed_date(row.get("issueEndDate") or row.get("ipoEndDate") or row.get("orderEndDate"))
        board = clean(row.get("series") or row.get("securityType") or row.get("board") or row.get("platform"))
        ipo_type = {"sme": "SME", "emerge": "SME", "equity": "MAINBOARD"}.get((board or "").lower())
        ipo = IPO(
            company=company, symbol=clean(row.get("symbol")), exchanges=["NSE"], type=ipo_type,
            opening_date=start, closing_date=end,
            price_band=price_band(row.get("priceRange") or row.get("issuePrice")),
            lot_size=int(lot) if (lot := number(row.get("lotSize"))) else None,
            issue_size_cr=crore(row.get("issueSize")),
        )
        status = {"upcoming": "UPCOMING", "open": "OPEN", "past": None}[mode]
        result.append(Observation(ipo, source, 40 if mode == "past" else 50, status, start or end))
    if rows and not result:
        raise ValueError("Exchange calendar schema changed")
    return result


def bse_calendar(response, source, _mode):
    payload = response.json()
    rows = payload.get("Table") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Unexpected BSE calendar response")
    records = []
    for row in rows:
        name = clean(row.get("Scrip_Name"))
        if not name:
            continue
        start = parsed_date(row.get("Start_Dt"))
        end = parsed_date(row.get("End_Dt"))
        board = (clean(row.get("eXCHANGE_PLATFORM")) or "").lower()
        segment = {"sme": "SME", "mainboard": "MAINBOARD", "main board": "MAINBOARD"}.get(board)
        ipo = IPO(
            company=name, exchanges=["BSE"], type=segment, opening_date=start, closing_date=end,
            price_band=price_band(row.get("Price_Band")),
        )
        status = "UPCOMING" if row.get("Status") == "F" else None
        records.append(Observation(ipo, source, 50, status, start or end))
    if rows and not records:
        raise ValueError("BSE calendar schema changed")
    return records


def nse_offerdocs(response, source, segment):
    rows = json_rows(response)
    result = []
    for row in rows:
        company = clean(row.get("company"))
        if not company:
            continue
        filing = parsed_date(row.get("drhpDate") or row.get("drhpSubDate"))
        start = parsed_date(row.get("issue_open_date"))
        end = parsed_date(row.get("issue_close_date"))
        docs = {
            name: link for name, field in (
                ("drhp", "drhpAttach"), ("rhp", "rhpAttach"), ("prospectus", "fpAttach"),
                ("in_principle_approval", "ipo_inprincipal_xbrl_link"),
                ("listing", "ipo_inlisting_xbrl_link"),
            ) if (link := public_link(row.get(field)))
        }
        declared = str(row.get("drhpStatus") or "").strip().lower()
        if "listing" in docs:
            status = "LISTED"
        elif declared in {"withdrawn", "returned"}:
            status = declared.upper()
        elif declared == "approved" or "in_principle_approval" in docs:
            status = "APPROVED"
        elif declared == "under process" or filing or "drhp" in docs:
            status = "FILED"
        else:
            status = None
        if not (filing or start or end or status):
            continue
        ipo = IPO(
            company=company, exchanges=["NSE"], type=segment, symbol=clean(row.get("symbol")),
            isin=clean(row.get("isin")), filing_date=filing, opening_date=start, closing_date=end, documents=docs,
        )
        activity = max(
            (value for value in (filing, start, end, parsed_date(row.get("rhpDate")),
                                 parsed_date(row.get("fpDate"))) if value),
            default=None,
        )
        result.append(Observation(ipo, source, 30, status, activity))
    if rows and not result:
        raise ValueError("Exchange offer-document schema changed")
    return result


def html_tables(soup):
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if rows:
            headers = [c.get_text(" ", strip=True).lower() for c in rows[0].find_all(["td", "th"], recursive=False)]
            yield headers, [row.find_all(["td", "th"], recursive=False) for row in rows[1:]]


def guru_company(cell):
    anchor = cell.find("a", href=re.compile(r"/ipo/[^/]+"))
    if not anchor:
        return None, None, []
    name = re.sub(r"\s+(?:SME\s+)?IPO$", "", anchor.get_text(" ", strip=True), flags=re.I)
    # Exchange names are in the label after the issuer link. Issuer names can contain similar tokens.
    label = cell.get_text(" ", strip=True)[len(anchor.get_text(" ", strip=True)):].split("·")[0]
    exchanges = re.findall(r"\b(?:BSE|NSE)\b", label)
    link = public_link(anchor.get("href"))
    if link and urlparse(link).hostname != "www.ipoguru.in":
        link = None
    return name, link, sorted(set(exchanges))


def date_range(value):
    value = re.sub(r"(?<=\d)[,\s]+(?=\d{4}$)", " ", value.strip())
    parts = re.split(r"\s+(?:[–—-]|to)\s+", value, maxsplit=1)
    if len(parts) != 2 or not (end := parsed_date(parts[1])):
        return None, None
    start = parsed_date(parts[0]) or parsed_date(f"{parts[0]} {end.year}")
    if not start and parts[0].isdigit():
        start = parsed_date(f"{parts[0]} {end:%b %Y}")
    if start and start > end and not re.search(r"\d{4}", parts[0]):
        start = start.replace(year=start.year - 1)
    return start, end


def guru_schedule(response, source, segment):
    records = []
    recognized = False
    for columns, rows in html_tables(BeautifulSoup(response.text, "html.parser")):
        if not {"ipo", "dates", "price band", "lot size", "issue size", "subscribed"} <= set(columns):
            if not {"ipo", "listed on", "listing price"} <= set(columns):
                continue
        recognized = True
        for row in rows:
            if len(row) != len(columns):
                continue
            cells = dict(zip(columns, row))
            name, link, exchanges = guru_company(cells["ipo"])
            if not name or not exchanges:
                continue
            fields = {key: value.get_text(" ", strip=True) for key, value in cells.items()}
            if "listed on" in fields:
                day = parsed_date(fields["listed on"])
                if day and number(fields["listing price"]):
                    records.append(Observation(
                        IPO(company=name, type=segment, exchanges=exchanges, listing_date=day),
                        source, 20, "LISTED", day,
                    ))
                continue
            start, end = date_range(fields["dates"])
            if not (start or end):
                continue
            band = price_band(fields["price band"])
            shares = re.match(r"([\d,]+)\s+shares\b", fields["lot size"], re.I)
            lot = int(shares[1].replace(",", "")) if shares else None
            total = number(fields["subscribed"]) if fields["subscribed"].lower().endswith("x") else None
            ipo = IPO(
                company=name, exchanges=exchanges, type=segment, opening_date=start, closing_date=end,
                price_band=band, lot_size=lot, issue_size_cr=crore(fields["issue size"]),
                subscription={"total": total} if total else None,
                documents={"issue_page": link} if link else {},
            )
            records.append(Observation(ipo, source, 20, evidence_date=start or end))
    if not recognized or not records:
        raise ValueError("Calendar table is missing or has no dated, exchange-attributed issues")
    return records


def guru_drafts(response, source, _mode):
    for columns, rows in html_tables(BeautifulSoup(response.text, "html.parser")):
        if columns != ["company", "issue size", "status", "drhp filed"]:
            continue
        result = []
        for row in rows:
            if len(row) != len(columns):
                continue
            name, link, exchanges = guru_company(row[0])
            filed = parsed_date(row[3].get_text(" ", strip=True))
            status = row[2].get_text(" ", strip=True).lower()
            if name and exchanges and filed and status == "drhp filed":
                ipo = IPO(
                    company=name, type="SME", exchanges=exchanges, filing_date=filed,
                    issue_size_cr=crore(row[1].get_text(" ", strip=True)),
                    documents={"issue_page": link} if link else {},
                )
                result.append(Observation(ipo, source, 10, "FILED", filed))
        if rows and not result:
            raise ValueError("Draft table has no exchange-attributed filings")
        return result
    raise ValueError("Draft filing table is missing")


def guru_detail(response, ipo):
    pairs = {}
    applications = []
    soup = BeautifulSoup(response.text, "html.parser")
    for headers, rows in html_tables(soup):
        values = [headers, *[[cell.get_text(" ", strip=True) for cell in row] for row in rows]]
        if any(len(row) == 2 and row[0].casefold() == "listing on" for row in values):
            pairs.update({row[0].casefold(): row[1] for row in values if len(row) == 2})
        if headers == ["application", "lots", "shares", "amount"]:
            for row in values[1:]:
                if len(row) == 4 and "(min)" in row[0].lower() and (qty := number(row[2])):
                    applications.append(Application(
                        category=row[0].split("(")[0].strip(), minimum_quantity=int(qty),
                        minimum_investment=number(row[3]),
                    ))
    exchanges = set(re.findall(r"\b(?:BSE|NSE)\b", pairs.get("listing on", "").upper()))
    if not exchanges.intersection(ipo.exchanges):
        raise ValueError("Issue page did not confirm the exchange")
    retail = next((a for a in applications if a.category.lower() in {"retail", "individual"}), None)
    documents = dict(ipo.documents)
    rhp = soup.find("a", string=re.compile(r"^\s*Open the RHP\s*$", re.I))
    if rhp and (link := public_link(rhp.get("href"))):
        documents.setdefault("rhp", link)

    allotment = soup.find("a", href=re.compile(r"^https://www\.ipoguru\.in/ipo-allotment/[\w-]+$"))
    if allotment:
        documents["allotment_status"] = allotment["href"]

    timeline = {}
    for entry in soup.find_all("li"):
        value = entry.get_text(" ", strip=True)
        match = re.fullmatch(r"(Allotment|Listing)\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})", value)
        if match and (day := parsed_date(match[2])):
            timeline.setdefault(match[1].lower(), day)

    return ipo.model_copy(update={
        "sector": ipo.sector or clean(pairs.get("sector")),
        "documents": documents,
        "allotment_date": ipo.allotment_date or timeline.get("allotment"),
        "listing_date": ipo.listing_date or timeline.get("listing"),
        "minimum_quantity": retail.minimum_quantity if retail else None,
        "minimum_investment": retail.minimum_investment if retail else None,
        "applications": applications or None,
        "fresh_issue_cr": crore(pairs.get("fresh issue")),
        "offer_for_sale_cr": crore(pairs.get("offer for sale")),
    })


def guru_allotment(response):
    main = BeautifulSoup(response.text, "html.parser").find("main")
    if not main or not main.find(string=re.compile(r"^\s*Allotment announced\s*$", re.I)):
        return None
    for paragraph in main.find_all("p"):
        match = re.search(
            r"\bIPO allotment was finalised on (\d{1,2} [A-Za-z]+ \d{4})\b",
            paragraph.get_text(" ", strip=True),
            re.I,
        )
        if match:
            return parsed_date(match[1])
    return None
