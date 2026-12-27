from config import BUCKETS
from models import Diagnostics, MarketResponse, Mover, SessionRequest, Status, Summary
from modules.input_validator import display_date
from modules.stock_classifier import empty_buckets


def generate(request: SessionRequest, gainers: dict, losers: dict, analyzed: int,
             diagnostics: Diagnostics, sources: dict[str, str],
             warnings: list[str]) -> MarketResponse:
    def sorted_movers(buckets: dict, direction: int) -> dict[str, list[Mover]]:
        return {
            bucket: [
                Mover(company=row["company"], symbol=row["symbol"], change=float(round(row["change"], 2)))
                for row in sorted(buckets[bucket],
                                  key=lambda item: (direction * item["change"], item["symbol"]))
            ]
            for bucket in BUCKETS
        }

    detailed_exclusions = len(diagnostics.exclusions)
    if detailed_exclusions:
        warnings.append(f"{detailed_exclusions} records lacked a verified instrument identity or comparable prices.")
    coverage = diagnostics.daily_bar_coverage
    exclusions = detailed_exclusions
    if coverage is not None:
        if coverage.no_current_session_bar:
            warnings.append(f"{coverage.no_current_session_bar} active listings had no daily bar for the selected session.")
        if coverage.no_previous_session_bar:
            exclusions += coverage.no_previous_session_bar
            warnings.append(f"{coverage.no_previous_session_bar} stocks with a current daily bar had no daily bar for the prior session.")
    missing_names = diagnostics.quality_flags.get("missing_company_name", 0)
    if missing_names:
        warnings.append(f"{missing_names} instruments have no company name in the available sources.")
    unverified_movers = diagnostics.quality_flags.get("mover_corporate_action_unverified", 0)
    if unverified_movers:
        warnings.append(f"{unverified_movers} movers use the reported prior close without dated corporate-action verification.")
    return MarketResponse(
        market=request.market, date=display_date(request.day),
        previous_trading_date=display_date(request.previous_day),
        status="PARTIAL_SUCCESS" if exclusions or missing_names or unverified_movers else "SUCCESS",
        Gainers=sorted_movers(gainers, -1), Losers=sorted_movers(losers, 1),
        summary=Summary(
            total_stocks_analyzed=analyzed,
            total_gainers_above_threshold=sum(map(len, gainers.values())),
            total_losers_above_threshold=sum(map(len, losers.values())),
            total_stocks_excluded=exclusions,
        ),
        warnings=warnings, sources=sources, diagnostics=diagnostics,
    )


def error_response(market: str, day: str, status: Status, message: str,
                   request: SessionRequest | None) -> MarketResponse:
    return MarketResponse(
        market=market.strip().upper(), date=display_date(request.day) if request else day.strip(),
        status=status, Gainers=empty_buckets(), Losers=empty_buckets(), warnings=[message],
        previous_trading_date=display_date(request.previous_day) if request else None,
    )
