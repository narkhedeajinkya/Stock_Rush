from dashboard.access import INPUT_KEY


def submit(dashboard, key):
    dashboard.text_input(key=INPUT_KEY).input(key)
    dashboard.button[0].click().run()


def test_dashboard_requires_key_and_keeps_login_in_one_session(dashboard_session, monkeypatch):
    secret = "test-local-access-key"
    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", secret)
    dashboard = dashboard_session()
    assert not dashboard.tabs
    assert dashboard.text_input[0].label == "Secret key"

    submit(dashboard, "wrong-key")
    assert not dashboard.tabs
    assert "didn’t match" in dashboard.error[0].value
    assert not dashboard.text_input[0].value

    submit(dashboard, secret)
    assert [tab.label for tab in dashboard.tabs] == ["Market movers", "Corporate actions", "IPOs", "FinNEWS"]
    assert INPUT_KEY not in dashboard.session_state
    assert not dashboard_session().tabs

    dashboard.session_state["market_result"] = {"status": "DATA_UNAVAILABLE"}
    next(button for button in dashboard.button if button.label == "Sign out").click().run()
    assert not dashboard.tabs
    assert "market_result" not in dashboard.session_state


def test_dashboard_locks_when_access_key_is_rotated(dashboard_session, monkeypatch):
    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", "first-test-key")
    dashboard = dashboard_session()
    submit(dashboard, "first-test-key")
    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", "second-test-key")
    dashboard.run()
    assert not dashboard.tabs
    submit(dashboard, "first-test-key")
    assert not dashboard.tabs
    submit(dashboard, "second-test-key")
    assert dashboard.tabs


def test_dashboard_fails_closed_without_a_key(dashboard_session, monkeypatch):
    monkeypatch.setattr("dashboard.access.load_dashboard_access_key", lambda: None)
    dashboard = dashboard_session()
    assert not dashboard.tabs
    assert not dashboard.text_input
    assert "STOCK_RUSH_ACCESS_KEY" in dashboard.error[0].value
