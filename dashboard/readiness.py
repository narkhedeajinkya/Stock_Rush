from time import monotonic

import requests
import streamlit as st

from dashboard.access import is_signed_in

READY_KEY = "_stock_rush_ready_api"
STARTED_KEY = "_stock_rush_api_wait_started"
TIMED_OUT_KEY = "_stock_rush_api_wait_timed_out"
MAX_WAIT_SECONDS = 120


def api_is_ready(api_url: str) -> bool:
    try:
        response = requests.get(f"{api_url}/api/v1/health", timeout=(2, 4))
        if response.status_code != 200:
            return False
        payload = response.json()
        return isinstance(payload, dict) and payload.get("status") == "OK"
    except (requests.RequestException, ValueError):
        return False


@st.fragment(run_every="3s")
def _wait_for_api(api_url: str) -> None:
    if not is_signed_in():
        return

    now = monotonic()
    started = st.session_state.setdefault(STARTED_KEY, now)
    if now - started >= MAX_WAIT_SECONDS:
        st.session_state[TIMED_OUT_KEY] = True
        st.rerun()

    st.info("Waiting for the Stock Rush API. The dashboard will open automatically when it’s ready.")
    if api_is_ready(api_url):
        st.session_state[READY_KEY] = api_url
        st.session_state.pop(STARTED_KEY, None)
        st.rerun()


def require_ready_api(api_url: str) -> None:
    if st.session_state.get(READY_KEY) == api_url:
        return

    if st.session_state.get(TIMED_OUT_KEY):
        st.warning("The API didn’t respond within two minutes. Try again or check the API service on Render.")
        if st.button("Retry connection", type="primary"):
            st.session_state.pop(STARTED_KEY, None)
            st.session_state.pop(TIMED_OUT_KEY, None)
            st.rerun()
    else:
        _wait_for_api(api_url)

    st.stop()
