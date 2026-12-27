from fastapi import FastAPI, Response

from main import market_movers
from models import MarketResponse

app = FastAPI(title="Stock Rush", version="1.0.0")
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
