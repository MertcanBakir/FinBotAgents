"""Run settings are isolated from callers and other analyses."""

import copy

import pytest

import finbotagents.default_config as default_config
from finbotagents.dataflows.config import get_config, run_config


@pytest.mark.unit
def test_config_reads_and_overrides_do_not_share_nested_values():
    defaults = get_config()
    override = {"data_vendors": {"core_stock_apis": "alpha_vantage"}}
    with run_config(override):
        override["data_vendors"].clear()
        current = get_config()
        assert current["data_vendors"]["core_stock_apis"] == "alpha_vantage"
        assert current["data_vendors"]["news_data"] == defaults["data_vendors"]["news_data"]
        current["data_vendors"].clear()
        assert get_config()["data_vendors"]["core_stock_apis"] == "alpha_vantage"
    assert get_config() == defaults
    defaults["data_vendors"].clear()
    assert get_config()["data_vendors"]


@pytest.mark.unit
def test_failed_run_restores_caller_settings():
    defaults = get_config()
    graph = _graph({"output_language": "French"})

    def fail(*args):
        assert get_config()["output_language"] == "French"
        raise RuntimeError("failed")

    graph._run_graph = fail
    with run_config({"output_language": "German"}):
        with pytest.raises(RuntimeError, match="failed"):
            graph.propagate("AAPL", "2026-09-01")
        assert get_config()["output_language"] == "German"
    assert get_config() == defaults


def _graph(config):
    from finbotagents.graph.trading_graph import FinBotAgentsGraph

    g = object.__new__(FinBotAgentsGraph)
    g.config = config
    return g


def _vendors_seen_by_a_run(graph, ticker="AAPL"):
    from finbotagents.dataflows.router import get_vendor

    seen = []

    def _run(*a, **k):
        seen.append(get_vendor("fundamental_data", "get_balance_sheet"))
        return {}, "Hold"

    graph._run_graph = _run
    graph.propagate(ticker, "2026-09-01")
    return seen


@pytest.mark.unit
def test_runs_use_their_own_vendors_independently_of_the_caller():
    custom = _graph({"tool_vendors": {"get_balance_sheet": "alpha_vantage"}})
    standard = _graph({})
    with run_config({"tool_vendors": {"get_balance_sheet": "yfinance"}}):
        assert _vendors_seen_by_a_run(custom) == ["alpha_vantage"]
        assert _vendors_seen_by_a_run(standard) == ["sec_edgar,yfinance"]
        assert get_config()["tool_vendors"]["get_balance_sheet"] == "yfinance"


@pytest.mark.unit
def test_concurrent_runs_each_read_their_own_config():
    import threading

    barrier = threading.Barrier(2)
    results = {}

    def run(name, vendor):
        config = copy.deepcopy(default_config.DEFAULT_CONFIG)
        config["tool_vendors"] = {"get_balance_sheet": vendor}
        graph = _graph(config)
        from finbotagents.dataflows.router import get_vendor

        def _run(*a, **k):
            barrier.wait(timeout=5)                     # both runs are in flight
            results[name] = get_vendor("fundamental_data", "get_balance_sheet")
            return {}, "Hold"

        graph._run_graph = _run
        graph.propagate("AAPL", "2026-09-01")

    threads = [threading.Thread(target=run, args=("a", "alpha_vantage")),
               threading.Thread(target=run, args=("b", "sec_edgar,yfinance"))]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert results == {"a": "alpha_vantage", "b": "sec_edgar,yfinance"}


@pytest.mark.unit
def test_tools_inside_a_langgraph_run_see_the_run_config():
    """The fix rests on LangGraph carrying the caller's context into tool calls."""
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool
    from langgraph.graph import END, START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode

    from finbotagents.dataflows.router import get_vendor

    @tool
    def probe() -> str:
        """Report the vendor the run would use."""
        return get_vendor("fundamental_data", "get_balance_sheet")

    def call(state):
        return {"messages": [AIMessage("", tool_calls=[{"name": "probe", "args": {}, "id": "1"}])]}

    g = StateGraph(MessagesState)
    g.add_node("call", call)
    g.add_node("tools", ToolNode([probe]))
    g.add_edge(START, "call")
    g.add_edge("call", "tools")
    g.add_edge("tools", END)

    config = copy.deepcopy(default_config.DEFAULT_CONFIG)
    config["tool_vendors"] = {"get_balance_sheet": "sec_edgar,yfinance"}
    with run_config(config):
        out = g.compile().invoke({"messages": [("user", "go")]})

    assert out["messages"][-1].content == "sec_edgar,yfinance"


@pytest.mark.unit
def test_a_run_config_missing_a_newer_key_still_reads_the_default():
    """A config saved before a key existed must not fail inside a run."""
    config = copy.deepcopy(default_config.DEFAULT_CONFIG)
    del config["news_article_limit"]
    with run_config(config):
        assert get_config()["news_article_limit"] == default_config.DEFAULT_CONFIG["news_article_limit"]
