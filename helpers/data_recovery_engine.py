from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Callable

from models import SessionRequest
from modules.data_processor import Instrument, prior_closes
from providers.base_provider import ArchiveError, ExchangeProvider
from providers.yfinance_provider import recover_pair


def reference_problem(row: Instrument, request: SessionRequest) -> str | None:
    if row.listing_date:
        try:
            listed = date.fromisoformat(row.listing_date)
        except ValueError:
            return "invalid_listing_date"
        if listed > request.previous_day:
            return "new_listing_without_comparable_close"
    if row.action in {"NEW_LISTING", "RELISTING"}:
        return "new_listing_without_comparable_close"
    if row.action == "NON_COMPARABLE":
        return "non_comparable_corporate_action"
    if not row.action:
        row.flags.add("corporate_action_status_unverified")
    elif row.action not in {"NONE", "SPLIT_ADJUSTED"}:
        verified = "security_master_reference" in row.flags or row.action == "BHAVCOPY_REFERENCE_VERIFIED"
        if not verified or row.reference is None:
            return "corporate_action_reference_unavailable"
        row.flags.add("corporate_action_exchange_reference")
    return None


class DataRecoveryEngine:
    def __init__(self, provider: ExchangeProvider, request: SessionRequest,
                 yahoo_budget: int = 0,
                 yahoo_fetch: Callable = recover_pair):
        self.provider = provider
        self.request = request
        self.yahoo_budget = yahoo_budget
        self.yahoo_fetch = yahoo_fetch
        self.warnings: list[str] = []
        self.sources: dict[str, str] = {}
        self._previous: dict[tuple[str, str], Decimal] | None = None

    def _archive_close(self, row: Instrument) -> Decimal | None:
        if self._previous is None:
            try:
                archive = self.provider.load(self.request.previous_day)
                self.sources["previous_bhavcopy"] = archive.source
                self._previous = prior_closes(archive.frame)
            except ArchiveError as exc:
                self.warnings.append(f"Previous session recovery unavailable. {exc}")
                self._previous = {}
        return self._previous.get((row.security_id, row.instrument_id))

    def recover(self, row: Instrument) -> None:
        # An explicit date-specific NONE is required to mix two sources or sessions.
        if row.action != "NONE":
            if row.reference is None:
                row.flags.add("corporate_action_status_unverified")
            return
        if row.reference is None:
            prior = self._archive_close(row)
            if prior is not None:
                row.reference = prior
                row.sources["reference"] = self.sources["previous_bhavcopy"]
                row.flags.add("previous_archive_recovery")

        if (row.current is None) == (row.reference is None):
            return
        if self.yahoo_budget <= 0 or not row.yahoo_symbol:
            return
        self.yahoo_budget -= 1
        try:
            pair = self.yahoo_fetch(row.yahoo_symbol, self.request)
        except (ImportError, OSError, ValueError, RuntimeError, LookupError, InvalidOperation):
            self._record_yahoo_warning("Yahoo Finance recovery failed for one or more mapped instruments.")
            return
        if pair is None:
            return
        prior, current = pair
        anchor = row.current if row.reference is None else row.reference
        candidate_anchor = current if row.reference is None else prior
        # Yahoo closes can have floating-point noise. Half a paisa allows for it
        # while requiring the overlap to agree with the exchange price.
        if abs(anchor - candidate_anchor) > Decimal("0.005"):
            self._record_yahoo_warning("Yahoo Finance prices disagreed with an exchange reference.")
            return
        field = "reference" if row.reference is None else "current"
        setattr(row, field, prior if field == "reference" else current)
        row.sources[field] = f"Yahoo Finance / {row.yahoo_symbol}"
        row.flags.add("yahoo_recovery")

    def _record_yahoo_warning(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
