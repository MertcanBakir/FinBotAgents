from unittest.mock import Mock

import pandas as pd
import pytest
import requests

from finbotagents.agents.analyst_support.market import evidence as market
from finbotagents.dataflows.errors import NoMarketDataError, VendorUnavailableError
from finbotagents.dataflows.vendors import tiingo
from finbotagents.dataflows.vendors.yahoo.candles import latest_daily_candle


def test_yahoo_failure_uses_tiingo(monkeypatch):
    def unavailable(*args, **kwargs):
        raise VendorUnavailableError("Yahoo down")

    expected = pd.DataFrame({"Date": [pd.Timestamp("2025-01-02")], "Close": [10]})
    expected.attrs["tiingo_completed_at"] = "2025-01-04T00:00:00Z"
    monkeypatch.setattr(market, "load_verified_market_rows", unavailable)
    monkeypatch.setattr(market, "load_daily_prices", lambda *a, **kw: expected)
    result = market.load_prices("AAPL", "2025-01-02", history_rows=180, interval="1d")
    assert result.rows is expected and result.source == "tiingo"
    assert result.latest_candle.closed is True


def test_missing_key_preserves_yahoo_error(monkeypatch):
    def unavailable(*args, **kwargs):
        raise VendorUnavailableError("Yahoo down")

    monkeypatch.setattr(market, "load_verified_market_rows", unavailable)
    monkeypatch.delenv("TIINGO_API_KEY", raising=False)
    with pytest.raises(VendorUnavailableError, match="Yahoo down"):
        market.load_prices("AAPL", "2025-01-02", history_rows=180, interval="1d")


def test_tiingo_date_filter_adjusted_fields_and_auth(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "test-secret")
    response = Mock(status_code=200)
    response.json.return_value = [
        {"date": "2025-01-03T00:00:00.000Z", "adjOpen": 10, "adjHigh": 12,
         "adjLow": 9, "adjClose": 11, "adjVolume": 50, "volume": 999},
        {"date": "2025-01-06T00:00:00.000Z", "adjClose": 12, "adjVolume": 60},
    ]
    get = Mock(return_value=response)
    monkeypatch.setattr(tiingo.requests, "get", get)
    rows = tiingo.load_daily_prices("AAPL", "2025-01-03", history_rows=180)
    assert rows.Close.tolist() == [11] and rows.Volume.tolist() == [50]
    assert latest_daily_candle(rows).closed is True
    assert get.call_args.kwargs["headers"] == {"Authorization": "Token test-secret"}
    assert "test-secret" not in str(get.call_args.kwargs["params"])


@pytest.mark.parametrize("symbol", ["BTC-USD", "EURUSD=X", "XAUUSD", "GC=F", "^GSPC", "SHEL.L", "US500"])
def test_tiingo_refuses_unverified_symbol_mappings(symbol):
    with pytest.raises(NoMarketDataError):
        tiingo.tiingo_symbol(symbol)


def test_tiingo_cannot_use_recent_unconfirmed_candle(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "test")
    today = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
    response = Mock(status_code=200)
    response.json.return_value = [{"date": today, "adjClose": 10}]
    monkeypatch.setattr(tiingo.requests, "get", Mock(return_value=response))
    with pytest.raises(NoMarketDataError, match="no confirmed"):
        tiingo.load_daily_prices("AAPL", today, history_rows=180)


@pytest.mark.parametrize("error", [requests.Timeout(), requests.ConnectionError()])
def test_tiingo_connection_errors_are_unavailable(monkeypatch, error):
    monkeypatch.setenv("TIINGO_API_KEY", "test")
    monkeypatch.setattr(tiingo.requests, "get", Mock(side_effect=error))
    with pytest.raises(VendorUnavailableError):
        tiingo.load_daily_prices("AAPL", "2025-01-03", history_rows=180)


@pytest.mark.parametrize(("status", "error"), [(404, NoMarketDataError), (403, VendorUnavailableError),
                                            (429, VendorUnavailableError), (500, VendorUnavailableError)])
def test_tiingo_http_failures(monkeypatch, status, error):
    monkeypatch.setenv("TIINGO_API_KEY", "test")
    monkeypatch.setattr(tiingo.requests, "get", Mock(return_value=Mock(status_code=status)))
    with pytest.raises(error):
        tiingo.load_daily_prices("AAPL", "2025-01-03", history_rows=180)


