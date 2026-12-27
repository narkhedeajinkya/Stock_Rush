from providers.base_provider import ExchangeProvider


class BSEProvider(ExchangeProvider):
    market = "BSE"

    def _download_headers(self, hostname: str) -> dict[str, str]:
        if hostname != "www.bseindia.com":
            return {}
        # The public Equity Bhav Copy download expects report-page request headers.
        return {
            "Referer": "https://www.bseindia.com/markets/MarketInfo/BhavCopy.aspx",
            "User-Agent": "Mozilla/5.0 (compatible; StockRush/1.0)",
            "Accept": "text/csv, application/octet-stream",
        }
