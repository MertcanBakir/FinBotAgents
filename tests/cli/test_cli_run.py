"""Stream events and per-run output for the CLI."""

from __future__ import annotations

import json

import pytest

import cli.run as cli_run
from finbotagents.graph.trading_graph import FinBotAgentsGraph


class _FakeGraph:
    """Records the lifecycle calls run_analysis makes."""

    def __init__(self):
        self.calls = []
        self.graph = self
        self.propagator = self
        from finbotagents.agent_stats import AgentStatsHandler

        self.agent_stats = AgentStatsHandler()

    def create_run_state(self, ticker, trade_date, asset_type="stock"):
        self.calls.append(("create_run_state", ticker, trade_date))
        return {"messages": [], "company_of_interest": ticker}

    def record_decision(self, ticker, trade_date, final_state):
        self.calls.append(("record_decision", ticker, trade_date, final_state.get("final_trade_decision")))

    def get_graph_args(self, callbacks=None):
        return {}

    def statistics_metadata(self):
        return {}

    def stream_run(self, graph_input, **kwargs):
        yield [], {"messages": [], "market_report": "M"}
        yield [], {"messages": [], "final_trade_decision": "Rating: Buy\n\nBuy NVDA.", "final_rating": "Buy"}


class _NullLive:
    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _run_cli(monkeypatch, tmp_path, fake):
    """Drive run_analysis against ``fake``; returns the message buffer."""
    import cli.main as m
    from cli.models import AnalystType

    buffers = []
    monkeypatch.setattr(cli_run, "FinBotAgentsGraph", lambda *a, **k: fake)
    monkeypatch.setattr(cli_run, "create_layout", lambda: None)
    monkeypatch.setattr(cli_run, "update_display", lambda layout, buffer, *a, **k: buffers.append(buffer))
    monkeypatch.setattr(cli_run, "Live", _NullLive)
    monkeypatch.setattr(cli_run, "get_user_selections", lambda flags=None: {
        "ticker": "NVDA", "analysis_date": "2026-01-10", "analysis_horizon": "medium_3m",
        "analysts": [AnalystType.MARKET], "asset_type": "stock",
    })
    monkeypatch.setattr(cli_run, "_build_run_config", lambda selections: {
        "data_cache_dir": str(tmp_path / "cache"), "results_dir": str(tmp_path / "results"),
        "analysis_horizon": "medium_3m",
    })
    monkeypatch.setattr(m.typer, "prompt", lambda *a, **k: "N")
    cli_run.run_analysis()
    return buffers[-1]


@pytest.mark.unit
def test_cli_records_one_decision_from_the_complete_stream(tmp_path, monkeypatch):
    fake = _FakeGraph()
    _run_cli(monkeypatch, tmp_path, fake)

    assert fake.calls == [
        ("create_run_state", "NVDA", "2026-01-10"),
        ("record_decision", "NVDA", "2026-01-10", "Rating: Buy\n\nBuy NVDA."),
    ]


def test_cli_stream_handles_messages_debates_and_each_team(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage

    class StreamGraph(_FakeGraph):
        def stream_run(self, graph_input, **kwargs):
            message = HumanMessage(content="read this", id="duplicate")
            tool_message = SimpleNamespace(
                content="tool call", id=None,
                tool_calls=[{"name": "lookup", "args": {"ticker": "NVDA"}},
                            SimpleNamespace(name="news", args={"limit": 2})],
            )
            yield [message, message, tool_message], None
            yield [], {"market_report": "Market analysis"}
            yield [], {"investment_debate_state": {"bull_history": "bull", "bear_history": "bear"}}
            yield [], {"investment_debate_state": {"bull_history": "bull", "bear_history": "bear"},
                       "investment_plan": "research decision"}
            yield [], {"trader_investment_plan": "trading plan"}
            yield [], {"trader_investment_plan": "updated plan"}
            yield [], {"final_trade_decision": "Rating: Buy\n\nBuy NVDA.", "final_rating": "Buy"}

    graph = StreamGraph()
    buffer = _run_cli(monkeypatch, tmp_path, graph)
    assert sum(content == "read this" for _, _, content in buffer.messages) == 1
    assert [name for _, name, _ in buffer.tool_calls] == ["lookup", "news"]
    assert ("record_decision", "NVDA", "2026-01-10", "Rating: Buy\n\nBuy NVDA.") in graph.calls


@pytest.mark.unit
def test_recording_a_run_writes_its_state_log(tmp_path):
    """The CLI records a run through record_decision, so the state log is written there."""
    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"results_dir": str(tmp_path), "llm_provider": "openai", "deep_think_llm": "d",
                    "quick_think_llm": "q", "max_debate_rounds": 1,
                    "output_language": "English", "data_vendors": {}, "tool_vendors": {}}
    graph.selected_analysts = ("market",)
    graph.device_memory = None
    state = {"company_of_interest": "NVDA", "trade_date": "2026-09-23", "analysis_horizon": "medium_3m", "market_report": "M",
             "macro_report": "", "news_report": "", "fundamentals_report": "",
             "investment_debate_state": {"bull_history": "", "bear_history": "", "history": "",
                                         "current_response": ""},
             "trader_investment_plan": "T", "investment_plan": "P",
             "final_trade_decision": "**Rating**: Hold", "final_rating": "Hold"}

    graph.record_decision("NVDA", "2026-09-23", state)

    path = tmp_path / "NVDA/FinBotAgentsStrategy_logs/full_states_log_2026-09-23_medium_3m.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    for key in ("company_of_interest", "trade_date", "analysis_horizon", "final_rating",
                "trader_investment_plan", "final_trade_decision"):
        assert saved[key] == state[key]


