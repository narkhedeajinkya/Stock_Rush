from datetime import datetime
from decimal import Decimal
from fractions import Fraction

import requests

from helpers.trading_calendar import ET
from models import MarketDataError
from modules.corporate_actions import (
    ActionPart, CorporateActionsError, PublishedAction, cash_per_share, parse_ex_date,
)
from providers.corporate_actions import ProviderReport, text
from providers.massive_provider import MassiveProvider, MassiveUnavailable, identity

DIVIDENDS_PATH = "/stocks/v1/dividends"
SPLITS_PATH = "/stocks/v1/splits"


def positive_decimal(value: object) -> Decimal | None:
    if type(value) is int:
        value = Decimal(value)
    if isinstance(value, Decimal) and value.is_finite() and value > 0:
        return value
    return None


def dividend_part(row: dict) -> ActionPart:
    amount = positive_decimal(row.get("cash_amount"))
    currency = text(row, "currency").upper()
    terms = None
    if amount is not None and currency.isascii() and currency.isalpha() and len(currency) == 3:
        terms = cash_per_share(amount, "$" if currency == "USD" else f"{currency} ")
    return ActionPart("Dividend", text(row, "distribution_type"), terms)


def split_part(row: dict) -> ActionPart:
    kind = text(row, "adjustment_type")
    if kind not in {"forward_split", "reverse_split", "stock_dividend"}:
        raise CorporateActionsError(502, "Massive returned an unrecognized share-change type.")
    old = positive_decimal(row.get("split_from"))
    new = positive_decimal(row.get("split_to"))
    terms = None
    if kind == "stock_dividend":
        if old is not None and new is not None and new > old:
            ratio = (Fraction(new) - Fraction(old)) / Fraction(old)
            terms = f"{ratio.numerator}:{ratio.denominator}"
        return ActionPart("Bonus", kind, terms)
    if old is not None and new is not None:
        ratio = Fraction(old) / Fraction(new)
        terms = f"{ratio.numerator}:{ratio.denominator}"
    return ActionPart("Stock Split", kind, terms)


def fetch_us_actions(market: str, api_key: str | None, now: datetime) -> ProviderReport:
    if not api_key:
        raise CorporateActionsError(503, "Set MASSIVE_API_KEY in Stock Rush's .env file to load US corporate actions.")
    today = now.astimezone(ET).date()
    actions = []
    sources = (
        (DIVIDENDS_PATH, "ex_dividend_date", dividend_part),
        (SPLITS_PATH, "execution_date", split_part),
    )
    try:
        with requests.Session() as session:
            provider = MassiveProvider(api_key, session, now)
            listings = provider.listings(today, market)
            for path, date_field, normalize in sources:
                params = {f"{date_field}.gte": today.isoformat(), "sort": f"{date_field}.asc", "limit": 5000}
                for row in provider.reference_rows(path, params):
                    ticker = text(row, "ticker")
                    listing = listings.get(ticker)
                    if listing is None:
                        continue
                    ex_date = parse_ex_date(text(row, date_field))
                    if ex_date is None or ex_date < today:
                        continue
                    declared = parse_ex_date(text(row, "declaration_date"))
                    if declared is not None and declared > today:
                        continue
                    part = normalize(row)
                    source_id = text(row, "id")
                    actions.append(PublishedAction(
                        security_id=identity(listing) or ticker,
                        stock=ticker,
                        company=text(listing, "name") or ticker,
                        description=part.name,
                        ex_date=ex_date,
                        action_id=f"{path}:{source_id}" if source_id else "",
                        parts=(part,),
                    ))
    except MassiveUnavailable as exc:
        raise CorporateActionsError(503, str(exc)) from exc
    except MarketDataError as exc:
        raise CorporateActionsError(502, str(exc)) from exc

    return ProviderReport(actions, f"Massive US corporate actions ({market})")
