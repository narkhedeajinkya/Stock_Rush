import json
from collections import Counter

import pandas as pd
import requests
import streamlit as st

from config import MARKETS, US_MARKETS
from modules.corporate_actions import ACTION_NAMES, US_CA_SCOPE


def show_corporate_actions(api_url: str) -> None:
    left, right = st.columns([1, 2])
    market = left.selectbox("Exchange", MARKETS, key="ca_market")
    history = st.session_state.setdefault("corporate_actions", {})
    errors = st.session_state.setdefault("corporate_actions_errors", {})

    if right.button("Refresh actions", type="primary"):
        try:
            with st.spinner("Fetching corporate actions…"):
                response = requests.get(f"{api_url}/api/v1/corporate-actions",
                                        params={"market": market}, timeout=(3, 180 if market in US_MARKETS else 120))
                result = response.json()
            if response.ok and isinstance(result, list):
                history[market] = (
                    result, response.headers.get("X-CA-Source", "Exchange feed"),
                    response.headers.get("X-CA-Fetched-At", ""),
                    response.headers.get("X-CA-Warning", ""),
                    response.headers.get("X-CA-Diagnostics", ""),
                )
                errors.pop(market, None)
            elif isinstance(result, dict) and isinstance(result.get("detail"), str):
                errors[market] = result["detail"]
            else:
                errors[market] = "The API returned an unexpected corporate-actions response."
        except (requests.RequestException, ValueError):
            errors[market] = "Could not load corporate actions. Check that the Stock Rush API is running."

    if market in errors:
        st.error(errors[market])
    if market not in history:
        return

    actions, source, fetched_at, warning, *source_details = history[market]
    if fetched_at:
        st.caption(f"{source} · Last successful fetch {fetched_at}")
    else:
        st.caption(source)
    if market in errors:
        st.warning("Showing the last successful fetch.")
    if market in US_MARKETS:
        st.caption(US_CA_SCOPE)
    if warning:
        st.caption(warning)

    counts = Counter(row["CA"].partition(" - ")[0] for row in actions)
    bonus_label = "Stock dividends" if market in US_MARKETS else "Bonus issues"
    for column, name, label in zip(st.columns(3), ACTION_NAMES, ("Dividends", bonus_label, "Stock splits")):
        column.metric(label, counts[name], border=True)
    if actions:
        table = pd.DataFrame([{
            "Stock": row["stock"], "Company name": row["company_name"],
            "Corporate action": row["CA"], "Ex-date": row["date"] or "Awaiting ex-date",
        } for row in actions])
        st.dataframe(table, width="stretch", hide_index=True)
    else:
        st.info("No upcoming corporate actions in this feed.")
    st.download_button("Export JSON", data=json.dumps(actions, indent=2, ensure_ascii=False),
                       file_name=f"{market.lower()}-corporate-actions.json", mime="application/json")
    if source_details and source_details[0]:
        with st.expander("Source details"):
            st.text(source_details[0])
