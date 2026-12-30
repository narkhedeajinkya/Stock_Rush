from datetime import datetime, timedelta, timezone
from hashlib import sha256
import re
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

PRIORITIES = ("INFORMATIONAL", "LOW", "MEDIUM", "HIGH", "CRITICAL")
CATEGORIES = {
    "FINANCIAL_DISTRESS": (95, r"\binsolvenc|bankrupt|debt default|credit rating downgrade|receivership"),
    "LEGAL": (85, r"\bfraud\b|lawsuit|litigation|penalty|settlement of claims|court order"),
    "REGULATORY": (82, r"export control|export restriction|regulatory investigation|regulatory approval|delisting|government restriction|regulatory action"),
    "GEOPOLITICAL": (80, r"\bsanctions\b|\btariffs?\b|trade dispute|trade restriction"),
    "EARNINGS": (78, r"financial results|quarterly results|earnings|results of operations|profit warning|guidance"),
    "CORPORATE_EVENT": (82, r"\bmerger\b|acquisition|demerger|restructuring|completion of acquisition"),
    "MANAGEMENT": (70, r"\b(ceo|cfo)\b|chief executive|chief financial|departure of directors|director.{0,24}resign|key managerial"),
    "SHAREHOLDING": (62, r"insider trading|shareholding|bulk deal|block deal|promoter stake|beneficial ownership"),
    "CORPORATE_ACTION": (65, r"dividend|bonus issue|buyback|stock split|rights issue|rights offering"),
    "BUSINESS_DEVELOPMENT": (72, r"order win|award of order|bags? .{0,50}\borders?\b|pact with|partnership|product launch|capacity expansion|material definitive agreement|contract award"),
    "INDUSTRY": (62, r"supply shortage|commodity price|sector policy"),
    "MARKET_MOVEMENT": (55, r"share price|lower circuit|upper circuit|stock (?:jumps|falls|spikes|slides)|shares (?:jump|fall|rise|slide)"),
}
POSITIVE = re.compile(r"\b(?:raises? guidance|raises? outlook|beats? estimates|record profit|contract award|wins? (?:a |the )?contract)\b", re.I)
NEGATIVE = re.compile(r"\b(?:cuts? guidance|cuts? outlook|misses? estimates|profit warning|bankruptcy|insolvency|debt default|credit rating downgrade)\b", re.I)
DEVELOPING = re.compile(r"\b(?:rumou?rs?|unconfirmed|allegations?|propos(?:ed|al)|under consideration|subject to approval)\b", re.I)
CORRECTED = re.compile(r"\b(?:corrigendum|correction|clarification|amended|revis(?:ed|ion)|withdrawn|withdrawal|cancel(?:led|lation))\b", re.I)
WITHDRAWN = re.compile(r"\b(?:withdrawn|withdrawal|cancel(?:led|lation))\b", re.I)
COMPLETED = re.compile(r"\b(?:completion of (?:the )?(?:merger|acquisition|sale|buyback)|(?:merger|acquisition|buyback) completed)\b", re.I)


class Company(BaseModel, frozen=True):
    symbol: str
    name: str


class Article(BaseModel, frozen=True):
    article_id: str
    source: str
    url: str
    headline: str
    summary: str | None = None
    published_at: datetime
    ingested_at: datetime
    companies: tuple[Company, ...]
    mentioned_companies: tuple[Company, ...] = ()
    official: bool = False


class RelatedCompany(BaseModel):
    symbol: str
    relationship: str
    sentiment: str = "UNCERTAIN"
    rationale: str


class Evidence(BaseModel):
    source: str
    source_url: str
    published_at: datetime


class Update(BaseModel):
    updated_at: datetime
    headline: str
    source_url: str
    event_status: str


class Alert(BaseModel):
    alert_id: str
    market: str
    symbol: str
    company_name: str
    headline: str
    category: str
    summary: str | None
    sentiment: str
    impact_score: float
    priority: str
    confidence_score: float
    verification_status: str
    event_status: str
    related_companies: list[RelatedCompany]
    source: str
    source_url: str
    published_at: datetime
    detected_at: datetime
    updated_at: datetime
    rationale: str
    missing_factors: list[str]
    evidence: list[Evidence]
    history: list[Update] = Field(default_factory=list)


class SourceHealth(BaseModel):
    source: str
    url: str
    status: Literal["OK", "DELAYED", "UNAVAILABLE"]
    checked_at: datetime
    last_success: datetime | None = None
    newest_article: datetime | None = None
    detail: str | None = None


