from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.routes import app
from conftest import DAY, NOW
from main import market_movers


def test_api_and_dashboard_use_the_same_response(archive, master, settings, monkeypatch):
    archive("NSE", DAY, [{}, {"ISIN": "INE124A01011", "FinInstrmId": "101",
                             "TckrSymb": "BETA", "FinInstrmNm": "Beta Industries",
                             "ClsPric": "94"}, {"ISIN": "INE125A01011", "FinInstrmId": "102",
                                               "TckrSymb": "GAMMA", "ClsPric": "107.25"}])
    master("NSE", DAY, [{}, {"isin": "INE124A01011", "instrument_id": "101", "company": "Beta Industries"},
                        {"isin": "INE125A01011", "instrument_id": "102", "company": "Gamma Industries"}])
    settings = replace(settings, massive_api_key=None)
    monkeypatch.setattr("api.routes.market_movers",
                        lambda market, date: market_movers(market, date, settings=settings, now=NOW))
    with TestClient(app) as client:
        params = {"market": "NSE", "date": DAY}
        response = client.get("/api/v1/market-movers", params=params)
        assert response.status_code == 200
        result = response.json()
        assert result["summary"] == {"total_stocks_analyzed": 3, "total_gainers_above_threshold": 2,
                                     "total_losers_above_threshold": 1, "total_stocks_excluded": 0}
        assert [row["symbol"] for row in result["Gainers"]["5%"]] == ["GAMMA", "ALPHA"]
        assert client.get("/api/v1/market-movers", params=params | {"market": "LSE"}).status_code == 400

        def dashboard_request(url, params, timeout):
            return client.get(urlsplit(url).path, params=params)

        monkeypatch.setattr("requests.get", dashboard_request)
        dashboard_file = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"
        dashboard = AppTest.from_file(str(dashboard_file)).run()
        dashboard.date_input[0].set_value(DAY)
        dashboard.button[0].click().run()
        assert not dashboard.exception
        assert [item.value for item in dashboard.metric] == ["3", "2", "1", "0"]
        assert dashboard.dataframe[0].value["Change"].tolist() == ["+7.25%", "+5.00%"]
        dashboard.radio[0].set_value("Losers").run()
        assert dashboard.dataframe[0].value["Change"].tolist() == ["-6.00%"]

        assert dashboard.selectbox[0].options == ["NSE", "BSE", "NYSE", "NASDAQ"]
        dashboard.selectbox[0].select("NASDAQ").run()
        dashboard.date_input[0].set_value(DAY)
        dashboard.button[0].click().run()
        assert not dashboard.exception
        assert "MASSIVE_API_KEY" in dashboard.info[0].value
