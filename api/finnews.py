import asyncio
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated

from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from config import MARKETS, US_MARKETS
from helpers.trading_calendar import ET, IST
from modules.finnews import CATEGORIES, PRIORITIES, Alert, AlertPage
from modules.finnews_service import NewsMonitor
from providers.finnews import SOURCE_INFO

router = APIRouter()


class MarketInput(BaseModel):
    market: str = Field(min_length=1, max_length=20)


class MonitoringResponse(BaseModel):
    market: str
    status: str
    message: str


def market_name(market: str) -> str:
    market = market.strip().upper()
    if market not in MARKETS:
        raise HTTPException(400, f"Choose a market from {', '.join(MARKETS)}.")
    return market


@asynccontextmanager
async def finnews_lifespan(app: FastAPI):
    app.state.finnews = NewsMonitor()
    try:
        yield
    finally:
        await app.state.finnews.close()


@router.get("/api/v1/markets")
async def markets():
    return {"markets": [{"market": market, "source": SOURCE_INFO[market][0]} for market in MARKETS]}


@router.post("/api/v1/monitoring", response_model=MonitoringResponse, status_code=202)
async def start_monitoring(body: MarketInput, request: Request):
    market = market_name(body.market)
    created = request.app.state.finnews.start(market)
    return MonitoringResponse(market=market, status="RUNNING",
                              message="Market monitoring enabled" if created else "Market monitoring already running")


@router.get("/api/v1/health")
async def health():
    return {"status": "OK"}


@router.get("/api/v1/sources/health")
async def source_health(request: Request):
    markets_status = []
    for market, state in request.app.state.finnews.markets.items():
        reports = [report for report in (state.health, state.press_health) if report]
        statuses = {report.status for report in reports}
        status = "PARTIAL" if "UNAVAILABLE" in statuses and len(statuses) > 1 else (
            "UNAVAILABLE" if "UNAVAILABLE" in statuses else "OK" if "OK" in statuses
            else "DELAYED" if statuses else "NOT_CHECKED"
        )
        markets_status.append({"market": market, "status": status, "sources": reports})
    return {"markets": markets_status}


@router.get("/api/v1/alerts", response_model=AlertPage)
async def alerts(
    request: Request, market: str, limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=1000)] = 0,
    q: Annotated[str, Query(max_length=100)] = "",
    category: str | None = None, sentiment: str | None = None,
    priority: str | None = None, verification: str | None = None,
    from_date: date | None = None, to_date: date | None = None,
):
    market = market_name(market)
    filters = (
        (category, {*CATEGORIES, "OTHER"}),
        (sentiment, {"POSITIVE", "NEGATIVE", "NEUTRAL", "MIXED", "UNCERTAIN"}),
        (priority, set(PRIORITIES)),
        (verification, {"CONFIRMED", "DEVELOPING", "UNVERIFIED", "DISPUTED"}),
    )
    if any(value is not None and value not in choices for value, choices in filters):
        raise HTTPException(400, "Invalid alert filter.")
    if from_date and to_date and from_date > to_date:
        raise HTTPException(400, "Start date must be on or before end date.")

    state = request.app.state.finnews.markets[market]
    zone = ET if market in US_MARKETS else IST
    q = q.strip().casefold()
    rows = []
    for alert in state.alerts.values():
        day = alert.published_at.astimezone(zone).date()
        if (
            (q and q not in alert.symbol.casefold() and q not in alert.company_name.casefold())
            or (category and alert.category != category)
            or (sentiment and alert.sentiment != sentiment)
            or (priority and alert.priority != priority)
            or (verification and alert.verification_status != verification)
            or (from_date and day < from_date) or (to_date and day > to_date)
        ):
            continue
        rows.append(alert)
    rows.sort(key=lambda row: (PRIORITIES.index(row.priority), row.updated_at, row.published_at), reverse=True)
    end = offset + limit
    sources = [report for report in (state.health, state.press_health) if report]
    return AlertPage(
        market=market, alerts=rows[offset:end], total=len(rows),
        high_impact=sum(row.priority in {"HIGH", "CRITICAL"} for row in rows),
        companies=len({row.symbol for row in rows}),
        next_offset=end if end < len(rows) else None,
        last_refresh=max((report.last_success for report in sources if report.last_success), default=None),
        monitoring=bool(state.task and not state.task.done()),
        sources=sources,
    )


@router.get("/api/v1/alerts/{alert_id}", response_model=Alert)
async def alert_detail(alert_id: str, request: Request):
    for state in request.app.state.finnews.markets.values():
        if alert_id in state.alerts:
            return state.alerts[alert_id]
    raise HTTPException(404, "Alert not found in the current monitoring window.")


@router.websocket("/ws/alerts")
async def stream_alerts(websocket: WebSocket, market: str, cursor: int = 0, stream_id: str | None = None):
    market = market.strip().upper()
    if market not in MARKETS or cursor < 0:
        await websocket.close(code=1008)
        return
    monitor = websocket.app.state.finnews
    state = monitor.markets[market]
    await websocket.accept()
    try:
        while True:
            oldest = state.events[0].cursor if state.events else state.sequence + 1
            reset = cursor > state.sequence or cursor < oldest - 1 or (stream_id and stream_id != monitor.stream_id)
            if reset:
                cursor = oldest - 1
            if reset or stream_id != monitor.stream_id:
                stream_id = monitor.stream_id
                await websocket.send_json({"type": "RESET" if reset else "READY", "stream_id": stream_id,
                                           "cursor": cursor, "market": market})
            for event in tuple(state.events):
                if event.cursor > cursor:
                    await websocket.send_json(event.model_dump(mode="json"))
                    cursor = event.cursor
            try:
                message = await asyncio.wait_for(websocket.receive(), timeout=1)
                if message["type"] == "websocket.disconnect":
                    return
            except asyncio.TimeoutError:
                continue
    except WebSocketDisconnect:
        return