def test_two_cli_invocations_keep_working_files_separate(monkeypatch, tmp_path):
    first = _run_cli(monkeypatch, tmp_path, _FakeGraph())
    directory = first.writer.directory
    before = {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}
    second = _run_cli(monkeypatch, tmp_path, _FakeGraph())
    assert first is not second
    assert directory != second.writer.directory
    assert before and all(path.read_bytes() == data for path, data in before.items())


def test_working_files_filter_tool_fields_and_redact_messages(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "private-example")
    buffer = cli_run.MessageBuffer(writer=cli_run.RunWriter(tmp_path))
    buffer.init_for_analysis(["market"])
    buffer.add_message("System", "private-example\nnext line")
    buffer.add_tool_call("quote", {"ticker": "NVDA", "unknown": "sensitive", "date": ["sensitive"]})
    buffer.update_report_section("market_report", "private-example")
    buffer.update_report_section("../ignored", "sensitive")
    root = buffer.writer.directory
    log = (root / "message_tool.log").read_text()
    assert "ticker=NVDA" in log and "[REDACTED] next line" in log
    assert "sensitive" not in log and "private-example" not in log
    assert (root / "reports/market_report.md").read_text() == "[REDACTED]"
    assert not (root / "ignored.md").exists()


def test_failed_stream_does_not_record_a_decision(monkeypatch, tmp_path):
    class Interrupted(_FakeGraph):
        def stream_run(self, graph_input, **kwargs):
            yield [], {"market_report": "Partial"}
            raise RuntimeError("interrupted")

    graph = Interrupted()
    with pytest.raises(RuntimeError, match="interrupted"):
        _run_cli(monkeypatch, tmp_path, graph)
    assert graph.calls == [
        ("create_run_state", "NVDA", "2026-01-10"),
    ]


def test_run_writer_rejects_non_section_paths(tmp_path):
    writer = cli_run.RunWriter(tmp_path)
    with pytest.raises(ValueError, match="Invalid report section"):
        writer.section("../escape", "ignored")
    writer.section("market_report", ["first", "second"])
    assert (writer.directory / "reports/market_report.md").read_text() == "first\nsecond"


def test_cli_full_state_files_are_owned_by_each_invocation(tmp_path, monkeypatch):
    class RecordingGraph(_FakeGraph):
        _log_state = FinBotAgentsGraph._log_state
        default_report_path = FinBotAgentsGraph.default_report_path

        def run_settings(self):
            return {}

        def record_decision(self, ticker, trade_date, final_state):
            self._log_state(trade_date, final_state)

        def stream_run(self, graph_input, **kwargs):
            yield [], {
                "company_of_interest": "NVDA", "trade_date": "2026-01-10",
                "market_report": self.market, "macro_report": "", "news_report": "",
                "fundamentals_report": "", "trader_investment_plan": "", "investment_plan": "",
                "investment_debate_state": {
                    "bull_history": "", "bear_history": "", "history": "", "current_response": "",
                },
                "final_trade_decision": "Rating: Hold",
            }

    paths = []
    for market in ("first", "second"):
        graph = RecordingGraph()
        graph.market = market
        graph.config = {"results_dir": str(tmp_path)}
        buffer = _run_cli(monkeypatch, tmp_path, graph)
        assert graph.default_report_path("NVDA").name.endswith(buffer.writer.directory.name)
        paths.append(next(buffer.writer.directory.glob("full_states_log_*.json")))
    assert paths[0] != paths[1]
    assert [json.loads(path.read_text())["market_report"] for path in paths] == ["first", "second"]


@pytest.mark.parametrize("stream", [True, False])
def test_execution_preserves_request_and_market_dates_and_retries_failed_recording(stream):
    from finbotagents.graph.runner import execute_analysis

    class RecordingGraph(_FakeGraph):
        def invoke(self, value, **args):
            assert value == {"messages": [], "company_of_interest": "NVDA"}
            return {"final_trade_decision": "Rating: Hold"}

        def stream_run(self, value, **args):
            yield [], self.invoke(value, **args)

        def record_decision(self, ticker, day, state):
            self.calls.append(("record", day, state["analysis_date"]))
            if self.fail:
                raise OSError("write failed")

    graph = RecordingGraph()

    def run():
        return execute_analysis(
            graph, "NVDA", "2026-01-09", "stock", request_date="2026-01-10",
            on_event=(lambda *_: None) if stream else None,
        )

    graph.fail = True
    with pytest.raises(OSError, match="write failed"):
        run()
    graph.fail = False
    run()
    assert graph.calls == [
        ("create_run_state", "NVDA", "2026-01-09"),
        ("record", "2026-01-09", "2026-01-10"),
    ] * 2
