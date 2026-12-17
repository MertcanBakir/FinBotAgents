import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finbotagents.agents.analyst_support.market import evidence
from finbotagents.analyst_metrics import (
    current_source,
    http_attempt,
    increment,
    measure_source,
    measured_analyst,
)
from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.vendors.yahoo import common


@pytest.fixture
def reports(monkeypatch):
    reports = []
    monkeypatch.setattr("finbotagents.agent_stats.record_analyst_performance", reports.append)
    return reports


def test_market_fallback_retains_both_attempts_without_credentials(monkeypatch, reports):
    def primary(*args, **kwargs):
        increment("cache_miss")
        with http_attempt():
            raise VendorUnavailableError("secret")

    monkeypatch.setattr(evidence, "load_verified_market_rows", primary)
    monkeypatch.setattr(evidence, "load_daily_prices", Mock(return_value=[]))
    monkeypatch.setattr(evidence, "_market_data", lambda rows, symbol, source: SimpleNamespace(source=source))
    result = measured_analyst(evidence.load_prices)("MU", "2026-12-16", history_rows=30, interval="1d")
    item = reports[0]["sources"]["market_price_history"]
    assert result.source == item["provider"] == "tiingo"
    assert item["fallback"] and set(item["queries"]) == {"yfinance", "tiingo"}
    assert item["http_requests"] == item["cache_miss"] == 1
    assert "secret" not in json.dumps(reports)
    assert current_source() is None


def test_yahoo_retry_and_timeout_are_isolated(monkeypatch, reports):
    monkeypatch.setattr(common.time, "sleep", lambda _: None)
    request = Mock(side_effect=[common.YFRateLimitError(), "ok", TimeoutError()])
    run = measured_analyst(measure_source)
    previous = sys.getprofile()
    assert run("news", common.yf_retry, request) == "ok"
    with pytest.raises(VendorUnavailableError):
        run("news", common.yf_retry, request)
    first, second = [report["sources"]["news"] for report in reports]
    assert first["retries"] == 1 and len(first["yahoo_calls"]) == 2
    assert second["retries"] == 0 and second["timeouts"] == 1
    assert second["status"] == "timeout"
    assert sys.getprofile() is previous
    assert current_source() is None


def test_yahoo_transport_distinguishes_download_from_session_reuse(reports):
    # Simulate the nested yfinance calls without sending any network requests.
    transport = {"__name__": "curl_cffi.requests.session"}
    exec("def request(): pass", transport)
    yahoo = {"__name__": "yfinance.data", "request": transport["request"]}
    exec("""
def _get_cookie_basic(): request()
def _get_crumb_basic(): request()
def _get_cookie_and_crumb(cold):
    if cold:
        _get_cookie_basic()
        _get_crumb_basic()
def fetch(cold):
    _get_cookie_and_crumb(cold)
    request()
    return "ok"
""", yahoo)
    run = measured_analyst(measure_source)
    for cold in (True, False):
        run("news", common.yf_retry, lambda cold=cold: yahoo["fetch"](cold))
    first, second = [report["sources"]["news"] for report in reports]
    assert first["http_requests"] == 3 and second["http_requests"] == 1
    assert set(first["yahoo_seconds"]) == {"cookie", "crumb", "session", "data"}
    assert set(second["yahoo_seconds"]) == {"session", "data"}


@pytest.mark.parametrize(("payload", "expected"), [
    (None, "empty"), ("", "empty"), ("No data", "empty"),
    ("SKIPPED: historical", "skipped"), ("Transactions are withheld", "skipped"),
    ("DATA_UNAVAILABLE: timeout", "unavailable"), ("partial coverage", "partial"),
    ({"observations": []}, "empty"), ({"observations": [1]}, "success"),
    ({"reason": "missing_key"}, "unavailable"), ({"unavailable": True}, "unavailable"),
])
def test_source_outcome_and_repeated_queries(payload, expected):
    from finbotagents.analyst_metrics import standalone_measurements
    report = {"sources": {}}
    with standalone_measurements(report):
        for _ in range(2):
            measure_source("stocktwits", lambda: payload)
    assert list(report["sources"]) == ["stocktwits", "stocktwits #2"]
    for item in report["sources"].values():
        assert item["provider"] == "stocktwits"
        assert item["status"] == expected


def test_macro_keyword_arguments_and_timeout():
    from finbotagents.analyst_metrics import standalone_measurements

    def load(**kwargs):
        with http_attempt():
            raise TimeoutError

    report = {"sources": {}}
    with standalone_measurements(report), pytest.raises(TimeoutError):
        measure_source("vendor_router", load, method="get_macro_observations", indicator="cpi")
    item = report["sources"]["get_macro_observations.cpi"]
    assert item["status"] == "timeout"
    assert item["http_requests"] == item["timeouts"] == 1
    assert "status" not in item["http_details"][0]


def test_response_metadata_rejects_invalid_fields():
    from datetime import timedelta

    from finbotagents.analyst_metrics import response_details
    for elapsed in (-1, timedelta(seconds=-1)):
        assert response_details(SimpleNamespace(elapsed=elapsed), 2) == {"duration_seconds": 2}
    response = SimpleNamespace(elapsed=.5, headers={"Content-Length": "unknown"})
    assert response_details(response, 1) == {"duration_seconds": 1, "ttfb_seconds": .5}


def test_yahoo_preserves_external_profiler(monkeypatch):
    from finbotagents.dataflows.vendors.yahoo.timing import observe_yahoo
    existing = object()
    monkeypatch.setattr(sys, "getprofile", lambda: existing)
    item = {}
    with observe_yahoo(item):
        assert sys.getprofile() is existing
    assert item["unmeasured_http"]
    assert len(item["yahoo_calls"]) == 1


def test_yahoo_profile_denied_keeps_request_result(monkeypatch):
    from finbotagents.dataflows.vendors.yahoo.timing import observe_yahoo
    monkeypatch.setattr(sys, "setprofile", Mock(side_effect=PermissionError))
    item = {}
    with observe_yahoo(item):
        assert current_source() is None
    assert item["unmeasured_http"]
