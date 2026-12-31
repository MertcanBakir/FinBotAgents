import pytest


def _bare_graph(tmp_path):
    from finbotagents.graph.propagation import Propagator
    from finbotagents.graph.trading_graph import FinBotAgentsGraph

    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"analysis_horizon": "medium_3m", "max_debate_rounds": 1}
    graph.device_memory = None
    graph.propagator = Propagator()
    graph.selected_analysts = ["market"]
    graph.resolve_instrument_context = lambda t, a="stock", d=None: ""
    return graph


@pytest.mark.unit
def test_initial_state_has_no_portfolio_context(tmp_path):
    graph = _bare_graph(tmp_path)
    state = graph.create_run_state("AAPL", "2026-08-14")
    assert "portfolio_context" not in state
    assert "portfolio_seconds" not in graph._pre_statistics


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