class AlertPage(BaseModel):
    market: str
    alerts: list[Alert]
    total: int
    high_impact: int
    companies: int
    next_offset: int | None
    last_refresh: datetime | None
    monitoring: bool
    sources: list[SourceHealth]


class AlertEvent(BaseModel):
    cursor: int
    type: Literal["CREATED", "UPDATED", "CORRECTED"]
    alert: Alert


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("Expected a public HTTPS source URL")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in {"fbclid", "gclid"}]
    return urlunsplit(("https", parts.netloc.lower(), parts.path, urlencode(sorted(query)), ""))


def company_key(value: str) -> str:
    terms = re.findall(r"[a-z0-9]+", value.lower().replace("&", " and "))
    while len(terms) > 1 and terms[-1] in {"inc", "ltd", "limited", "corp", "corporation", "plc", "llc"}:
        terms.pop()
    return " ".join(terms)


def headline_key(value: str) -> str:
    value = CORRECTED.sub("", value)
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def priority_for(score: float, confirmed: bool) -> str:
    if score >= 90:
        return "CRITICAL" if confirmed else "HIGH"
    if score >= 75:
        return "HIGH"
    if score >= 50:
        return "MEDIUM"
    if score >= 25:
        return "LOW"
    return "INFORMATIONAL"


def assess(article: Article, company: Company, market: str, now: datetime) -> Alert:
    text = " ".join(filter(None, (article.headline, article.summary)))
    matched = next(((label, rating) for label, (rating, pattern) in CATEGORIES.items()
                    if re.search(pattern, text, re.I)), ("OTHER", 30))
    category, significance = matched
    positive, negative = bool(POSITIVE.search(text)), bool(NEGATIVE.search(text))
    sentiment = (
        "UNCERTAIN" if len(article.companies) != 1 or DEVELOPING.search(text)
        else "MIXED" if positive and negative
        else "POSITIVE" if positive else "NEGATIVE" if negative else "UNCERTAIN"
    )
    developing = bool(DEVELOPING.search(text))
    confirmed = article.official and not developing
    verification = "CONFIRMED" if confirmed else "DEVELOPING" if developing else "UNVERIFIED"
    if WITHDRAWN.search(text):
        event_status = "WITHDRAWN"
    elif CORRECTED.search(text):
        event_status = "CORRECTED"
    elif re.search(r"\brumou?rs?\b", text, re.I):
        event_status = "RUMORED"
    elif re.search(r"\bpropos(?:ed|al)\b", text, re.I):
        event_status = "PROPOSED"
    elif confirmed and COMPLETED.search(text):
        event_status = "COMPLETED"
    else:
        event_status = "DEVELOPING" if developing else "REPORTED"
    age = max(timedelta(), now - article.published_at)
    urgency = 100 if age <= timedelta(hours=6) else 65 if age <= timedelta(days=1) else 30
    evidence_score = 95 if article.official else 55
    # Exposure and event novelty require evidence beyond one disclosure.
    score = (0.30 * significance + 0.15 * urgency + 0.15 * evidence_score) / 0.60
    priority = priority_for(score, confirmed=False)
    peers = [
        RelatedCompany(symbol=other.symbol, relationship="CO_MENTIONED",
                       rationale="Also identified in the source. Company-specific effects remain uncertain.")
        for other in article.companies + article.mentioned_companies if other.symbol != company.symbol
    ]
    identifier = sha256(f"{market}\0{company.symbol}\0{article.url}".encode()).hexdigest()[:24]
    return Alert(
        alert_id=identifier, market=market, symbol=company.symbol, company_name=company.name,
        headline=article.headline, category=category, summary=article.summary, sentiment=sentiment,
        impact_score=round(score, 2), priority=priority,
        confidence_score=0.90 if confirmed else 0.65 if article.official else 0.50,
        verification_status=verification, event_status=event_status, related_companies=peers,
        source=article.source, source_url=article.url, published_at=article.published_at,
        detected_at=now, updated_at=now,
        rationale=f"Score uses {category.lower().replace('_', ' ')} significance, publication recency and source evidence. "
                  "Exposure and novelty are unassessed. Critical priority requires a complete verified assessment.",
        missing_factors=["COMPANY_EXPOSURE", "NOVELTY"],
        evidence=[Evidence(source=article.source, source_url=article.url, published_at=article.published_at)],
    )
