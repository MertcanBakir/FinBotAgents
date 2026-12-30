"""The whole graph, end to end, with scripted models and no network.

Analysts fetch their inputs through the vendor router,
the debates and managers run, and the decision is parsed and logged. This pins
the wiring: a restructure that drops a node, a tool or an edge fails here.
"""

from __future__ import annotations

from threading import Barrier, Lock

import pytest

from finbotagents.dataflows.config import get_config, run_config
from finbotagents.dataflows.vendors.yahoo import snapshot
from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.graph import trading_graph
from tests.support.offline_graph import (
    TEXT,
    TRADE_DATE,
    ScriptedModel,
    _Client,
    _graph,
    offline as offline,
)


@pytest.mark.unit
@pytest.mark.parametrize("analysts,quality", [
    (("market",), "complete"),
    (("market", "macro", "news", "fundamentals"), "partial"),
])
def test_standalone_service_runs_without_memory_or_cli_side_effects(tmp_path, monkeypatch, offline, analysts, quality):
    from uuid import uuid4

    from finbotagents.service.engine import AnalysisEngine
    from finbotagents.service.models import AnalysisRequest, LLMChoice, ServiceSettings

    user = uuid4()
    monkeypatch.setattr(trading_graph, "create_tier_client", lambda *a, **k: _Client(ScriptedModel()))
    before = get_config()
    settings = ServiceSettings(quick=LLMChoice(provider="chatgpt", model="gpt-5.6-sol"),
                               deep=LLMChoice(provider="chatgpt", model="gpt-5.6-sol"))
    result = AnalysisEngine(settings=settings).run(
        AnalysisRequest(ticker="NVDA", analysis_date=TRADE_DATE, analysis_horizon="long_12m", analysts=analysts), user_id=user)
    assert result.quality == quality, result.warning_codes
    assert not result.memory_saved
    if quality == "partial":
        assert any(code.startswith("UNAVAILABLE_EVIDENCE_") for code in result.warning_codes)
    assert result.final_rating == "Buy" and result.trade_action == "Buy"
    decision = next(s.content_markdown for s in result.sections if s.code == "final_assessment")
    assert result.analysis_horizon == "long_12m"
    assert "**Time Horizon**: Long (12 months)" in decision
    assert "Agent Çalışma İstatistikleri" not in decision
    assert "Market Analyst" not in decision
    assert before == get_config()


@pytest.mark.unit
@pytest.mark.smoke
def test_a_full_run_reaches_a_logged_decision(tmp_path, monkeypatch, offline):
    graph = _graph(tmp_path, monkeypatch, ScriptedModel())

    state, signal = graph.propagate("NVDA", TRADE_DATE)

    assert signal == state["final_rating"] == "Buy"
    for key in ("market_report", "macro_report", "news_report", "fundamentals_report",
                "investment_plan", "trader_investment_plan", "final_trade_decision"):
        assert state[key].strip(), key
    tool_methods = {"get_news", "get_global_news",
                    "get_macro_observations", "get_fundamentals",
                    "get_balance_sheet", "get_cashflow", "get_income_statement",
                    "get_insider_transactions",
                    "get_company_guidance", "get_analyst_price_targets", "get_industry_pe",
                    "get_company_pe_history", "ohlcv"}
    assert offline == tool_methods
    assert state["past_context"] == ""


@pytest.mark.unit
def test_failed_run_writes_no_decision_and_next_attempt_starts_fresh(tmp_path, monkeypatch, offline):
    model = ScriptedModel(fail_at=10)            # past the analysts, before the decision
    graph = _graph(tmp_path, monkeypatch, model)
    with pytest.raises(RuntimeError, match="provider unavailable"):
        graph.propagate("NVDA", TRADE_DATE)
    assert not list(tmp_path.rglob("full_states_log*.json"))
    calls_before = len(model.calls)

    _, signal = graph.propagate("NVDA", TRADE_DATE)

    assert signal == "Buy"
    retry_calls = len(model.calls) - calls_before
    full_run = ScriptedModel()
    _graph(tmp_path / "fresh", monkeypatch, full_run).propagate("NVDA", TRADE_DATE)
    assert retry_calls == len(full_run.calls)


@pytest.mark.unit
def test_a_graph_reused_across_runs_keeps_no_run_state(tmp_path, monkeypatch, offline):
    """A backtest reuses one graph over its whole grid; holding every run's full
    state would grow without bound."""
    graph = _graph(tmp_path, monkeypatch, ScriptedModel())
    for trade_date in ("2026-01-08", TRADE_DATE):
        graph.propagate("NVDA", trade_date)

    held = [v for v in vars(graph).values() if isinstance(v, dict) and TRADE_DATE in v]
    assert held == []
    assert len(list(tmp_path.glob("results/NVDA/FinBotAgentsStrategy_logs/*.json"))) == 2


