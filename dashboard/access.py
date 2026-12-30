from hashlib import sha256
from hmac import compare_digest

import streamlit as st

from config import load_dashboard_access_key

SESSION_KEY = "_stock_rush_access"
INPUT_KEY = "_stock_rush_secret_key"
ERROR_KEY = "_stock_rush_login_error"


def _fingerprint(value: str) -> bytes:
    return sha256(value.encode("utf-8")).digest()


def _expected_fingerprint() -> bytes | None:
    secret = load_dashboard_access_key()
    return _fingerprint(secret) if secret else None


def _session_matches(expected: bytes | None) -> bool:
    signed_in = st.session_state.get(SESSION_KEY)
    return expected is not None and isinstance(signed_in, bytes) and compare_digest(signed_in, expected)


def is_signed_in() -> bool:
    return _session_matches(_expected_fingerprint())


def require_access_key() -> None:
    expected = _expected_fingerprint()
    if _session_matches(expected):
        return

    if SESSION_KEY in st.session_state:
        st.session_state.clear()
    if expected is None:
        st.error("Dashboard sign-in is unavailable. Set STOCK_RUSH_ACCESS_KEY on the server.")
        st.stop()

    def verify():
        entered = st.session_state.pop(INPUT_KEY, "")
        # Read the current key again so a form opened before rotation cannot accept the old key.
        current = _expected_fingerprint()
        entered_fingerprint = _fingerprint(entered)
        if current is not None and compare_digest(entered_fingerprint, current):
            st.session_state[SESSION_KEY] = current
        else:
            st.session_state[ERROR_KEY] = True

    with st.form("stock_rush_login", clear_on_submit=True, width=420):
        st.subheader("Sign in")
        st.text_input("Secret key", type="password", key=INPUT_KEY, max_chars=512, autocomplete="current-password")
        st.form_submit_button("Unlock dashboard", type="primary", width="stretch", on_click=verify)
        if st.session_state.pop(ERROR_KEY, False):
            st.error("That key didn’t match.")
    st.stop()
