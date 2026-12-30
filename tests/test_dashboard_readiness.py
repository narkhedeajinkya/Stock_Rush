import pytest
import requests

import dashboard.readiness as readiness


def sign_in(dashboard_session, monkeypatch):
    key = "readiness-test-access-key"
    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", key)
    dashboard = dashboard_session()
    dashboard.text_input[0].input(key)
    next(button for button in dashboard.button if button.label == "Unlock dashboard").click().run()
    return dashboard


def test_dashboard_waits_for_api_after_sign_in(dashboard_session, monkeypatch):
    calls = []
    ready = False

    def probe(url):
        calls.append(url)
        return ready

    monkeypatch.setattr(readiness, "api_is_ready", probe)
    monkeypatch.setenv("STOCK_RUSH_ACCESS_KEY", "readiness-test-access-key")
    assert not dashboard_session().tabs
    assert not calls

    dashboard = sign_in(dashboard_session, monkeypatch)
    assert calls
    assert not dashboard.tabs
    assert "Waiting for the Stock Rush API" in dashboard.info[0].value

    ready = True
    dashboard.run()
    assert [tab.label for tab in dashboard.tabs] == ["Market movers", "Corporate actions", "IPOs", "FinNEWS"]
    before = len(calls)
    dashboard.run()
    assert len(calls) == before


def test_startup_wait_is_bounded_and_can_be_retried(dashboard_session, monkeypatch):
    now = 100
    monkeypatch.setattr(readiness, "monotonic", lambda: now)
    monkeypatch.setattr(readiness, "api_is_ready", lambda _: False)
    dashboard = sign_in(dashboard_session, monkeypatch)
    now += readiness.MAX_WAIT_SECONDS
    dashboard.run()
    assert not dashboard.tabs
    assert "didn’t respond" in dashboard.warning[0].value

    monkeypatch.setattr(readiness, "api_is_ready", lambda _: True)
    next(button for button in dashboard.button if button.label == "Retry connection").click().run()
    assert dashboard.tabs


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b'{"status":"OK"}', True),
    (200, b"<html>Starting service</html>", False),
    (200, b'{"status":"STARTING"}', False),
    (503, b'{"status":"OK"}', False),
])
def test_health_probe_only_accepts_ready_api(monkeypatch, status, body, expected):
    reply = requests.Response()
    reply.status_code = status
    reply._content = body

    def get(url, timeout):
        assert url == "https://example.invalid/api/v1/health"
        assert timeout == (2, 4)
        return reply

    monkeypatch.setattr(readiness.requests, "get", get)
    assert readiness.api_is_ready("https://example.invalid") is expected
