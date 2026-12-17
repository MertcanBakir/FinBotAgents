import json
from datetime import UTC, datetime, timedelta

import pytest
import requests

from finbotagents.agents.analyst_support.fundamentals.evidence import _result_status
from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.fundamentals_runtime import runtime
from finbotagents.dataflows.vendors.yahoo import fundamentals as yahoo


@pytest.fixture
def profile_env(monkeypatch, tmp_path):
    monkeypatch.setattr(yahoo, "get_config", lambda: {"data_cache_dir": str(tmp_path)})
    monkeypatch.setattr(yahoo, "get_current_date", lambda: "2026-12-16")
    monkeypatch.setattr(yahoo, "withhold_live_profile", lambda *args: None)
    stats = {"retries": 0, "timeouts": 0, "http_requests": 0, "cache_hit": 0, "cache_miss": 0}
    token = runtime.set(stats)
    yield stats
    runtime.reset(token)


def test_complete_profile_cache_fallback_and_attribution(monkeypatch, profile_env):
    info = {"currency": "USD", "marketCap": 100, "trailingPE": 10, "forwardPE": 8}
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: info)
    yahoo.get_fundamentals("MU", "2026-12-16")
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: (_ for _ in ()).throw(VendorUnavailableError("timeout")))
    result = yahoo.get_fundamentals("MU", "2026-12-16")
    assert "cached observation" in result and "2026-12-16" in result and "PE Ratio (TTM): 10" in result
    assert profile_env["cache_hit"] == 1


@pytest.mark.parametrize("offset,day", [(-86401, "2026-12-16"), (60, "2026-12-16"), (0, "2026-12-17")])
def test_invalid_cached_profile_rejected(monkeypatch, profile_env, offset, day):
    path = yahoo._profile_path("MU")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"symbol": "MU", "observed_on": day, "saved_at": (datetime.now(UTC) + timedelta(seconds=offset)).isoformat(), "info": {"currency": "USD", "marketCap": 1, "trailingPE": 1, "forwardPE": 1}}))
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: (_ for _ in ()).throw(VendorUnavailableError("timeout")))
    with pytest.raises(VendorUnavailableError):
        yahoo.get_fundamentals("MU", "2026-12-16")


def test_incomplete_profile_is_not_cached(monkeypatch, profile_env):
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: {"currency": "USD", "marketCap": 1})
    yahoo.get_fundamentals("MU", "2026-12-16")
    assert not yahoo._profile_path("MU").exists()


@pytest.mark.parametrize("value", [None, {}, "", "DATA_UNAVAILABLE: down", "NO_DATA_AVAILABLE: empty", {"unavailable": "bad"}])
def test_unavailable_results_are_not_success(value):
    assert _result_status(value) == "unavailable"


def test_success_after_retry(monkeypatch, profile_env):
    from finbotagents.dataflows.vendors.yahoo import common
    monkeypatch.setattr(common.time, "sleep", lambda _: None)
    calls = []
    def fetch():
        calls.append(1)
        if len(calls) == 1:
            raise requests.Timeout()
        return {"ok": True}
    assert common.yf_retry(fetch) == {"ok": True}
    assert profile_env["retries"] == 1
    assert profile_env["timeouts"] == 1


def test_exhausted_retries_report_error(monkeypatch, profile_env):
    from finbotagents.dataflows.vendors.yahoo import common
    monkeypatch.setattr(common.time, "sleep", lambda _: None)
    with pytest.raises(VendorUnavailableError):
        common.yf_retry(lambda: (_ for _ in ()).throw(requests.Timeout()), max_retries=1)
    assert profile_env["retries"] == 1 and profile_env["timeouts"] == 2


def test_sec_and_fmp_count_real_requests_once(monkeypatch, profile_env):
    from types import SimpleNamespace

    from finbotagents.dataflows.vendors import fmp, sec_edgar
    response = SimpleNamespace(status_code=200, headers={}, json=lambda: [], raise_for_status=lambda: None)
    calls = []
    monkeypatch.setattr(sec_edgar, "sec_rate_limit", lambda: None)
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: calls.append(args[0]) or response)
    sec_edgar._request("https://example.test/sec")
    fmp._rows("example", "key")
    assert len(calls) == profile_env["http_requests"] == 2


def test_sec_cache_hit_does_not_count_http(monkeypatch, profile_env, tmp_path):
    from finbotagents.dataflows.vendors import sec_edgar
    monkeypatch.setattr(sec_edgar, "get_config", lambda: {"data_cache_dir": str(tmp_path)})
    path = tmp_path / "sec_edgar" / "facts.json"
    path.parent.mkdir()
    path.write_text('{"facts": {}}')
    assert sec_edgar._cached_json("https://example.test", "facts.json") == {"facts": {}}
    assert profile_env["http_requests"] == 0 and profile_env["cache_hit"] == 1


def test_expired_deadline_blocks_yahoo_http(monkeypatch, profile_env):
    import time

    from finbotagents.dataflows.vendors.yahoo import common
    calls = []
    profile_env["deadline"] = time.monotonic() - 1
    with pytest.raises(VendorUnavailableError):
        common.yf_retry(lambda: calls.append(1))
    assert calls == [] and profile_env["http_requests"] == 0


def test_partial_profile_uses_complete_cache_without_mixing_prices(monkeypatch, profile_env):
    complete = {"currency": "USD", "marketCap": 100, "trailingPE": 10, "forwardPE": 8}
    yahoo._write_profile("MU", complete, "2026-12-16")
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: {"longName": "Micron", "marketCap": 120})
    result = yahoo.get_fundamentals("MU", "2026-12-16")
    assert "cached observation" in result and "PE Ratio (TTM): 10" in result
    assert "Market Cap: 100 USD" in result
    assert profile_env["cache_hit"] == 1


