from datetime import timedelta
from decimal import Decimal

from models import SessionRequest

VENUES = {"NSE": ("NS", {"NSI", "NSE"}), "BSE": ("BO", {"BSE", "BOM"})}


def recover_pair(symbol: str, request: SessionRequest) -> tuple[Decimal, Decimal] | None:
    """Use an explicitly mapped ticker and verify the venue, currency, and dated closes."""
    import yfinance as yf

    suffix, exchanges = VENUES[request.market]
    if not symbol.upper().endswith(f".{suffix}"):
        return None
    from curl_cffi.requests.exceptions import RequestException
    from yfinance.exceptions import YFException

    ticker = yf.Ticker(symbol)
    try:
        history = ticker.history(
            start=request.previous_day.isoformat(),
            end=(request.day + timedelta(days=1)).isoformat(),
            auto_adjust=False, back_adjust=False, actions=True, raise_errors=True, timeout=8,
        )
    except (RequestException, YFException) as exc:
        raise RuntimeError("Yahoo Finance history could not be retrieved.") from exc
    if history.empty or history.index.tz is None:
        return None
    metadata = ticker.history_metadata
    if (
        str(metadata.get("symbol", "")).upper() != symbol.upper()
        or metadata.get("currency") != "INR"
        or metadata.get("exchangeName") not in exchanges
        or metadata.get("instrumentType") != "EQUITY"
        or metadata.get("exchangeTimezoneName") not in {"Asia/Kolkata", "Asia/Calcutta"}
    ):
        return None
    action_columns = ["Dividends", "Stock Splits"]
    if not set(action_columns + ["Close"]) <= set(history.columns):
        return None
    days = list(history.index.tz_convert("Asia/Kolkata").date)
    if days != [request.previous_day, request.day]:
        return None
    actions = history.loc[:, action_columns]
    if actions.isna().any().any() or actions.ne(0).any().any():
        return None
    prior, current = (Decimal(str(value)) for value in history["Close"])
    if not all(value.is_finite() and value > 0 for value in (prior, current)):
        return None
    return prior, current
