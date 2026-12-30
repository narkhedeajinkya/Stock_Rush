from datetime import datetime

from fastapi import FastAPI, HTTPException, Response

from api.finnews import finnews_lifespan, router as finnews_router
from config import MARKETS, US_MARKETS, load_massive_api_key
from helpers.trading_calendar import TradingCalendar

from main import market_movers
from models import CorporateAction, MarketResponse
from modules.corporate_actions import CorporateActionsError, US_CA_SCOPE, upcoming_actions
from modules.ipos import IPOResponse
from providers.corporate_actions import fetch_corporate_actions
from providers.ipos import upcoming_ipos
from providers.massive_corporate_actions import fetch_us_actions

app = FastAPI(title="Stock Rush", version="1.0.0", lifespan=finnews_lifespan)
app.include_router(finnews_router)
HTTP_STATUS = {
    "INVALID_MARKET": 400,
    "INVALID_DATE": 400,
    "FUTURE_DATE": 422,
    "MARKET_CLOSED": 404,
    "EOD_DATA_PENDING": 202,
    "DATA_UNAVAILABLE": 503,
}


@app.get("/api/v1/market-movers", response_model=MarketResponse, responses={
    202: {"model": MarketResponse},
    400: {"model": MarketResponse},
    404: {"model": MarketResponse},
    422: {"model": MarketResponse},
    503: {"model": MarketResponse},
})
def get_market_movers(market: str, date: str, response: Response) -> MarketResponse:
    result = market_movers(market, date)
    response.status_code = HTTP_STATUS.get(result.status, 200)
    return result


@app.get("/api/v1/corporate-actions", response_model=list[CorporateAction], responses={
    400: {"description": "Unsupported exchange"},
    502: {"description": "Exchange request or response failed"},
    503: {"description": "Source temporarily unavailable or incomplete"},
})
def get_corporate_actions(market: str, response: Response) -> list[CorporateAction]:
    market = market.strip().upper()
    if market not in MARKETS:
        raise HTTPException(400, f"Choose from {', '.join(MARKETS)} for corporate actions.")

    market_timezone = TradingCalendar(market).timezone
    now = datetime.now(market_timezone)
    try:
        if market in US_MARKETS:
            report = fetch_us_actions(market, load_massive_api_key(), now)
        else:
            report = fetch_corporate_actions(market, now.date())
        actions, ambiguous = upcoming_actions(report.records, now.date())
    except CorporateActionsError as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc

    warnings = list(report.warnings)
    if ambiguous:
        warnings.append("Some calendar changes could not be matched to a unique announcement.")
    if not actions and warnings:
        details = " ".join(warnings + report.diagnostics)
        raise HTTPException(503, f"No upcoming actions could be verified. {details}")
    response.headers["X-CA-Source"] = report.source
    response.headers["X-CA-Coverage"] = "partial" if warnings else "complete"
    response.headers["X-CA-Fetched-At"] = datetime.now(market_timezone).isoformat(timespec="seconds")
    if market in US_MARKETS:
        response.headers["X-CA-Scope"] = US_CA_SCOPE
    response.headers["Cache-Control"] = "no-store"
    if warnings:
        response.headers["X-CA-Warning"] = " ".join(warnings)
    if report.diagnostics:
        response.headers["X-CA-Diagnostics"] = " ".join(report.diagnostics)
    return actions


@app.get("/api/v1/ipos", response_model=IPOResponse, responses={
    400: {"model": IPOResponse},
    503: {"model": IPOResponse},
})
def get_ipos(response: Response, market: str = "") -> IPOResponse:
    result = upcoming_ipos(market)
    response.status_code = {"unsupported": 400, "unavailable": 503}.get(result.coverage, 200)
    response.headers["Cache-Control"] = "no-store"
    return result