def test_partial_profile_without_cache_is_reported(monkeypatch, profile_env):
    from finbotagents.agents.analyst_support.fundamentals import evidence
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: {"longName": "Micron"})
    def route(method, *args, **kwargs):
        if method == "get_fundamentals":
            return yahoo.get_fundamentals("MU", "2026-12-16")
        return "data"
    monkeypatch.setattr(evidence.tools, "route_to_vendor", route)
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-12-16"})
    assert "Micron" in result["sources"]["get_fundamentals"]
    assert result["performance"]["sources"]["get_fundamentals"]["status"] == "partial"


def test_identity_lookup_seeds_first_run_fallback(monkeypatch, profile_env):
    complete = {"currency": "USD", "marketCap": 100, "trailingPE": 10, "forwardPE": 8}
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: complete)
    assert yahoo.get_company_profile("MU") == complete
    def outage(_):
        raise VendorUnavailableError("timeout")
    monkeypatch.setattr(yahoo, "yf_retry", outage)
    result = yahoo.get_fundamentals("MU", "2026-12-16")
    assert "cached observation" in result and "Forward PE: 8" in result
    assert profile_env["profile_cache"]["observed_on"] == "2026-12-16"
    with pytest.raises(VendorUnavailableError):
        yahoo.get_fundamentals("NVDA", "2026-12-16")


def test_standard_session_still_uses_cache_at_collection_deadline(monkeypatch, profile_env):
    from threading import Event

    from finbotagents.agents.analyst_support.fundamentals import evidence

    day = "2026-12-16"
    yahoo._write_profile("MU", {"currency": "USD", "marketCap": 100, "trailingPE": 10, "forwardPE": 8}, day)
    release = Event()
    finished = Event()

    def route(method, *args, **kwargs):
        if method != "get_fundamentals":
            return "data"
        try:
            return yahoo.get_fundamentals("MU", day)
        finally:
            finished.set()

    monkeypatch.setattr(evidence.tools, "route_to_vendor", route)
    monkeypatch.setattr(evidence, "TASK_DEADLINE_SECONDS", 0.1)
    monkeypatch.setattr(yahoo, "yf_retry", lambda _: release.wait(3) and {"longName": "Micron"})
    try:
        result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": day})
        assert not finished.is_set()
        assert "cached observation" in result["sources"]["get_fundamentals"]
        assert result["profile"]["fields"]["currency"] == "USD"
        metrics = result["performance"]["sources"]["get_fundamentals"]
        assert metrics["timeouts"] == metrics["cache_hit"] == 1
        assert metrics["status"] == "success"
    finally:
        release.set()
        assert finished.wait(2)


def test_parallel_identity_reuse_and_daily_history(monkeypatch, profile_env, tmp_path):
    from types import SimpleNamespace

    from finbotagents.agents.analyst_support.fundamentals import evidence
    from finbotagents.dataflows.config import run_config
    from finbotagents.dataflows.vendors.yahoo import outlook, valuation
    day = "2026-12-16"
    monkeypatch.setattr(outlook, "get_current_date", lambda: day)
    calls = []
    def history(url, **kwargs):
        calls.append("history")
        return {"timeseries": {"result": [{"quarterlyPeRatio": [
            {"asOfDate": "2026-09-30", "reportedValue": {"raw": 20}},
            {"asOfDate": "2026-06-30", "reportedValue": {"raw": 30}},
        ]}]}}
    monkeypatch.setattr(valuation, "YfData", lambda: SimpleNamespace(get_raw_json=history))
    def ticker(symbol):
        calls.append(symbol)
        return SimpleNamespace(info={"currency": "USD", "marketCap": 100, "forwardPE": 7,
                                     "currentPrice": 100, "targetMedianPrice": 120, "targetMeanPrice": 119,
                                     "targetLowPrice": 80, "targetHighPrice": 150})
    monkeypatch.setattr(yahoo.yf, "Ticker", ticker)
    def route(method, symbol, date, *args, **kwargs):
        impl = {"get_fundamentals": yahoo.get_fundamentals,
                "get_analyst_price_targets": outlook.get_analyst_price_targets,
                "get_company_pe_history": valuation.get_company_pe_history}.get(method)
        return impl(symbol, date) if impl else "data"
    monkeypatch.setattr(evidence.tools, "route_to_vendor", route)
    state = {"company_of_interest": "TTWO", "trade_date": day}
    with run_config({"data_cache_dir": str(tmp_path)}):
        yahoo.get_company_profile("TTWO")
        first = evidence.collect_fundamentals_evidence(state)
        second = evidence.collect_fundamentals_evidence(state)
        assert "unavailable" in valuation.get_company_pe_history("TTWO", "2026-12-15")
        assert not yahoo.recent_identity_profile("AMZN", day)
    assert calls == ["TTWO", "history"]
    assert "Forward PE: 7" in first["sources"]["get_fundamentals"]
    assert first["sources"]["get_analyst_price_targets"]["median_vs_reference_pct"] == 20
    assert first["performance"]["sources"]["company_history"]["cache_miss"] == 1
    assert second["performance"]["sources"]["company_history"]["cache_hit"] == 1
    assert first["sources"] == second["sources"]


def test_empty_profile_reports_canonical_symbol(monkeypatch):
    from finbotagents.dataflows.vendors.yahoo import fundamentals
    calls = []
    monkeypatch.setattr(fundamentals, "raise_for_empty", lambda *args: calls.append(args))
    fundamentals._format_profile("MU", {"trailingPegRatio": None}, "2026-12-17", False, None)
    assert calls == [("MU", "MU", "fundamental fields")]
