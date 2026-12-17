import contextlib
from contextvars import ContextVar
from threading import Barrier
from types import SimpleNamespace

from finbotagents.agents.analyst_support.fundamentals import evidence
from finbotagents.dataflows.vendors import sec_edgar


def test_parallel_groups_preserve_context_and_isolate_errors(monkeypatch):
    marker = ContextVar("test_marker", default=None)
    barrier = Barrier(6, timeout=3)
    names = ("get_fundamentals", "get_income_statement", "get_balance_sheet", "get_cashflow",
             "get_company_guidance", "get_analyst_price_targets", "get_valuation_benchmarks")
    first = {names[0], names[1], names[4], names[5]}

    def make_tool(name):
        def fetch(**kwargs):
            assert marker.get() == "propagated"
            if name in first:
                barrier.wait()
            if name == "get_balance_sheet":
                raise RuntimeError("failure")
            return {} if name == "get_valuation_benchmarks" else name
        return SimpleNamespace(name=name, func=fetch)

    for name in names:
        monkeypatch.setattr(evidence.tools, name, make_tool(name))
    def benchmark(*args):
        assert marker.get() == "propagated"
        barrier.wait()
        return {}
    monkeypatch.setattr(evidence.tools, "route_to_vendor", benchmark)
    token = marker.set("propagated")
    try:
        result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-01-01"})
    finally:
        marker.reset(token)
    assert result["errors"] == {"get_balance_sheet": "provider_error", "get_company_pe_history": "provider_error", "get_industry_pe": "provider_error"}
    assert result["sources"]["get_cashflow"] == "get_cashflow"


def test_company_facts_cache_is_scoped_to_context(monkeypatch):
    calls = []
    monkeypatch.setattr(sec_edgar, "cik_for", lambda ticker: "0000000001")
    monkeypatch.setattr(sec_edgar, "_cached_json", lambda *args: calls.append(args) or {"facts": {}})
    token = sec_edgar.company_facts_cache.set({})
    try:
        for kind in ("income_statement", "balance_sheet", "cashflow"):
            with contextlib.suppress(sec_edgar.NoMarketDataError):
                sec_edgar._statement(kind, "MU", "quarterly", "2026-01-01", kind)
    finally:
        sec_edgar.company_facts_cache.reset(token)
    assert len(calls) == 1


def test_targets_use_captured_profile_currency(monkeypatch):
    names = ("get_fundamentals", "get_income_statement", "get_balance_sheet", "get_cashflow",
             "get_company_guidance", "get_analyst_price_targets", "get_valuation_benchmarks")
    for name in names:
        def fetch(name=name, **kwargs):
            if name == "get_fundamentals":
                evidence.profile_capture.get().update({"fields": {"currency": "USD"}})
            if name == "get_analyst_price_targets":
                return {"current": 100, "median": 120, "target_currency": None}
            return "data"
        monkeypatch.setattr(evidence.tools, name, SimpleNamespace(name=name, func=fetch))
    monkeypatch.setattr(evidence.tools, "route_to_vendor", lambda *args: {})
    monkeypatch.setattr(evidence, "compare_pe_benchmarks", lambda *args: {})
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-01-01"})
    targets = result["sources"]["get_analyst_price_targets"]
    assert targets["target_currency"] == "USD"
    assert targets["median_vs_reference_pct"] == 20


def test_deadline_does_not_lose_other_groups(monkeypatch):
    import time
    names = ("get_fundamentals", "get_income_statement", "get_balance_sheet", "get_cashflow",
             "get_company_guidance", "get_analyst_price_targets", "get_valuation_benchmarks")
    for name in names:
        def fetch(name=name, **kwargs):
            if name == "get_fundamentals":
                time.sleep(0.15)
            return "received"
        monkeypatch.setattr(evidence.tools, name, SimpleNamespace(name=name, func=fetch))
    monkeypatch.setattr(evidence, "TASK_DEADLINE_SECONDS", 0.03)
    monkeypatch.setattr(evidence.tools, "route_to_vendor", lambda *args: {"value": 1})
    monkeypatch.setattr(evidence, "compare_pe_benchmarks", lambda *args: {})
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-01-01"})
    assert result["performance"]["sources"]["get_fundamentals"]["status"] == "timeout"
    assert result["sources"]["get_company_guidance"] == "received"
    assert result["errors"]["get_fundamentals"] == "timeout"


