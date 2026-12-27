from dataclasses import dataclass
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Status = Literal[
    "SUCCESS", "PARTIAL_SUCCESS", "INVALID_MARKET", "INVALID_DATE",
    "FUTURE_DATE", "MARKET_CLOSED", "EOD_DATA_PENDING", "DATA_UNAVAILABLE",
]


@dataclass(frozen=True)
class SessionRequest:
    market: str
    day: date
    previous_day: date


class CorporateAction(BaseModel):
    stock: str
    company_name: str
    CA: str
    date: date | None


class MarketRequest(BaseModel):
    market: str
    date: str


class Mover(BaseModel):
    company: str | None
    symbol: str
    change: float


class Summary(BaseModel):
    total_stocks_analyzed: int = 0
    total_gainers_above_threshold: int = 0
    total_losers_above_threshold: int = 0
    total_stocks_excluded: int = 0


class Issue(BaseModel):
    instrument_id: str | None = None
    symbol: str | None = None
    reason: str


class DailyBarCoverage(BaseModel):
    active_listings: int
    no_current_session_bar: int
    no_previous_session_bar: int = 0


class Diagnostics(BaseModel):
    daily_bar_coverage: DailyBarCoverage | None = None
    filtered_rows: int = 0
    duplicate_rows: int = 0
    exclusions: list[Issue] = Field(default_factory=list)
    quality_flags: dict[str, int] = Field(default_factory=dict)
    price_sources: dict[str, dict[str, str]] = Field(default_factory=dict)


class MarketResponse(BaseModel):
    market: str
    date: str
    previous_trading_date: str | None = None
    status: Status
    Gainers: dict[str, list[Mover]]
    Losers: dict[str, list[Mover]]
    summary: Summary = Field(default_factory=Summary)
    warnings: list[str] = Field(default_factory=list)
    sources: dict[str, str] = Field(default_factory=dict)
    diagnostics: Diagnostics = Field(default_factory=Diagnostics)


class MarketDataError(Exception):
    def __init__(self, status: Status, message: str):
        super().__init__(message)
        self.status = status
