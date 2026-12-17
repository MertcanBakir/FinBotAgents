from types import SimpleNamespace

import pytest
import requests

from finbotagents.dataflows import fundamentals_runtime as policy


def test_retry_transient_and_honor_retry_after(monkeypatch):
    sleeps = []
    monkeypatch.setattr(policy.time, "sleep", sleeps.append)
    responses = iter([SimpleNamespace(status_code=429, headers={"Retry-After": "3"}),
                      SimpleNamespace(status_code=503, headers={}),
                      SimpleNamespace(status_code=200, headers={})])
    stats = {"retries": 0, "timeouts": 0}
    token = policy.runtime.set(stats)
    try:
        assert policy.request_with_retry(lambda: next(responses)).status_code == 200
    finally:
        policy.runtime.reset(token)
    assert sleeps == [3, 4]
    assert stats["retries"] == 2


def test_timeout_retries_and_permanent_error_does_not(monkeypatch):
    monkeypatch.setattr(policy.time, "sleep", lambda _: None)
    stats = {"retries": 0, "timeouts": 0}
    token = policy.runtime.set(stats)
    try:
        with pytest.raises(requests.Timeout):
            policy.request_with_retry(lambda: (_ for _ in ()).throw(requests.Timeout()))
        response = SimpleNamespace(status_code=404, headers={})
        assert policy.request_with_retry(lambda: response) is response
    finally:
        policy.runtime.reset(token)
    assert stats["retries"] == 3
    assert stats["timeouts"] == 4


def test_retry_after_beyond_budget_stops(monkeypatch):
    monkeypatch.setattr(policy.time, "sleep", lambda _: pytest.fail("must not sleep"))
    stats = {"retries": 0, "timeouts": 0}
    token = policy.runtime.set(stats)
    try:
        response = SimpleNamespace(status_code=429, headers={"Retry-After": "60"})
        assert policy.request_with_retry(lambda: response) is response
    finally:
        policy.runtime.reset(token)
    assert stats["retries"] == 0


def test_yahoo_uses_shared_transport_and_keeps_http_count_opaque(monkeypatch, tmp_path):
    from finbotagents.dataflows.vendors.yahoo import valuation
    calls = []
    def fetch(url, params):
        calls.append(params["symbol"])
        return {"timeseries": {"result": []}}
    monkeypatch.setattr(valuation, "get_config", lambda: {"data_cache_dir": tmp_path})
    monkeypatch.setattr(valuation, "YfData", lambda: SimpleNamespace(get_raw_json=fetch))
    stats = {"http_requests": 0}
    token = policy.runtime.set(stats)
    try:
        valuation.get_company_pe_history("MU")
    finally:
        policy.runtime.reset(token)
    assert calls == ["MU"]
    assert stats["unmeasured_http"] is True


def test_deadline_caps_request_timeout(monkeypatch):
    monkeypatch.setattr(policy.time, 'monotonic', lambda: 100)
    token = policy.runtime.set({'deadline': 103})
    try:
        assert policy.remaining_timeout() == 3
    finally:
        policy.runtime.reset(token)


@pytest.mark.parametrize("budget,expected", [(0, 0), (14, 3)])
@pytest.mark.parametrize("failure", [503, requests.ConnectionError, requests.Timeout])
def test_request_exhaustion_preserves_last_result(monkeypatch, budget, expected, failure):
    sleeps = []
    monkeypatch.setattr(policy.time, "sleep", sleeps.append)
    response = SimpleNamespace(status_code=503, headers={})
    def request():
        if failure == 503:
            return response
        raise failure()
    stats = {"timeouts": 0, "retries": 0, "retry_budget": budget}
    token = policy.runtime.set(stats)
    try:
        if failure == 503:
            assert policy.request_with_retry(request) is response
        else:
            with pytest.raises(failure):
                policy.request_with_retry(request)
    finally:
        policy.runtime.reset(token)
    assert sleeps == [2, 4, 8][:expected]
    assert stats["retries"] == expected
    assert stats["timeouts"] == (expected + 1 if failure is requests.Timeout else 0)


@pytest.mark.parametrize("header", ["bad date", "Thu, 01 Jan 1970 00:00:00 GMT", "-3"])
def test_retry_after_invalid_or_expired(header):
    assert policy.retry_after(SimpleNamespace(headers={"Retry-After": header})) == 0


def test_quarterly_history_filters_bad_points_and_errors(monkeypatch):
    from datetime import date

    from finbotagents.dataflows.errors import VendorUnavailableError
    from finbotagents.dataflows.vendors.yahoo import valuation
    start, end = date(2025, 1, 1), date(2025, 12, 31)
    points = [None, {}, {"asOfDate": "invalid"},
              {"asOfDate": "2024-12-31", "reportedValue": {"raw": 8}},
              {"asOfDate": "2025-03-31", "reportedValue": {"raw": -1}},
              {"asOfDate": "2025-06-30", "reportedValue": {"raw": 20}}]
    series = {"result": [{"quarterlyPeRatio": points}]}
    monkeypatch.setattr(valuation, "yf_retry", lambda fn: {"timeseries": series})
    assert valuation._quarterly_pe("MU", start, end) == {"2025-06-30": 20}
    series["error"] = "unavailable"
    with pytest.raises(VendorUnavailableError):
        valuation._quarterly_pe("MU", start, end)


def test_timeout_cache_rejects_historical_and_missing_profiles(tmp_path, monkeypatch):
    from finbotagents.dataflows.vendors.yahoo import fundamentals
    monkeypatch.setattr(fundamentals, "get_config", lambda: {"data_cache_dir": tmp_path})
    monkeypatch.setattr(fundamentals, "get_current_date", lambda: "2026-12-17")
    assert fundamentals.cached_profile_on_timeout("MU", "2026-12-16", {}) is None
    assert fundamentals.cached_profile_on_timeout("MU", "2026-12-17", {}) is None


def test_sec_throttles_only_until_next_slot(monkeypatch):
    sleeps = []
    monkeypatch.setattr(policy, "_sec_next_request", 0)
    monkeypatch.setattr(policy, "time", SimpleNamespace(monotonic=lambda: 10, sleep=sleeps.append))
    policy.sec_rate_limit()
    policy.sec_rate_limit()
    assert sleeps == [pytest.approx(.11)]


@pytest.mark.parametrize("quarters", [True, 1, 2.5])
def test_pe_history_requires_two_or_more_whole_quarters(quarters):
    from datetime import date

    from finbotagents.dataflows.vendors.yahoo.valuation import _pe_window_start
    with pytest.raises(ValueError, match="pe_history_quarters"):
        _pe_window_start(date(2026, 12, 17), quarters)
