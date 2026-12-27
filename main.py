import argparse
from datetime import datetime, timezone

from config import MARKETS, US_MARKETS, Settings
from helpers.data_recovery_engine import DataRecoveryEngine
from models import Diagnostics, MarketDataError, MarketRequest, MarketResponse
from modules.data_fetcher import fetch, select_provider
from modules.data_processor import normalize
from modules.input_validator import validate
from modules.response_generator import error_response, generate
from modules.return_calculator import calculate
from modules.stock_classifier import classify
from providers.massive_provider import load_us_session


def market_movers(market: str, date: str, *, settings: Settings | None = None,
                  now: datetime | None = None) -> MarketResponse:
    settings = settings or Settings()
    current_time = now or datetime.now(timezone.utc)
    request = None
    diagnostics = Diagnostics()
    recovery = None
    warnings = []
    try:
        request = validate(MarketRequest(market=market, date=date), now=current_time)
        if request.market in US_MARKETS:
            instruments, sources = load_us_session(request, settings.massive_api_key,
                                                   current_time, diagnostics)
        else:
            provider = select_provider(request.market, settings)
            data = fetch(provider, request, now=current_time)
            instruments = normalize(data, request.market, diagnostics)
            recovery = DataRecoveryEngine(provider, request,
                                          settings.yahoo_budget if settings.yahoo_enabled else 0)
            sources = {"bhavcopy": data.archive.source}
            if data.metadata is not None:
                sources["security_master"] = data.metadata.source
            warnings.extend(data.warnings)
    except MarketDataError as exc:
        return error_response(market, date, exc.status, str(exc), request)

    returns = calculate(instruments, request, recovery, diagnostics)
    gainers, losers = classify(returns)
    if recovery is not None:
        sources.update(recovery.sources)
        warnings.extend(recovery.warnings)
    return generate(request, gainers, losers, len(returns), diagnostics, sources, warnings)


def cli() -> int:
    parser = argparse.ArgumentParser(description="Analyze daily market movers.")
    parser.add_argument("market", help=", ".join(MARKETS))
    parser.add_argument("date", help="YYYY-MM-DD or DD-MMM-YYYY")
    args = parser.parse_args()
    result = market_movers(args.market, args.date)
    print(result.model_dump_json(indent=2))
    return 0 if result.status in {"SUCCESS", "PARTIAL_SUCCESS"} else 1


if __name__ == "__main__":
    raise SystemExit(cli())