@pytest.mark.unit
def test_the_analysts_run_at_the_same_time(tmp_path, monkeypatch, offline):
    from finbotagents.graph import setup

    expected = {'market', 'macro', 'news', 'fundamentals'}
    entered, finished = set(), set()
    rendezvous, lock = Barrier(len(expected)), Lock()

    def observe_analyst(name, factory):
        def create(llm):
            agent = factory(llm)

            def run(state):
                with lock:
                    entered.add(name)
                # A serial graph cannot release the barrier. The timeout only
                # bounds a broken test; elapsed time is never the assertion.
                rendezvous.wait(timeout=10)
                result = agent(state)
                with lock:
                    finished.add(name)
                return result

            return run

        return create

    for name in expected:
        factory_name = f'create_{name}_analyst'
        monkeypatch.setattr(setup, factory_name, observe_analyst(name, getattr(setup, factory_name)))

    bull_factory = setup.create_researcher

    def observe_research(llm, side, phase):
        agent = bull_factory(llm, side, phase)

        def run(state):
            with lock:
                assert finished == expected
            assert all(state[f'{name}_report'] for name in expected)
            return agent(state)

        return run

    monkeypatch.setattr(setup, 'create_researcher', observe_research)
    model = ScriptedModel()
    graph = _graph(tmp_path, monkeypatch, model)

    graph.propagate("NVDA", TRADE_DATE)

    assert entered == finished == expected


@pytest.mark.unit
def test_a_debug_run_prints_the_analysts_work_and_reaches_the_same_decision(tmp_path, monkeypatch, offline, capsys):
    """Debug mode prints analyst reports after their data has been collected."""
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), debug=True)

    state, signal = graph.propagate("NVDA", TRADE_DATE)

    assert signal == "Buy"
    assert state["market_report"].strip() and state["fundamentals_report"].strip()
    printed = capsys.readouterr().out
    assert TEXT in printed


@pytest.mark.unit
def test_each_report_streams_as_soon_as_its_analyst_files_it(tmp_path, monkeypatch, offline):
    """The main state takes the analysts' reports only when the slowest one is
    done; the CLI shows each report, and stops each clock, as it lands."""
    graph = _graph(tmp_path, monkeypatch, ScriptedModel())
    reports = ("market_report", "macro_report", "news_report", "fundamentals_report")

    first = next(state for _, state in graph.stream_run(graph.create_run_state("NVDA", TRADE_DATE),
                                                        **graph.propagator.get_graph_args())
                 if state and any(state.get(k) for k in reports))

    assert sum(bool(first.get(k)) for k in reports) == 1


@pytest.mark.unit
def test_graph_construction_isolates_settings(tmp_path, monkeypatch):
    before = get_config()
    vendors = {"get_news": "alpha_vantage"}
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), tool_vendors=vendors)
    assert get_config() == before
    vendors.clear()
    assert graph.config["tool_vendors"] == {"get_news": "alpha_vantage"}


@pytest.mark.unit
def test_a_streamed_run_reads_its_own_graph_config(tmp_path, monkeypatch, offline):
    """CLI preparation and tools use the graph settings, even between caller operations."""
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), output_language="French")
    with run_config({"output_language": "German"}):
        def resolve(*args):
            assert get_config()["output_language"] == "French"
            return "NVDA"

        monkeypatch.setattr(graph, "resolve_instrument_context", resolve)
        state = graph.create_run_state("NVDA", TRADE_DATE)
        assert get_config()["output_language"] == "German"
        seen = []
        load = snapshot.load_ohlcv
        monkeypatch.setattr(snapshot, "load_ohlcv",
                            lambda *a, **k: seen.append(get_config()["output_language"]) or load(*a, **k))

        between = [get_config()["output_language"]
                   for _ in graph.stream_run(state, **graph.propagator.get_graph_args())]

        assert seen and set(seen) == {"French"}
        assert set(between) == {"German"}


