from dataclasses import dataclass
from datetime import date, datetime, timedelta
import re
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from config import MARKETS

IPO_MARKETS = MARKETS
IST = ZoneInfo("Asia/Kolkata")
StagedStatus = Literal["FILED", "APPROVED", "UPCOMING", "OPEN", "CLOSED", "ALLOTTED"]
IPO_STAGES = ("FILED", "APPROVED", "UPCOMING", "OPEN", "CLOSED", "ALLOTTED")
RECENT_DAYS = 14
FILING_DAYS = 365


class PriceBand(BaseModel):
    min: float
    max: float


class Application(BaseModel):
    category: str
    minimum_quantity: int
    minimum_investment: float | None = None


class IPO(BaseModel):
    company: str
    sector: str | None = None
    type: Literal["MAINBOARD", "SME"] | None = None
    exchanges: list[str]
    symbol: str | None = None
    isin: str | None = None
    filing_date: date | None = None
    announced_date: date | None = None
    opening_date: date | None = None
    closing_date: date | None = None
    allotment_date: date | None = None
    listing_date: date | None = None
    listing_date_estimated: bool | None = None
    listing_date_source: str | None = None
    price_band: PriceBand | None = None
    currency: str | None = "INR"
    final_offer_price: float | None = None
    issue_size: float | None = None
    max_shares_offered: int | None = None
    security_type: str | None = None
    lot_size: int | None = None
    minimum_quantity: int | None = None
    minimum_investment: float | None = None
    applications: list[Application] | None = None
    issue_size_cr: float | None = None
    fresh_issue_cr: float | None = None
    offer_for_sale_cr: float | None = None
    subscription: dict[str, float] | None = None
    documents: dict[str, str] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class Observation:
    ipo: IPO
    source: str
    priority: int
    status: str | None = None
    evidence_date: date | None = None


class IPOSource(BaseModel):
    name: str
    url: str
    fetched_at: datetime
    status: Literal["ok", "unavailable"]
    records: int = 0
    detail: str | None = None


class IPOResponse(BaseModel):
    market: str
    total_ipos: int = 0
    coverage: Literal["partial", "unavailable", "unsupported"]
    warnings: list[str] = Field(default_factory=list)
    sources: list[IPOSource] = Field(default_factory=list)
    fetched_at: datetime
    ipos: dict[StagedStatus, list[IPO]] = Field(
        default_factory=lambda: {stage: [] for stage in IPO_STAGES}
    )


def issuer_key(company: str) -> str:
    name = re.sub(r"\s+(?:sme\s+)?ipo$", "", company.lower().strip())
    name = re.sub(r"\s+(?:limited|ltd)\.?$", "", name)
    return re.sub(r"[^a-z0-9]+", "", name)


def group_issues(observations: list[Observation], market: str, today: date):
    groups: dict[str, list[Observation]] = {}
    for observation in observations:
        if market in observation.ipo.exchanges:
            groups.setdefault(issuer_key(observation.ipo.company), []).append(observation)

    result = {stage: [] for stage in IPO_STAGES}
    conflicts = 0
    histories = []
    for group in groups.values():
        segments = {o.ipo.type for o in group if o.ipo.type}
        if len(segments) > 1:
            histories.extend([o for o in group if o.ipo.type == segment] for segment in segments)
            conflicts += 1
        else:
            histories.append(group)

    for history in histories:
        # A newer prospectus can represent a refiled issue after a withdrawal.
        filings = [o.ipo.filing_date for o in history if o.ipo.filing_date]
        newest_filing = max(filings, default=date.min)
        cutoff = newest_filing - timedelta(days=1) if filings else date.min
        history = [o for o in history if not o.evidence_date or o.evidence_date >= cutoff]
        if not history:
            continue
        # Keep explicit terminal evidence for this issue, independent of optional dates.
        official_terminals = {"LISTED", "WITHDRAWN", "RETURNED"}
        newest_open = max((o.ipo.opening_date for o in history if o.ipo.opening_date), default=date.min)
        if any(
            o.status in official_terminals and (not o.evidence_date or o.evidence_date >= newest_open)
            for o in history
        ):
            continue
        history = [o for o in history if o.status not in official_terminals]
        if not history:
            continue
        history.sort(key=lambda o: (o.priority, o.evidence_date or date.min), reverse=True)
        fields = {}
        documents = {}
        issue_conflicts = set()
        for observation in history:
            for name, value in observation.ipo.model_dump(exclude_none=True).items():
                if name in {"exchanges", "documents", "sources"}:
                    continue
                if name in {"opening_date", "closing_date", "price_band"} and name in fields and fields[name] != value:
                    issue_conflicts.add(name)
                fields.setdefault(name, value)
            for name, value in observation.ipo.documents.items():
                documents.setdefault(name, value)
        ipo = IPO(
            **fields,
            exchanges=sorted({x for o in history for x in o.ipo.exchanges}),
            sources=list(dict.fromkeys(o.source for o in history)),
            documents=documents,
        )
        if ipo.opening_date and ipo.closing_date and ipo.closing_date < ipo.opening_date:
            issue_conflicts.add("closing_date")
            ipo.closing_date = None
        if ipo.minimum_quantity and ipo.price_band:
            ipo.minimum_investment = round(ipo.minimum_quantity * ipo.price_band.max, 2)
        for application in ipo.applications or ():
            if application.minimum_investment is None and ipo.price_band:
                application.minimum_investment = round(application.minimum_quantity * ipo.price_band.max, 2)

        statuses = {o.status for o in history}
        if "ALLOTTED" in statuses:
            stage = "ALLOTTED"
        elif ipo.closing_date and ipo.closing_date < today:
            stage = "CLOSED" if ipo.closing_date >= today - timedelta(days=RECENT_DAYS) else None
        elif ipo.opening_date and ipo.opening_date > today:
            stage = "UPCOMING"
        elif ipo.opening_date and ipo.closing_date:
            stage = "OPEN"
        elif "OPEN" in statuses:
            stage = "OPEN"
        elif "UPCOMING" in statuses:
            stage = "UPCOMING"
        elif ipo.filing_date and ipo.filing_date < today - timedelta(days=FILING_DAYS):
            stage = None
        elif "APPROVED" in statuses:
            stage = "APPROVED"
        elif "FILED" in statuses:
            stage = "FILED"
        else:
            stage = None
        if stage:
            result[stage].append(ipo)
            conflicts += len(issue_conflicts)
    for stage in result:
        result[stage].sort(key=lambda ipo: (
            ipo.opening_date or date.max,
            -(ipo.filing_date or date.min).toordinal(),
            ipo.company.casefold(),
        ))
    return result, conflicts
