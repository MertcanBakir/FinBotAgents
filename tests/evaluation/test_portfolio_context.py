"""Portfolio file parsing and isolation from the analysis graph."""

from __future__ import annotations

import json

import pytest

from finbotagents.portfolio import PortfolioContext, load_portfolio

HOLDING = {
    "cash": 25000.0,
    "currency": "USD",
    "positions": [
        {"ticker": "AAPL", "quantity": 120, "average_price": 150.0},
        {"ticker": "MSFT", "quantity": 10},
    ],
}


@pytest.mark.unit
def test_position_in_the_analyzed_instrument_leads_the_render():
    text = PortfolioContext.model_validate(HOLDING).render("AAPL")
    assert "120" in text and "150" in text
    assert "MSFT" in text and "25,000" in text and "USD" in text


@pytest.mark.unit
def test_flat_book_says_no_position_rather_than_omitting_it():
    text = PortfolioContext.model_validate({"cash": 1000.0, "positions": []}).render("AAPL")
    assert "No current position in AAPL" in text


@pytest.mark.unit
def test_a_ticker_held_under_another_spelling_is_matched():
    text = PortfolioContext.model_validate({"positions": [{"ticker": "aapl", "quantity": 5}]}).render("AAPL")
    assert "No current position" not in text and "5" in text


@pytest.mark.unit
@pytest.mark.parametrize("held, analyzed, canonical", [
    ("BTCUSDT", "BTC-USD", "BTC-USD"),
    ("XAUUSD+", "GC=F", "GC=F"),
    ("700.HK", "0700.HK", "0700.HK"),
    ("0700.HK", "700.HK", "0700.HK"),
])
def test_a_holding_under_a_broker_alias_is_the_analyzed_instrument(held, analyzed, canonical):
    book = PortfolioContext.model_validate({"positions": [{"ticker": held, "quantity": 2}, {"ticker": "ethusdt", "quantity": 1}]})
    text = book.render(analyzed)
    assert f"Current position in {canonical}: 2 units" in text
    assert "Other positions: ETHUSDT 1" in text   # as listed


@pytest.mark.unit
def test_load_rejects_a_malformed_file_with_a_clear_error(tmp_path):
    bad = tmp_path / "p.json"
    bad.write_text(json.dumps({"positions": [{"quantity": 5}]}))
    with pytest.raises(ValueError, match="portfolio"):
        load_portfolio(bad)


@pytest.mark.unit
def test_one_instrument_held_under_two_spellings_shows_both_holdings():
    book = PortfolioContext.model_validate({"positions": [
        {"ticker": "BTCUSDT", "quantity": 1}, {"ticker": "BTC-USD", "quantity": 2}]})
    text = book.render("BTC-USD")
    assert "Current position in BTC-USD: 1 units (listed as BTCUSDT)" in text
    assert "Current position in BTC-USD: 2 units" in text and "Other positions" not in text


@pytest.mark.unit
def test_a_holding_keeps_the_instrument_it_was_listed_as():
    # WTI is also an alias of crude oil futures; listed beside AAPL it is the stock as written.
    text = PortfolioContext.model_validate({"positions": [{"ticker": "WTI", "quantity": 100}]}).render("AAPL")
    assert "Other positions: WTI 100" in text and "CL=F" not in text


@pytest.mark.unit
@pytest.mark.parametrize("book", [
    '{"cash": NaN}',
    '{"positions": [{"ticker": "AAPL", "quantity": Infinity}]}',
    '{"positions": [{"ticker": "AAPL", "quantity": 1, "average_price": "nan"}]}',
])
def test_load_rejects_a_number_that_is_not_finite(tmp_path, book):
    # Python's json writes NaN and Infinity, and they would reach the agents as "nan units".
    bad = tmp_path / "p.json"
    bad.write_text(book)
    with pytest.raises(ValueError, match="portfolio"):
        load_portfolio(bad)


@pytest.mark.unit
def test_load_reads_a_valid_file(tmp_path):
    good = tmp_path / "p.json"
    good.write_text(json.dumps(HOLDING))
    assert load_portfolio(good).positions[0].ticker == "AAPL"


# --- threading through the graph --------------------------------------------

def _bare_graph(tmp_path):
    from finbotagents.graph.propagation import Propagator
    from finbotagents.graph.trading_graph import FinBotAgentsGraph
    from finbotagents.memory import TradingMemoryLog

    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"analysis_horizon": "medium_3m", "memory_log_path": str(tmp_path / "m.md"), "max_debate_rounds": 1}
    graph.memory_log = TradingMemoryLog(graph.config)
    graph.propagator = Propagator()
    graph.selected_analysts = ["market"]
    graph.settle_pending = lambda t: None
    graph.resolve_instrument_context = lambda t, a="stock", d=None: ""
    graph._memory_as_of = lambda d: None
    return graph


@pytest.mark.unit
def test_initial_state_has_no_portfolio_context(tmp_path):
    graph = _bare_graph(tmp_path)
    state = graph.create_run_state("AAPL", "2026-08-14")
    assert "portfolio_context" not in state
    assert "portfolio_seconds" not in graph._pre_statistics


@pytest.mark.unit
def test_checkpoint_signature_has_no_portfolio_dependency(tmp_path):
    graph = _bare_graph(tmp_path)
    assert "portfolio=" not in graph._run_signature("stock")


@pytest.mark.unit
@pytest.mark.parametrize("side", ["bull", "bear"])
def test_research_team_stays_blind_to_the_portfolio(side):
    from unittest.mock import Mock

    from finbotagents.agents.researchers.common import create_researcher

    model = Mock()
    model.invoke.return_value.content = "Independent view"
    state = {
        "company_of_interest": "NVDA",
        "investment_debate_state": {},
        "market_report": "Market evidence",
        "portfolio_context": "Private holding 791 shares",
    }
    create_researcher(model, side, "initial")(state)
    prompt = model.invoke.call_args.args[0]
    assert "Market evidence" in prompt
    assert state["portfolio_context"] not in prompt


@pytest.mark.unit
def test_completed_run_clears_the_checkpoint_it_wrote(tmp_path, monkeypatch):
    """A completed run clears the same checkpoint signature used at startup."""
    import finbotagents.graph.trading_graph as tg

    graph = _bare_graph(tmp_path)
    graph.config.update({"checkpoint_enabled": True, "data_cache_dir": str(tmp_path),
                         "results_dir": str(tmp_path)})
    from finbotagents.agent_stats import AgentStatsHandler

    graph.agent_stats = AgentStatsHandler()
    graph.debug = False
    graph._resuming = False
    graph.propagator.get_graph_args = lambda callbacks=None: {}
    graph._log_state = lambda *a, **k: None
    graph.graph = type("G", (), {"invoke": lambda self, i, **k: {"final_trade_decision": "Rating: Hold\n\nx", "final_rating": "Hold"}})()
    written = graph._run_signature("stock")  # what begin_checkpoint keys on
    cleared = []
    monkeypatch.setattr(tg, "clear_checkpoint", lambda d, t, dt, signature: cleared.append(signature))

    graph._run_graph("AAPL", "2026-08-14", "stock", checkpoint_thread_id=None)

    assert cleared == [written]




@pytest.mark.unit
def test_partial_portfolio_states_only_what_it_was_given():
    """Cash omitted is not cash zero; the line is absent rather than invented."""
    text = PortfolioContext.model_validate({"positions": [{"ticker": "AAPL", "quantity": 5}]}).render("AAPL")
    assert "Cash" not in text
    assert "5" in text