def test_router_sentinel_counts_as_failure(monkeypatch):
    names = ("get_fundamentals", "get_income_statement", "get_balance_sheet", "get_cashflow",
             "get_company_guidance", "get_analyst_price_targets", "get_valuation_benchmarks")
    for name in names:
        monkeypatch.setattr(evidence.tools, name, SimpleNamespace(name=name, func=lambda **kwargs: "DATA_UNAVAILABLE: timeout"))
    monkeypatch.setattr(evidence.tools, "route_to_vendor", lambda *args: {"value": 1})
    monkeypatch.setattr(evidence, "compare_pe_benchmarks", lambda *args: {})
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-01-01"})
    assert result["performance"]["sources"]["get_fundamentals"]["status"] == "unavailable"
    assert result["performance"]["source_errors"] == 6


def test_targets_survive_unavailable_profile_without_assuming_currency(monkeypatch):
    names = ("get_fundamentals", "get_income_statement", "get_balance_sheet", "get_cashflow",
             "get_company_guidance", "get_analyst_price_targets", "get_valuation_benchmarks")
    for name in names:
        def fetch(name=name, **kwargs):
            if name == "get_fundamentals":
                return "DATA_UNAVAILABLE: Yahoo timeout"
            if name == "get_analyst_price_targets":
                return {"current": 100, "median": 120, "quote_currency": None}
            return "data"
        monkeypatch.setattr(evidence.tools, name, SimpleNamespace(name=name, func=fetch))
    monkeypatch.setattr(evidence.tools, "route_to_vendor", lambda *args: {"value": 1})
    monkeypatch.setattr(evidence, "compare_pe_benchmarks", lambda *args: {})
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-01-01"})
    targets = result["sources"]["get_analyst_price_targets"]
    assert targets["median"] == 120 and targets["target_currency"] is None
    assert "median_vs_reference_pct" not in targets
    assert result["performance"]["sources"]["get_fundamentals"]["status"] == "unavailable"


def test_yahoo_tasks_serialize_in_agent_snapshot(monkeypatch):
    """Use real ticker/session construction without making external requests."""
    import json

    from finbotagents.agent_stats import AgentStatsHandler, render_agent_stats
    from finbotagents.dataflows.vendors.yahoo import common

    clients = []
    simultaneous = Barrier(3, timeout=3)
    def route(method, *args, **kwargs):
        if method in {"get_fundamentals", "get_company_pe_history", "get_analyst_price_targets"}:
            def fetch():
                clients.append(common.yf.Ticker("MU"))
                simultaneous.wait()
            common.yf_retry(fetch)
        if method == "get_analyst_price_targets":
            return {"current": 100, "median": 120}
        return "data"

    monkeypatch.setattr(evidence.tools, "route_to_vendor", route)
    result = evidence.collect_fundamentals_evidence({"company_of_interest": "MU", "trade_date": "2026-12-16"})
    handler = AgentStatsHandler()
    handler.on_chain_start({}, {}, run_id="run", metadata={"langgraph_node": "Fundamentals Analyst"})
    handler.fundamentals_performance("run", result["performance"])
    handler.on_chain_end({}, run_id="run")
    rows = json.loads(json.dumps(handler.snapshot(), allow_nan=False))
    assert "get_fundamentals" in render_agent_stats(rows)
    assert len(clients) == 3
    assert len({id(client._data) for client in clients}) == 1
    assert "HTTP: N/A" in render_agent_stats(rows)
    assert all(result["performance"]["sources"][key]["status"] == "success"
               for key in ("get_fundamentals", "get_analyst_price_targets", "company_history"))


def test_currency_from_same_day_instrument_identity(monkeypatch):
    from finbotagents.agents import context
    from finbotagents.dataflows.date_window import get_current_date

    def route(method, *args, **kwargs):
        if method == "get_analyst_price_targets":
            return {"current": 100, "median": 120}
        return "DATA_UNAVAILABLE: profile timeout"

    monkeypatch.setattr(evidence.tools, "route_to_vendor", route)
    monkeypatch.setattr(context, "get_company_profile", lambda symbol: {"currency": "EUR", "financialCurrency": "USD"})
    identity = context._identity.__wrapped__("MU")
    state = {"company_of_interest": "MU", "trade_date": get_current_date(), "instrument_identity": identity}
    def targets():
        return evidence.collect_fundamentals_evidence(state)["sources"]["get_analyst_price_targets"]
    result = targets()
    assert result["target_currency"] == "EUR"
    assert result["median_vs_reference_pct"] == 20
    identity["quote_currency"] = "GBp"
    assert "median_vs_reference_pct" not in targets()
    identity["quote_currency"] = "EUR"
    state["trade_date"] = "2000-01-01"
    assert targets()["target_currency"] is None