def test_short_yahoo_history_uses_more_complete_tiingo(monkeypatch):
    yahoo = pd.DataFrame({"Date": pd.to_datetime(["2025-01-02"]), "Close": [10]})
    yahoo.attrs["yahoo_daily_provenance"] = {"observed_at": "2025-01-04T00:00:00Z", "exchange_timezone": "UTC"}
    alternative = pd.DataFrame({"Date": pd.to_datetime(["2025-01-01", "2025-01-02"]), "Close": [9, 10]})
    alternative.attrs["tiingo_completed_at"] = "2025-01-04T00:00:00Z"
    monkeypatch.setattr(market, "load_verified_market_rows", lambda *a, **k: yahoo)
    monkeypatch.setattr(market, "load_daily_prices", lambda *a, **k: alternative)
    assert market.load_prices("AAPL", "2025-01-02", history_rows=180, interval="1d").source == "tiingo"


def test_tiingo_rejects_stale_data(monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", "test")
    response = Mock(status_code=200)
    response.json.return_value = [{"date": "2024-01-01T00:00:00Z", "adjClose": 10}]
    monkeypatch.setattr(tiingo.requests, "get", Mock(return_value=response))
    with pytest.raises(NoMarketDataError, match="stale"):
        tiingo.load_daily_prices("NVDA", "2025-01-03", history_rows=180)


def test_yahoo_and_tiingo_failures_report_both(monkeypatch):
    def unavailable(*args, **kwargs):
        raise VendorUnavailableError("down")
    monkeypatch.setattr(market, "load_verified_market_rows", unavailable)
    monkeypatch.setattr(market, "load_daily_prices", unavailable)
    with pytest.raises(VendorUnavailableError, match="Yahoo and Tiingo"):
        market.load_prices("AAPL", "2025-01-02", history_rows=180, interval="1d")


def test_report_header_uses_actual_market_source():
    from finbotagents.report_html import _run_details
    from finbotagents.reporting import _header

    state = {"market_data_vendor": "tiingo"}
    settings = {"data_vendors": {"core_stock_apis": "yfinance", "macro_data": "fred"}}
    assert "market tiingo" in _header("AAPL", state, settings)
    html = dict(_run_details(state, settings))["Data vendors"]
    assert ">Market<" in html and ">tiingo<" in html and ">fred<" in html


@pytest.mark.parametrize(("horizon", "count"), [
    ("short_1m", 180), ("medium_3m", 350), ("long_12m", 1000),
])
def test_market_analyst_end_to_end_yahoo_failure_uses_tiingo(monkeypatch, horizon, count):
    from langchain_core.messages import AIMessage

    from finbotagents.agents.analysts import market_analyst

    def yahoo_down(*args, **kwargs):
        raise VendorUnavailableError("Yahoo unavailable")

    monkeypatch.setattr(market, "load_verified_market_rows", yahoo_down)
    monkeypatch.setenv("TIINGO_API_KEY", "test")
    days = pd.bdate_range(end="2025-01-03", periods=1000)
    response = Mock(status_code=200)
    response.json.return_value = [
        {"date": day.isoformat() + "Z", "adjOpen": 100 + i / 10,
         "adjHigh": 102 + i / 10, "adjLow": 99 + i / 10,
         "adjClose": 101 + i / 10, "adjVolume": 1000}
        for i, day in enumerate(days)
    ]
    monkeypatch.setattr(tiingo.requests, "get", Mock(return_value=response))
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Technical report")
    result = market_analyst.create_market_analyst(llm)({
        "company_of_interest": "NVDA", "trade_date": "2025-01-03",
        "asset_type": "stock", "analysis_horizon": horizon,
    })
    assert result["market_data_vendor"] == "tiingo"
    assert result["market_data_provenance"]["latest_candle_closed"] is True
    assert f"Calculations used {count} completed daily bars" in llm.invoke.call_args_list[0].args[0][-1].content
    assert "Technical report" in result["market_report"]


def test_market_source_survives_graph_boundary():
    from langgraph.graph import END, START, StateGraph

    from finbotagents.agents.state import AgentState
    from finbotagents.graph.analyst_execution import ANALYST_NODE_SPECS
    from finbotagents.graph.setup import _analyst_graph
    from finbotagents.reporting import report_vendors

    fields = {"market_data_vendor": "tiingo", "market_data_adjustment": "split_dividend_adjusted",
                  "market_data_provenance": {"source": "tiingo", "latest_candle_closed": True}}
    workflow = StateGraph(AgentState)
    workflow.add_node("market", _analyst_graph(ANALYST_NODE_SPECS["market"], lambda state: {
        **fields, "market_report": "ok", "market_key_findings": {"status": "available"}
    }))
    workflow.add_edge(START, "market")
    workflow.add_edge("market", END)
    result = workflow.compile().invoke({"company_of_interest": "NVDA"})
    assert all(result[k] == v for k, v in fields.items())
    assert report_vendors(result, {"data_vendors": {"core_stock_apis": "yfinance"}}) == {"market": "tiingo"}
