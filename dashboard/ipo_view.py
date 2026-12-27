import json

import pandas as pd
import requests
import streamlit as st

from modules.ipos import IPO_MARKETS, IPO_STAGES

STAGE_LABELS = {
    "UPCOMING": "Upcoming",
    "OPEN": "Open",
    "FILED": "Filed",
    "APPROVED": "Approved",
    "CLOSED": "Closed",
    "ALLOTTED": "Allotted",
}


def show_ipos(api_url):
    market = st.selectbox("IPO exchange", IPO_MARKETS)
    key = f"ipo_result_{market}"
    if st.button("Load IPOs", type="primary"):
        with st.spinner(f"Loading {market} IPOs…"):
            try:
                response = requests.get(f"{api_url}/api/v1/ipos", params={"market": market}, timeout=(3, 70))
                result = response.json()
                if not isinstance(result, dict) or not {"ipos", "coverage", "total_ipos"} <= result.keys():
                    raise ValueError("Unexpected IPO response")
                st.session_state[key] = result
            except (requests.RequestException, ValueError):
                st.error("Could not read an IPO response. Check that the Stock Rush API is running.")
    if not (result := st.session_state.get(key)):
        return

    if result["coverage"] == "unavailable":
        st.error("IPO sources are currently unavailable.")
    else:
        st.subheader(f'{market} · {result["total_ipos"]:,} IPOs')
        if result["coverage"] == "partial":
            st.warning("Partial coverage. An empty stage may reflect gaps in the available data.")
        selection = st.selectbox("IPO stage", ["All stages", *STAGE_LABELS.values()])
        records = []
        for stage in STAGE_LABELS:
            if selection not in ("All stages", STAGE_LABELS[stage]):
                continue
            for ipo in result["ipos"][stage]:
                band = ipo.get("price_band")
                records.append({
                    "Company": ipo["company"],
                    "Stage": STAGE_LABELS[stage],
                    "Board": ipo.get("type"),
                    "Exchange": ", ".join(ipo["exchanges"]),
                    "Opens": ipo.get("opening_date"),
                    "Closes": ipo.get("closing_date"),
                    "Allotment": ipo.get("allotment_date"),
                    "Listing": ipo.get("listing_date"),
                    "Price (₹)": f'{band["min"]:g}–{band["max"]:g}' if band else None,
                    "Lot size": ipo.get("lot_size"),
                    "Minimum (₹)": ipo.get("minimum_investment"),
                    "Issue size (₹ crore)": ipo.get("issue_size_cr"),
                    "Issue details": ipo["documents"].get("rhp") or ipo["documents"].get("issue_page")
                    or ipo["documents"].get("drhp"),
                })
        if records:
            st.dataframe(
                pd.DataFrame(records), hide_index=True, width="stretch",
                column_config={"Issue details": st.column_config.LinkColumn(display_text="View")},
            )
        else:
            st.info("No IPOs found for this selection.")
        st.download_button(
            "Download IPO JSON", json.dumps(result, indent=2), f"{market.lower()}-ipos.json",
            mime="application/json",
        )

    with st.expander("Sources and coverage"):
        for warning in result["warnings"]:
            st.write(warning)
        st.json({"fetched_at": result["fetched_at"], "sources": result["sources"]}, expanded=False)
