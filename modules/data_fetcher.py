from dataclasses import dataclass
from datetime import datetime

from config import Settings
from helpers.trading_calendar import IST
from models import MarketDataError, SessionRequest
from providers.base_provider import Archive, ArchiveError, ArchiveMissing, ExchangeProvider
from providers.bse_provider import BSEProvider
from providers.nse_provider import NSEProvider


@dataclass(frozen=True)
class FetchedData:
    archive: Archive
    metadata: Archive | None
    warnings: list[str]


def select_provider(market: str, settings: Settings) -> ExchangeProvider:
    if market == "NSE":
        return NSEProvider(settings.archive_dir, settings.nse_url, settings.nse_metadata_url)
    return BSEProvider(settings.archive_dir, settings.bse_url, settings.bse_metadata_url)


def fetch(provider: ExchangeProvider, request: SessionRequest, *, now: datetime) -> FetchedData:
    try:
        archive = provider.load(request.day)
    except ArchiveMissing as exc:
        status = "EOD_DATA_PENDING" if request.day == now.astimezone(IST).date() else "DATA_UNAVAILABLE"
        raise MarketDataError(status, str(exc)) from exc
    except ArchiveError as exc:
        raise MarketDataError("DATA_UNAVAILABLE", str(exc)) from exc

    warnings = []
    try:
        metadata = provider.load_metadata(request.day)
    except ArchiveError as exc:
        metadata = None
        warnings.append(str(exc))
    return FetchedData(archive, metadata, warnings)
