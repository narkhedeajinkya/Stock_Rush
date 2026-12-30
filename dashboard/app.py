import os
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st

from config import MARKETS, US_MARKETS
from dashboard.access import require_access_key
from dashboard.corporate_actions import show_corporate_actions
from dashboard.finnews_view import show_finnews
from dashboard.ipo_view import show_ipos
from dashboard.readiness import require_ready_api
from helpers.trading_calendar import FIRST_SESSION, TradingCalendar

API = os.getenv("STOCK_RUSH_API_URL", "http://127.0.0.1:8000").rstrip("/")
COLORS = {"Gainers": "#227357", "Losers": "#AC483C"}


def retrieve(market, day):
    try:
        response = requests.get(f"{API}/api/v1/market-movers",
                                params={"market": market, "date": day.isoformat()},
                                timeout=(3, 180 if market in US_MARKETS else 120))
        result = response.json()
        if not isinstance(result, dict) or "status" not in result:
            raise ValueError("Unexpected API response")
        return result
    except (requests.RequestException, ValueError):
        st.error("Could not read a market-movers response. Check that the Stock Rush API is running.")
        return None


def bucket_chart(result):
    buckets = list(result["Gainers"])
    chart = go.Figure()
    for side, color in COLORS.items():
        counts = [len(result[side][bucket]) for bucket in buckets]
        chart.add_bar(name=side, x=buckets, y=counts, marker_color=color,
                      hovertemplate="%{x} · %{y} stocks")
    chart.update_layout(barmode="group", margin=dict(l=0, r=0, t=10, b=0), height=295,
                        legend=dict(orientation="h", y=1.11, x=0),
                        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")
    chart.update_yaxes(rangemode="tozero", tickformat="d", title=None, gridcolor="#DBE2DA")
    chart.update_xaxes(title=None, categoryorder="array", categoryarray=buckets)
    st.plotly_chart(chart, width="stretch")


def show_results(result):
    status = result["status"]
    label = status.replace("_", " ").title()
    if status not in {"SUCCESS", "PARTIAL_SUCCESS"}:
        st.info(f"**{label}**  \n" + " ".join(result["warnings"]))
        return
    st.header(f'{result["market"]} · {result["date"]}')
    calendar = TradingCalendar(result["market"])
    st.caption(f'Previous session {result["previous_trading_date"]} ({calendar.timezone_label})')
    if status == "PARTIAL_SUCCESS":
        st.warning("Partial data coverage")
    else:
        st.success("Analysis complete")

    summary = result["summary"]
    for column, label, key in zip(st.columns(4), ("Analyzed", "Gainers ≥5%", "Losers ≤−5%", "Excluded"),
                                  ("total_stocks_analyzed", "total_gainers_above_threshold",
                                   "total_losers_above_threshold", "total_stocks_excluded")):
        column.metric(label, f"{summary[key]:,}", border=True)

    st.subheader("Movers by bucket")
    bucket_chart(result)
    side_col, bucket_col = st.columns(2)
    side = side_col.radio("Direction", list(COLORS), horizontal=True)
    bucket = bucket_col.selectbox("Bucket", ["All buckets", *result[side]])
    records = [
        {"Company": row["company"] or "—", "Symbol": row["symbol"],
         "Change": f'{row["change"]:+.2f}%', "Bucket": key}
        for key, rows in reversed(list(result[side].items()))
        if bucket in (key, "All buckets")
        for row in rows
    ]
    if records:
        table = pd.DataFrame(records)
        styled = table.style.map(lambda _: f"color: {COLORS[side]}", subset=["Change"])
        st.dataframe(styled, hide_index=True, width="stretch",
                     column_config={"Company": st.column_config.TextColumn(width="large")})
    else:
        st.info("No stocks in this selection.")

    with st.expander("Sources and data quality"):
        for warning in result["warnings"]:
            st.write(warning)
        st.json({"sources": result["sources"], **result["diagnostics"]}, expanded=1)


def show_market_movers():
    st.caption("End-of-day market movers")
    left, right = st.columns([1, 2])
    market = left.selectbox("Exchange", MARKETS)
    calendar = TradingCalendar(market)
    today = datetime.now(calendar.timezone).date()
    default_day = max(FIRST_SESSION, calendar.previous_session(today)) if calendar.supports(today) else today
    with right, st.form("session"):
        day = st.date_input("Trading date", value=default_day, key=f"session_date_{market}",
                            min_value=FIRST_SESSION, max_value=today, format="DD/MM/YYYY")
        submitted = st.form_submit_button("Analyze session", type="primary")
    if submitted:
        with st.spinner("Analyzing the exchange session…"):
            st.session_state["market_result"] = retrieve(market, day)
    result = st.session_state.get("market_result")
    if result:
        show_results(result)


def app():
    st.set_page_config(page_title="Stock Rush", layout="wide")
    st.title("Stock Rush")
    require_access_key()
    with st.container(horizontal=True, horizontal_alignment="right"):
        st.button("Sign out", on_click=st.session_state.clear)
    require_ready_api(API)
    movers, actions, ipos, news = st.tabs(["Market movers", "Corporate actions", "IPOs", "FinNEWS"])
    with movers:
        show_market_movers()
    with actions:
        show_corporate_actions(API)
    with ipos:
        show_ipos(API)
    with news:
        show_finnews(API)


app()
