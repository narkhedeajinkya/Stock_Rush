# Stock Rush

Stock Rush analyzes completed NSE, BSE, NYSE, and Nasdaq equity sessions. It groups gainers and losers into five non-overlapping buckets and serves the same results through a CLI, FastAPI, and Streamlit. Each request processes prices in memory.

## Run locally on Windows

From the project directory, use Python 3.10 or newer.

~~~powershell
Set-Location 'D:\Projects\Stock_Rush'
py -3.10 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
~~~

Stock Rush requests the exchange's final Bhavcopy on demand and processes it in memory. For the CLI, pass the exchange and a completed trading date.

~~~powershell
.\.venv\Scripts\python.exe main.py NSE 2026-12-24
~~~

Start FastAPI and Streamlit in separate terminals from the same directory.

~~~powershell
.\.venv\Scripts\python.exe -m uvicorn api.routes:app --host 127.0.0.1 --port 8000
~~~

~~~powershell
.\.venv\Scripts\python.exe -m streamlit run dashboard/app.py --server.address 127.0.0.1
~~~

Open the [dashboard](http://127.0.0.1:8501) or [API documentation](http://127.0.0.1:8000/docs). The API accepts ISO dates and dates such as 24-DEC-2026.

~~~powershell
Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/market-movers?market=NSE&date=2026-12-24'
~~~

## Corporate actions

Open the **Corporate actions** tab in Streamlit, select NSE, BSE, NYSE, or NASDAQ, and select **Refresh actions**. The tab shows dividends, bonus issues, and stock splits, with undated announcements shown as **Awaiting ex-date**. It also provides source coverage, the last successful fetch time, and a JSON export.

~~~powershell
Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/corporate-actions?market=NSE'
~~~

A successful response is a JSON array of stock, company_name, CA, and date. The date is the ex-date, the effective date for a split, or null when an India feed carries an undated announcement. The app uses India Standard Time for NSE and BSE and U.S. Eastern Time for NYSE and Nasdaq. The API includes coverage and source details in the X-CA-Coverage, X-CA-Source, and X-CA-Warning headers. HTTP errors from optional sources and details about omitted entries appear under Source details and in the X-CA-Diagnostics header when results are available.

NSE uses its action calendars for equities and SMEs and checks the last 30 days of structured action filings for pending ex-dates. BSE first tries its exchange-wide calendar. If that request fails, Stock Rush automatically reads the public Stock Events calendar and issuer index in memory, filters to BSE-sourced equity actions, and uses the BSE scrip codes. No file or API key is required. The fallback shows its snapshot date and coverage window. Pending filings and dividends without confirmed terms can be missing. The official BSE RSS feed is the final fallback and covers recent updates. When coverage is incomplete and there are no verifiable results, the API returns HTTP 503. [NSE corporate actions](https://www.nseindia.in/companies-listing/corporate-filings-actions) · [BSE corporate actions](https://www.bseindia.com/corporates/corporate_act) · [BSE corporate actions RSS](https://www.bseindia.com/data/XML/CorpActionFeed.aspx) · [Stock Events public data and API](https://stocks.events/data)

NYSE and Nasdaq use Massive's dividends and splits APIs with the same MASSIVE_API_KEY used for market movers. The scan filters to common stocks by primary listing exchange. It displays dated cash dividends in the declared currency, forward and reverse splits in old-to-new share ratios, and stock dividends in the Bonus category as new shares per existing share. The US scan covers published dates, and the API describes that scope in X-CA-Scope. [Massive dividends](https://massive.com/docs/rest/stocks/corporate-actions/dividends) · [Massive splits](https://massive.com/docs/rest/stocks/corporate-actions/splits)

A licensed HTTPS JSON feed can be configured in the API process environment with STOCK_RUSH_NSE_CA_URL or STOCK_RUSH_BSE_CA_URL. The feed accepts a JSON array or an object with items and a same-origin next_url. Rows use stock, company_name, description, and ex_date, with optional security_code, face_value, action_id, supersedes_id, updated_at, and status. A feed can return an explicit null ex_date for an announced action.

## IPO tracker

In the dashboard, open **IPOs**, select NSE, BSE, NYSE, or NASDAQ, then click **Load IPOs**. The tracker fetches data on demand. NSE and BSE use public sources, and the U.S. exchanges use the existing Massive API key from .env.

~~~powershell
Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/ipos?market=BSE'
~~~

The response groups issues by lifecycle stage and reports source coverage. NSE and BSE include Mainboard and SME issues. Unsupported markets return HTTP 400. If every source is unavailable, the API returns HTTP 503. Dates use India Standard Time, and issue sizes are in INR crore. Published exchange labels are required for supplementary records, and unknown application terms are left empty.

The tracker includes dated filings from the previous year and unlisted closed offers from the past 14 days. NSE uses exchange calendars and offer documents. The IPO Guru calendars and SME pipeline provide supplementary coverage for NSE and BSE. BSE Mainboard filings and independent SEBI review are outside current coverage.

For NYSE and NASDAQ, the tracker shows pending IPOs with a published primary exchange, including those still waiting for a listing date. The response reports estimated listing dates, offer prices, and `issue_size` in the reported `currency` when available. The free Is It Public calendar fills missing expected listing dates when the ticker, exchange, and issuer match. The dashboard names the date source and leaves the date blank when there is no match. Completed, postponed, withdrawn, and rumored offerings are outside this view. [Is It Public IPO calendar](https://www.isitpublic.com/ipo-calendar/) · [Massive IPO data](https://massive.com/docs/rest/stocks/corporate-actions/ipos)

## FinNEWS

Open **FinNEWS**, select an exchange and click **Monitor market**. NSE and BSE receive company headlines from Mint, Business Standard, Economic Times and Moneycontrol Hindi alongside exchange announcements. NYSE and Nasdaq receive headlines from CNBC, MarketWatch and Bloomberg, plus the Massive publisher feed if a key is already configured. The public feeds load automatically without a key or contact email. [Mint RSS](https://www.livemint.com/rss) · [Business Standard RSS](https://www.business-standard.com/rss-feeds/listing) · [CNBC Business RSS](https://www.cnbc.com/id/10001147/device/rss/rss.html) · [MarketWatch RSS](https://feeds.content.dowjones.io/public/rss/mw_topstories) · [Economic Times RSS](https://economictimes.indiatimes.com/rss.cms) · [Moneycontrol Hindi RSS](https://hindi.moneycontrol.com/rss) · [Bloomberg Markets RSS](https://feeds.bloomberg.com/markets/news.rss) · [Bloomberg Technology RSS](https://feeds.bloomberg.com/technology/news.rss)

The local dashboard shows publisher headlines, timestamps and links for personal research. Open the links to read the articles. FinNEWS uses the NSE listing files, Upstox's BSE instrument directory and Nasdaq Trader's U.S. symbol directories to match companies by exchange. The FinNEWS tab shows feed or listing-directory issues in its source status. [Upstox instrument directory](https://upstox.com/developer/api-documentation/instruments/) · [Massive ticker news](https://massive.com/docs/rest/stocks/news)

The Streamlit tab refreshes every five seconds while open. Set `FINNEWS_DEFAULT_MARKET` in the dashboard process environment to choose the initial exchange. Monitoring continues in the API process, which checks sources every 90 seconds and backs off when all active sources for a market fail. Alerts and WebSocket replay are kept in bounded memory for up to seven days. Restarting clears alert history. Current coverage includes company-specific publisher headlines and recent Indian exchange disclosures. Scores are provisional and identify unassessed factors. A confirmed filing means the source published a disclosure. Issuer statements and filing metadata can leave individual claims unresolved.

Use `GET /api/v1/markets`, `POST /api/v1/monitoring` with `{"market":"NSE"}`, and `GET /api/v1/alerts?market=NSE`. Alert detail is available at `GET /api/v1/alerts/{alert_id}`. Use `GET /api/v1/health` and `GET /api/v1/sources/health` for status. WebSocket clients connect to `/ws/alerts?market=NSE` and can reconnect with the last `cursor` and the latest `stream_id` from the stream. A `RESET` event indicates a replay gap or service restart. Reload the REST alert list to reconcile any gap.

## US markets

Put the key in the project-root .env file, beside config.py. Replace the sample value with your Massive Stocks API key.

~~~dotenv
MASSIVE_API_KEY=your_actual_key
~~~

POLYGON_API_KEY is also accepted. A key explicitly set in the process environment takes precedence over the .env file. The dashboard reads from FastAPI, which loads the key itself.

~~~powershell
..venvScriptspython.exe main.py NYSE 2026-12-24
..venvScriptspython.exe main.py NASDAQ 2026-12-24
~~~

The US provider matches primary listings for the requested exchange on both trading dates and reads both sessions from Massive's bulk daily data in USD. It covers common stocks and uses the provider's split-adjusted, regular-session daily closes for price returns. ETFs, preferred shares, funds, and other security types are outside this common-stock universe. The scan starts with active common-stock listings that have a daily bar for the selected session. The response counts listings with no current-session bar in diagnostics.daily_bar_coverage. A stock with a current bar and no previous-session bar is counted under no_previous_session_bar and included in the total excluded. Other exceptions, such as a ticker change or invalid closing price, are itemized in diagnostics.exclusions. [Daily Market Summary](https://massive.com/docs/rest/stocks/aggregates/daily-market-summary) · [All Tickers](https://massive.com/docs/rest/stocks/tickers/all-tickers) · [Daily-bar close and adjustments](https://massive.com/knowledge-base/article/how-can-i-get-the-daily-prices-for-all-stocks-using-massives-market-data)

Massive Stocks Basic supports end-of-day bulk bars. Its history window and request limit apply, and a large listing lookup can pause for about a minute when it reaches that limit. The current session can remain pending after the closing bell. [Stock plans](https://massive.com/pricing) · [End-of-day release schedule](https://massive.com/knowledge-base/article/on-the-free-basic-plan-when-can-i-pull-the-previous-trading-days-data)

## 1. Trading calendar

The bundled cash-market calendar covers 2025–2027 and includes the published Budget and Muhurat sessions for 2025 and 2026, the January 2026 election closure, and the 2026 closing auction changes. October 29, 2027 is marked as a trading day. Update its close time when the exchanges publish the Muhurat schedule. NSE and BSE dates use India Standard Time. NYSE and Nasdaq use U.S. Eastern Time, including daylight saving, with the published 2025–2027 holidays and early closes. The app checks for final data after the session close, so a later publication can be retried. [NYSE holiday and early-close schedule](https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx) · [Nasdaq trading hours and holidays](https://www.nasdaq.com/holidayandtradinghours) · [January 9, 2025 closure](https://classic.nasdaqtrader.com/TraderNews.aspx?id=ECA2024-632)

NSE calendar sources include [2025 holidays](https://nsearchives.nseindia.com/content/circulars/CMTR65587.pdf), [2026 holidays](https://archives.nseindia.com/content/circulars/CMTR71775.pdf), [2027 holidays](https://nsearchives.nseindia.in/content/circulars/CMTR78111.pdf), [2026 Muhurat session](https://archives.nseindia.com/content/circulars/CMTR76941.pdf), and the [closing auction timing](https://www.nseindia.com/static/products-services/closing-auction-session). The BSE equity calendar sources include the [2025 holiday list as reported](https://www.livemint.com/market/stock-market-news/stock-market-holidays-in-2025-bse-nse-release-list-of-stock-market-holidays-for-next-year-check-details-11734096652624.html), [BSE 20251212-8](https://www.bseindia.com/markets/MarketInfo/DispNewNoticesCirculars.aspx?page=20251212-8), [BSE 20261222-8](https://www.bseindia.com/markets/MarketInfo/DispNewNoticesCirculars.aspx?page=20261222-8), [BSE's October 2025 session](https://www.bseindices.com/Downloads/MediaRelease/Special_Trading_Session_for_BSE_Indices_20252609.pdf), and [BSE's February 2026 Budget session](https://bseindices.com/AsiaIndexAPI/api/NoticesAsiaDownload/w?NoticeId=20260116-38).

## 2. Bhavcopy and security metadata

The default source is the [NSE final CM-UDiFF ZIP](https://www.nseindia.com/all-reports) or the [BSE final Equity UDiFF CSV](https://www.bseindia.com/markets/MarketInfo/BhavCopy.aspx). The CLI and API fetch the file over HTTPS when you select a session. Downloads stay in memory, and the loader checks the trade date, exchange, and cash-market segment inside the report.

If you have a separate authorized feed, set STOCK_RUSH_NSE_URL or STOCK_RUSH_BSE_URL in the API or CLI terminal. The placeholders are {filename} for the UDiFF ZIP name, {csv_filename} for the UDiFF CSV name, {date} in ISO format, and {yyyymmdd}. For example, if your provider serves the ZIP by filename:

~~~powershell
$env:STOCK_RUSH_NSE_URL = 'https://your-authorized-feed.example/equities/{filename}'
~~~

The archive naming follows the [UDiFF standard](https://www.bseindia.com/downloads1/Annexure_A_SEBI_guidance_document_having_the_UDiFF_Standards_for_Generation_and_Implementation.pdf). Published archive layouts use /content/cm/ for NSE and /download/BhavCopy/Equity/ for BSE. Feed access and redistribution depend on the applicable agreement. Check the [NSE terms](https://www.nse.in/static/nse-terms-of-use), [NSE market data policy](https://www.nseindia.com/static/market-data/nse-data-policy), and [BSE access and licence notes](https://natural.inc/open-financial-data/sources/public-markets/bse-india-bhavcopy/) before enabling automated retrieval or sharing results. If an exchange rejects the request or is unreachable, the application reports DATA_UNAVAILABLE for that session.

An optional dated security master adds company names and corporate-action checks. Its securities_YYYY-MM-DD.csv file can be provided by an authorized metadata endpoint. Match rows by exchange instrument ID and ISIN.

An optional offline input directory can be configured with STOCK_RUSH_ARCHIVES. When it is set, the app checks its NSE or BSE subdirectory before requesting the corresponding file over HTTPS.

| Column | Source or meaning |
| --- | --- |
| isin, instrument_id | Required. The dated exchange identifiers |
| company, instrument_type | Required columns. Types EQUITY and SME_EQUITY are eligible |
| symbol | Optional display ticker from the security master |
| listing_date | Optional ISO listing date |
| action | NONE for a verified action-free session, NEW_LISTING or RELISTING without a comparable prior close, NON_COMPARABLE, or the action type such as SPLIT or BONUS |
| reference_close | Optional verified exchange-comparable prior close, in INR. Supply for known actions unless the Bhavcopy reference has been independently verified |
| yahoo_symbol | Optional verified ticker mapping for the same exchange, ISIN, and session |
| date | Session date in YYYY-MM-DD format. Required for HTTPS metadata and checked if present in local metadata |
 
Set STOCK_RUSH_NSE_METADATA_URL or STOCK_RUSH_BSE_METADATA_URL to retrieve the same dated security-master CSV schema from an authorized HTTPS endpoint when a local copy is absent. The URL placeholders match those of the Bhavcopy feed.

Use BHAVCOPY_REFERENCE_VERIFIED in action when the exchange's reported prior close has been independently verified as comparable for a known action. An empty action indicates unknown coverage. When the security master is absent, the app uses the UDiFF identity, ordinary equity ISIN pattern and, for NSE, cash-market equity series to identify instruments. Company names come from the dated master or the report. Missing names are reported in the response. Older non-UDiFF reports require a different provider; requests outside the bundled calendar return DATA_UNAVAILABLE.

## 3. Comparable prices and recovery

For ordinary sessions, the return is 100 × (close − reference close) ÷ reference close. Known action rows require a verified adjusted exchange reference. A new listing without a comparable reference, a conflicting duplicate, or a missing price after recovery is excluded and reported. When a dated action record is absent, results based on the report's prior close are provisional. A qualifying move with unverified corporate-action coverage returns PARTIAL_SUCCESS.

When a reference is missing and the dated metadata confirms an action-free session, the recovery engine opens the previous trading session's Bhavcopy once and matches the same instrument ID and ISIN. The engine uses the same automatic download path for that previous session. Each recovered price has source provenance.

Optional Yahoo Finance recovery is for individual missing prices when you are permitted to use that source. Install requirements-yahoo.txt and set STOCK_RUSH_YAHOO=1. The engine limits recovery to ten mapped instruments per request and checks exchange, currency, exact sessions, visible actions, and agreement with an available exchange price. The regular pipeline uses exchange-level files.

## 4. Classification and API statuses

The 5%, 10%, 15%, and 20% buckets include their lower threshold and go up to the next threshold. The 25%+ bucket includes moves of at least 25%. The application compares the exact absolute return before rounding. Each qualifying security appears once. Gainers sort largest-first and losers most-negative-first within each bucket.

| Status | HTTP | Meaning |
| --- | --- | --- |
| SUCCESS | 200 | Analysis complete. Every bucket is present, including empty buckets |
| PARTIAL_SUCCESS | 200 | Results include coverage or comparability diagnostics |
| EOD_DATA_PENDING | 202 | Today's session has yet to close or its final archive is absent |
| INVALID_MARKET / INVALID_DATE | 400 | Unsupported exchange or malformed date |
| MARKET_CLOSED | 404 | The cash-market calendar has no session on that date |
| FUTURE_DATE | 422 | The date is after today in the selected exchange's time zone |
| DATA_UNAVAILABLE | 503 | Unsupported year, unusable archive, or missing historical file |

## 5. Verification

~~~powershell
.\.venv\Scripts\python.exe -m pytest -q
~~~

The suite covers NSE and BSE with generated UDiFF fixtures, NYSE and Nasdaq with simulated grouped bars and listing pages, threshold boundaries, trade dates, exceptional statuses, recovery provenance, corporate actions, duplicate instruments, and the API-to-dashboard path. For an exchange reconciliation, run a completed session with permitted archives and dated metadata, then compare the output against that session's exchange-published returns using the same instrument, reference price, and close. The automated suite exercises both default HTTPS download paths using generated responses. Exchange availability and reconciliation can be checked separately with a completed session.
