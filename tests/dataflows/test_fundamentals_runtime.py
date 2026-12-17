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
