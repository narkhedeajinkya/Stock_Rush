import os
from datetime import datetime

import requests
import streamlit as st

from config import MARKETS, US_MARKETS
from dashboard.access import is_signed_in
from helpers.trading_calendar import ET, IST
from modules.finnews import CATEGORIES, PRIORITIES


def show_finnews(api_url: str):
    default = os.getenv("FINNEWS_DEFAULT_MARKET", "").strip().upper()
    index = MARKETS.index(default) if default in MARKETS else 0
    market = st.selectbox("News market", MARKETS, index=index, key="finnews_market")
    if st.button("Monitor market", type="primary", key="finnews_start"):
        try:
            response = requests.post(f"{api_url}/api/v1/monitoring", json={"market": market}, timeout=(3, 8))
            response.raise_for_status()
            st.session_state[f"finnews_started_{market}"] = True
        except requests.RequestException:
            st.error("Could not start news monitoring. Check that the Stock Rush API is running.")
    if st.session_state.get(f"finnews_started_{market}"):
        news_feed(api_url, market)


@st.fragment(run_every="5s")
def news_feed(api_url: str, market: str):
    if not is_signed_in():
        return
    zone = ET if market in US_MARKETS else IST

    def local_time(value):
        if not value:
            return "Pending"
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00") if value.endswith("Z") else value)
        return stamp.astimezone(zone).strftime("%d %b %Y, %H:%M %Z")

    def option(label, name, choices, column):
        value = column.selectbox(label, ["Any", *choices], key=f"finnews_{market}_{name}")
        return value if value != "Any" else None

    q = st.text_input("Search company or symbol", max_chars=100, key=f"finnews_q_{market}")
    col_category, col_sentiment, col_priority, col_verification = st.columns(4)
    params = {
        "market": market, "limit": 25, "q": q,
        "category": option("Category", "category", CATEGORIES, col_category),
        "sentiment": option("Sentiment", "sentiment", ("POSITIVE", "NEGATIVE", "MIXED", "UNCERTAIN"), col_sentiment),
        "priority": option("Priority", "priority", reversed(PRIORITIES), col_priority),
        "verification": option("Verification", "verification", ("CONFIRMED", "DEVELOPING", "UNVERIFIED", "DISPUTED"), col_verification),
    }
    start, end, paging = st.columns(3)
    from_date = start.date_input("From", value=None, key=f"finnews_from_{market}")
    to_date = end.date_input("Through", value=None, key=f"finnews_to_{market}")
    page = paging.number_input("Page", min_value=1, max_value=40, value=1, key=f"finnews_page_{market}")
    params.update(offset=(page - 1) * 25, from_date=from_date, to_date=to_date)
    if from_date and to_date and from_date > to_date:
        st.warning("Choose a start date on or before the end date.")
        return

    try:
        response = requests.get(f"{api_url}/api/v1/alerts", params=params, timeout=(3, 8))
        response.raise_for_status()
        result = response.json()
    except (requests.RequestException, ValueError):
        st.warning("Could not refresh the news feed. The dashboard will retry automatically.")
        return

    if not result["monitoring"]:
        st.info("Monitoring paused after an API restart. Select Monitor market to resume.")
    st.caption(f"Last successful refresh · {local_time(result['last_refresh'])}")
    sources = result["sources"]
    if not sources:
        st.info("Waiting for the first source check.")
    for source in sources:
        label = f"{source['source']} · {source['status'].title()}"
        if source["status"] != "OK":
            st.warning(f"{label}. {source['detail'] or ''}")
        else:
            st.caption(label)
        if source["detail"] and source["status"] == "OK":
            st.caption(source["detail"])

    for column, label, key in zip(st.columns(3), ("Alerts", "High impact", "Companies"),
                                  ("total", "high_impact", "companies")):
        column.metric(label, result[key])
    if not result["alerts"]:
        if result["last_refresh"] and all(source["status"] == "OK" for source in sources):
            st.info("No alerts match these filters on this page.")
        return

    for alert in result["alerts"]:
        title = f"{alert['priority']} · {alert['symbol']} · {alert['headline']}"
        with st.expander(title):
            st.write(alert["company_name"])
            st.caption(f"{alert['category'].replace('_', ' ').title()} · {alert['sentiment'].title()} · "
                       f"{alert['verification_status'].title()} · {alert['event_status'].title()}")
            if alert["summary"]:
                st.text(alert["summary"])
            st.write(f"Impact {alert['impact_score']:g}/100 · Evidence confidence {alert['confidence_score']:.0%}")
            st.caption(alert["rationale"])
            st.caption(f"Published {local_time(alert['published_at'])} · Detected {local_time(alert['detected_at'])}")
            for evidence in alert["evidence"]:
                st.link_button(f"{evidence['source']} · {local_time(evidence['published_at'])}", evidence["source_url"])
            for company in alert["related_companies"]:
                st.write(f"{company['symbol']} · {company['relationship'].replace('_', ' ').title()}. {company['rationale']}")
            for update in reversed(alert["history"]):
                st.caption(f"Previous update · {local_time(update['updated_at'])}")
                st.link_button(update["headline"], update["source_url"])
    if result["next_offset"] is not None:
        st.caption("More alerts are available on the next page.")