@pytest.mark.parametrize("debug", [False, True])
def test_agent_stats_cover_parallel_nodes_tools_and_reset(tmp_path, monkeypatch, offline, debug):
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), debug=debug)
    state, _ = graph.propagate("NVDA", TRADE_DATE)
    rows = {r["agent"]: r for r in state["agent_stats"]}
    assert set(rows) == {
        "Market Analyst", "Macro Analyst", "News Analyst", "Fundamentals Analyst",
        "Bull Researcher", "Bear Researcher", "Research Manager", "Trader",
        "Central Memory",
    }
    for row in rows.values():
        assert row["status"] == "completed"
        assert row["duration_seconds"] >= 0
    market = rows["Market Analyst"]
    assert market["llm_calls"] == 1
    assert market["usage_missing"] == 1
    assert market["tools"] == {}
    assert market["data_accesses"] == {"market_price_history": 1}
    for analyst, count in (("Market", 1), ("News", 2), ("Macro", 7)):
        perf = rows[f"{analyst} Analyst"]["analyst_performance"]
        assert perf["collection_seconds"] > 0
        assert perf["llm_seconds"] > 0
        assert len(perf["sources"]) == count
        assert all(source["duration_seconds"] >= 0 for source in perf["sources"].values())
    assert rows["Macro Analyst"]["tools"] == {}
    assert rows["Macro Analyst"]["llm_calls"] == 1
    assert rows["Macro Analyst"]["data_accesses"] == {
        "get_macro_observations": 6, "get_global_news": 1,
    }
    fundamentals = rows["Fundamentals Analyst"]
    assert fundamentals["llm_calls"] == 1
    assert fundamentals["tools"] == {}
    assert fundamentals["data_accesses"] == {
        "get_fundamentals": 1,
        "get_income_statement": 1,
        "get_balance_sheet": 1,
        "get_cashflow": 1,
        "get_company_guidance": 1,
        "get_analyst_price_targets": 1,
        "get_industry_pe": 1,
        "get_company_pe_history": 1,
    }
    news = rows["News Analyst"]
    assert news["llm_calls"] == 1
    assert news["tools"] == {}
    assert news["data_accesses"] == {
        "get_news": 1, "get_insider_transactions": 1,
    }
    assert rows["Macro Analyst"]["data_outcomes"]["FRED cpi"] == "received"
    assert len(news["data_outcomes"]) == 4
    assert rows["Bull Researcher"]["llm_calls"] == 3
    # Reusing a graph must not carry measurements from the previous run.
    again, _ = graph.propagate("NVDA", TRADE_DATE)
    next_rows = {r["agent"]: r for r in again["agent_stats"]}
    assert next_rows["Market Analyst"]["llm_calls"] == market["llm_calls"]


def test_trader_finishes_the_run_without_a_separate_risk_team(tmp_path, monkeypatch, offline):
    graph = _graph(tmp_path, monkeypatch, ScriptedModel())
    state, _ = graph.propagate("NVDA", TRADE_DATE)
    assert state["trader_investment_plan"]
    assert state["final_trade_decision"]
    assert "risk_debate_state" not in state
    agents = {row["agent"] for row in state["agent_stats"]}
    assert "Portfolio Manager" not in agents
    assert not agents.intersection({"Aggressive Analyst", "Conservative Analyst", "Neutral Analyst"})


def test_agent_stats_accumulate_real_debate_rounds(tmp_path, monkeypatch, offline):
    graph = _graph(tmp_path, monkeypatch, ScriptedModel(), max_debate_rounds=2)
    state, _ = graph.propagate("NVDA", TRADE_DATE)
    rows = {r["agent"]: r for r in state["agent_stats"]}
    for agent in ("Bull Researcher", "Bear Researcher"):
        assert rows[agent]["llm_calls"] == 5
        assert len(rows[agent]["runs"]) == 5


@pytest.mark.unit
@pytest.mark.parametrize("settings", [{}, {"analysis_horizon": "invalid"}])
def test_graph_rejects_missing_or_invalid_horizon_before_constructing_clients(monkeypatch, settings):
    monkeypatch.setattr(trading_graph, "create_tier_client", lambda *a, **k: pytest.fail("Client constructed"))
    config = {**DEFAULT_CONFIG, **settings}
    with pytest.raises(ValueError, match="Choose an analysis horizon"):
        trading_graph.FinBotAgentsGraph(config=config)


@pytest.mark.parametrize("rounds", [0, 6, True])
def test_graph_setup_rejects_invalid_research_rounds(rounds):
    from finbotagents.graph.setup import GraphSetup

    setup = GraphSetup(ScriptedModel(), ScriptedModel(), max_debate_rounds=rounds)
    with pytest.raises(ValueError, match="max_debate_rounds must be between 1 and 5"):
        setup.setup_graph()


def test_graph_setup_ends_after_trader():
    from finbotagents.graph.setup import GraphSetup

    graph = GraphSetup(ScriptedModel(), ScriptedModel()).setup_graph()
    assert {(source, target) for source, target in graph.edges if source == "Trader"} == {
        ("Trader", "__end__")
    }
