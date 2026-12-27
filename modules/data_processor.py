from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re

import pandas as pd

from models import Diagnostics, Issue
from modules.data_fetcher import FetchedData

EQUITY_ISIN = re.compile(r"INE[A-Z0-9]{4}01[A-Z0-9]{3}\Z")
NSE_EQUITY_SERIES = {"EQ", "BE", "BZ", "SM", "ST", "SZ", "E2"}
PRICES = {"current": "ClsPric", "reference": "PrvsClsgPric"}


def price(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0 or not -12 <= value.adjusted() <= 12:
        return None
    if value.as_tuple().exponent < -16:
        return None
    return value


@dataclass
class Instrument:
    instrument_id: str
    security_id: str
    symbol: str
    company: str | None
    current: Decimal | None
    reference: Decimal | None
    action: str
    listing_date: str
    yahoo_symbol: str
    flags: set[str] = field(default_factory=set)
    sources: dict[str, str] = field(default_factory=dict)

    def exclusion(self, reason: str) -> Issue:
        return Issue(instrument_id=self.instrument_id or None, symbol=self.symbol or None, reason=reason)


def security_rows(data: FetchedData) -> dict[tuple[str, str], dict[str, str]]:
    if data.metadata is None:
        return {}
    return {(row["isin"], row["instrument_id"]): row
            for row in data.metadata.frame.to_dict("records")}


def normalize(data: FetchedData, market: str, diagnostics: Diagnostics) -> list[Instrument]:
    master = security_rows(data)
    eligible = []
    for row in data.archive.frame.to_dict("records"):
        isin = row["ISIN"].strip().upper()
        instrument_id = row["FinInstrmId"].strip()
        meta = master.get((isin, instrument_id), {})
        kind = meta.get("instrument_type", "").upper()
        series = row["SctySrs"].strip().upper()
        is_equity = kind in {"EQUITY", "SME_EQUITY"} if kind else bool(
            EQUITY_ISIN.fullmatch(isin) and (market == "BSE" or series in NSE_EQUITY_SERIES)
        )
        if not is_equity:
            if not isin and (market == "BSE" or series in NSE_EQUITY_SERIES):
                diagnostics.exclusions.append(Issue(instrument_id=instrument_id or None,
                    symbol=row["TckrSymb"].strip() or None, reason="missing_isin"))
            else:
                diagnostics.filtered_rows += 1
            continue

        values = {key: price(row[column]) for key, column in PRICES.items()}
        instrument = Instrument(
            instrument_id=instrument_id,
            security_id=isin,
            symbol=meta.get("symbol") or row["TckrSymb"].strip() or (
                instrument_id if market == "BSE" else ""
            ),
            company=meta.get("company") or row.get("FinInstrmNm", "").strip() or None,
            current=values["current"],
            reference=values["reference"],
            action=meta.get("action", "").upper(),
            listing_date=meta.get("listing_date", ""),
            yahoo_symbol=meta.get("yahoo_symbol", ""),
            sources={key: data.archive.source for key, value in values.items() if value is not None},
        )
        if not instrument.instrument_id or not instrument.symbol:
            diagnostics.exclusions.append(instrument.exclusion("missing_instrument_identity"))
            continue
        official_reference = price(meta.get("reference_close", ""))
        if official_reference is not None:
            instrument.reference = official_reference
            instrument.sources["reference"] = data.metadata.source
            instrument.flags.add("security_master_reference")
        if not instrument.company:
            instrument.flags.add("missing_company_name")
        eligible.append(instrument)
    return deduplicate(eligible, diagnostics)


def deduplicate(rows: list[Instrument], diagnostics: Diagnostics) -> list[Instrument]:
    by_security = {}
    by_id = {}
    for row in rows:
        by_security.setdefault(row.security_id, []).append(row)
        by_id.setdefault(row.instrument_id, set()).add(row.security_id)
    unique = []
    for group in by_security.values():
        first = group[0]
        diagnostics.duplicate_rows += len(group) - 1
        if any(len(by_id[row.instrument_id]) > 1 or row != first for row in group):
            diagnostics.exclusions.append(first.exclusion("conflicting_duplicate_instrument"))
        else:
            unique.append(first)
    return unique


def prior_closes(frame: pd.DataFrame) -> dict[tuple[str, str], Decimal]:
    values = {}
    for row in frame.to_dict("records"):
        key = (row["ISIN"].strip().upper(), row["FinInstrmId"].strip())
        close = price(row["ClsPric"])
        if key in values and values[key] != close:
            values[key] = None
        else:
            values[key] = close
    return {key: value for key, value in values.items() if value is not None}
