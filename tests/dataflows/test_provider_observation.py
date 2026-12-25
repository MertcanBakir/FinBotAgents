from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from finbotagents.dataflows import router
from finbotagents.dataflows.fundamentals_runtime import runtime
from finbotagents.dataflows.vendors import sec_edgar as sec
from finbotagents.dataflows.vendors.yahoo import ohlcv, timing


@pytest.fixture
def metrics():
    item = {"http_requests": 0, "cache_hit": 0, "cache_miss": 0, "retries": 0}
    token = runtime.set(item)
    try:
        yield item
    finally:
        runtime.reset(token)


def test_sec_cache_accounting(metrics, tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "get_config", lambda: {"data_cache_dir": tmp_path})
    monkeypatch.setattr(sec, "remaining_timeout", lambda: 2)
    monkeypatch.setattr(sec, "sec_rate_limit", Mock())
    monkeypatch.setattr(sec, "_user_agent", lambda: "test")
    response = sec.requests.Response()
    response.status_code = 200
    response._content = b'{"key": 2}'
    response.history = [object()]
    get = Mock(return_value=response)
    monkeypatch.setattr(sec.requests, "get", get)
    for _ in range(2):
        assert sec._cached_json("https://example.invalid", "facts") == {"key": 2}
    get.assert_called_once()
    assert metrics["cache_hit"] == metrics["cache_miss"] == 1
    assert metrics["http_requests"] == 2


@pytest.mark.parametrize(
    "reply",
    [
        "DATA_UNAVAILABLE: timeout",
        {"error": "missing"},
        {"guidance_unavailable": "no guidance"},
        {"price": 5},
    ],
)
def test_fallback_measurement(monkeypatch, metrics, reply):
    failures = [
        router.VendorUnavailableError("busy"),
        router.VendorNotConfiguredError("missing"),
        router.NoMarketDataError("X"),
        RuntimeError(),
        RuntimeError(),
    ]
    chain = {str(i): Mock(side_effect=e) for i, e in enumerate(failures)}
    chain["last"] = Mock(return_value=reply)
    monkeypatch.setitem(router.VENDOR_METHODS, "get_fundamentals", chain)
    monkeypatch.setattr(router, "get_vendor", lambda *_: "default")
    assert router.route_to_vendor("get_fundamentals") == reply
    assert sum(k.startswith("get_fundamentals:") for k in metrics["queries"]) == 6
    if "price" in reply:
        assert metrics["providers"]["get_fundamentals"] == {"provider": "last", "fallback": True}
    else:
        assert sum(f["method"] == "get_fundamentals" for f in metrics["provider_failures"]) == 6


def test_missing_routes(monkeypatch):
    with pytest.raises(ValueError, match="category"):
        router.get_category_for_method("__missing__")
    assert router.get_vendor("missing") == "default"
    monkeypatch.delitem(router.VENDOR_METHODS, "get_fundamentals")
    with pytest.raises(ValueError, match="not supported"):
        router.route_to_vendor("get_fundamentals")


@pytest.mark.parametrize(
    "index",
    [
        pd.DatetimeIndex(["2024-01-01"]),
        pd.Index(["2024-01-01"], name="Datetime"),
        pd.Index(["2024-01-01"], name="date"),
        pd.Index(["bad"]),
        pd.Index(["bad"], name="other"),
    ],
)
def test_ohlcv_date_recovery(index):
    data = pd.DataFrame({"Close": [2]}, index=index)
    dates = ohlcv._coerce_ohlcv_dates(data)
    ohlcv._assert_ohlcv_not_stale(data, "invalid", "TEST")
    if str(index[0]).startswith("bad"):
        assert dates.empty
        ohlcv._assert_ohlcv_not_stale(data, "2026-01-01", "TEST")
    else:
        assert dates.iloc[0] == pd.Timestamp("2024-01-01")


@pytest.mark.parametrize("n,interval", [(0, "1d"), (1, "1h")])
def test_bad_daily_window(n, interval):
    with pytest.raises(ValueError, match="daily"):
        ohlcv.load_ohlcv("TEST", "2026-01-01", history_rows=n, interval=interval)


def test_profile_callback_replays_nested_requests(monkeypatch):
    # Python suppresses tracing inside a profiler. Feed events explicitly to
    # verify nested phases, unmatched returns and missing curl timing fields.
    profiles = []
    monkeypatch.setattr(
        timing, "sys", SimpleNamespace(getprofile=lambda: None, setprofile=profiles.append)
    )

    def frame(module, name, **values):
        return SimpleNamespace(
            f_code=SimpleNamespace(co_name=name), f_globals={"__name__": module}, f_locals=values
        )

    item = {}
    with timing.observe_yahoo(item):
        emit = profiles[0]
        lock = __import__("threading").Lock()
        session = frame(
            "yfinance.data", "_get_cookie_and_crumb", self=SimpleNamespace(_cookie_lock=lock)
        )
        emit(session, "call", None)
        emit(session, "c_call", lock.acquire)
        emit(session, "c_return", lock.acquire)
        emit(session, "c_return", lock.acquire)
        emit(session, "c_call", lock.release)
        emit(session, "c_exception", None)
        emit(frame("other", "request"), "call", None)
        emit(session, "exception", None)
        emit(frame("other", "other"), "call", None)
        for phase, module in [
            ("_get_cookie_basic", "requests.sessions"),
            ("_get_crumb_csrf", "curl_cffi.requests.session"),
        ]:
            outer = frame("yfinance.data", phase)
            req = frame(module, "request")
            response = SimpleNamespace(status_code=200, headers={})
            emit(outer, "call", None)
            emit(req, "call", None)
            if module.startswith("curl"):
                emit(frame(module, "_parse_response", c=None), "return", response)
            emit(req, "return", response)
            emit(req, "return", response)
            emit(outer, "return", None)
            emit(outer, "return", None)
        emit(session, "return", None)
    assert item["http_requests"] == len(item["http_details"]) == 2
    assert set(item["yahoo_seconds"]) == {"session", "session_lock_wait", "crumb", "cookie"}
