"""Offline backtest scoring, resumption and isolation."""

import json

import pytest

from finbotagents.agents.rating import parse_rating
from finbotagents.backtest import iter_grid, run_backtest, summarize

DECISION = "Rating: Buy\n\nbuy it"


@pytest.mark.unit
def test_grid_spacing_and_canonical_dates():
    assert iter_grid("2026-01-05", "2026-01-20", every_n_days=7) == [
        "2026-01-05",
        "2026-01-12",
        "2026-01-19",
    ]


@pytest.mark.unit
def test_grid_stops_at_today(monkeypatch):
    import finbotagents.backtest as bt

    monkeypatch.setattr(bt, "get_current_date", lambda: "2026-01-10")
    assert iter_grid("2026-01-05", "2026-02-20", every_n_days=5) == ["2026-01-05", "2026-01-10"]


@pytest.mark.unit
def test_grid_rejects_a_non_canonical_date():
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        iter_grid("2026-1-5", "2026-01-20")


class _FakeGraph:
    """Stands in for FinBotAgentsGraph, returning a single research signal."""

    instances: list = []
    fail_on: set = set()

    def __init__(self, selected_analysts=None, config=None, **kw):
        self.analysts = list(selected_analysts) if selected_analysts else None
        self.config = config
        self.calls = []
        _FakeGraph.instances.append(self)

    def propagate(self, ticker, trade_date, asset_type="stock"):
        self.calls.append((ticker, trade_date))
        if (ticker, trade_date) in _FakeGraph.fail_on:
            raise RuntimeError("vendor exploded")
        return {"final_trade_decision": DECISION}, "Buy"


@pytest.fixture(autouse=True)
def _fake_graph(monkeypatch, tmp_path):
    import finbotagents.backtest as bt

    _FakeGraph.instances = []
    _FakeGraph.fail_on = set()
    monkeypatch.setattr(bt, "FinBotAgentsGraph", _FakeGraph)
    monkeypatch.setattr(bt, "fetch_returns", lambda *args: (None,) * 4)
    return _FakeGraph


def _config(tmp_path):
    return {"results_dir": str(tmp_path / "results"), "analysis_horizon": "medium_3m"}


@pytest.mark.unit
def test_backtest_keeps_only_scores_and_retries_pending_without_models(tmp_path, monkeypatch):
    result = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path))
    assert summarize(result).pending == 1
    assert json.loads(result.log_path.read_text()) == [
        {
            "ticker": "NVDA",
            "date": "2026-01-05",
            "rating": "Buy",
            "days": 63,
            "benchmark": "SPY",
            "alpha": None,
        }
    ]
    monkeypatch.setattr(
        "finbotagents.backtest.fetch_returns", lambda *a: (0.1, 0.04, 63, "2026-04-10")
    )
    again = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path), run_id=result.run_id)
    assert summarize(again).resolved == 1 and len(_FakeGraph.instances) == 1


@pytest.mark.unit
def test_a_cell_already_in_the_log_is_not_run_again(tmp_path):
    config = _config(tmp_path)
    first = run_backtest(["NVDA"], ["2026-01-05"], config)

    again = run_backtest(["NVDA"], ["2026-01-05", "2026-01-12"], config, run_id=first.run_id)

    assert again.cells_run == 1 and again.skipped == 1
    assert _FakeGraph.instances[-1].calls == [("NVDA", "2026-01-12")]


@pytest.mark.unit
def test_a_failed_cell_does_not_abort_the_sweep(tmp_path):
    _FakeGraph.fail_on = {("NVDA", "2026-01-05")}
    result = run_backtest(["NVDA"], ["2026-01-05", "2026-01-12"], _config(tmp_path))

    assert result.cells_run == 1
    assert result.failures == [("NVDA", "2026-01-05", "ANALYSIS_EXECUTION_FAILED")]


# --- reading the result ------------------------------------------------------


def _log_with(tmp_path, rows, days=5):
    path = tmp_path / "scores.json"
    path.write_text(
        json.dumps(
            [
                {
                    "ticker": ticker,
                    "date": date,
                    "rating": parse_rating(decision),
                    "days": days,
                    "alpha": outcome[1] if outcome else None,
                }
                for ticker, date, decision, outcome in rows
            ]
        )
    )
    return path


@pytest.mark.unit
def test_summary_scores_resolved_cells_and_keeps_pending_out_of_the_average(tmp_path):
    log = _log_with(
        tmp_path,
        [
            ("NVDA", "2026-01-05", "Rating: Buy\n\nx", (0.10, 0.04)),
            ("NVDA", "2026-01-12", "Rating: Buy\n\nx", (-0.02, -0.02)),
            ("AAPL", "2026-01-05", "Rating: Sell\n\nx", None),
        ],
    )

    summary = summarize(log)

    assert summary.resolved == 2 and summary.pending == 1
    buys = summary.by_rating["Buy"]
    assert buys.count == 2 and buys.hit_rate == 0.5 and round(buys.mean_alpha, 4) == 0.01
    assert "Sell" not in summary.by_rating  # unsettled: nothing to score yet


@pytest.mark.unit
def test_summary_states_what_it_cannot_prove(tmp_path):
    text = summarize(_log_with(tmp_path, [("NVDA", "2026-01-05", DECISION, (0.1, 0.05))])).render()
    assert "not archived" in text
    assert "one" in text.lower() and "sampl" in text.lower()


@pytest.mark.unit
def test_the_analyst_set_under_test_is_the_one_that_runs(tmp_path):
    """A backtest of a two-analyst setup must not silently run four."""
    run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path), selected_analysts=["market", "news"])
    assert _FakeGraph.instances[-1].analysts == ["market", "news"]


@pytest.mark.unit
def test_sweeps_started_in_the_same_second_get_their_own_runs(tmp_path, monkeypatch):
    import finbotagents.backtest as backtest

    class _Frozen(backtest.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 20, 9, 30, 0)

    monkeypatch.setattr(backtest, "datetime", _Frozen)
    first = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path))
    second = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path))

    assert first.run_id == "20260120_093000" and second.run_id == "20260120_093000_2"
    assert first.cells_run == second.cells_run == 1


@pytest.mark.unit
def test_a_run_id_cannot_escape_the_results_directory(tmp_path):
    """run_id becomes a path segment, so it is validated like a ticker is."""
    with pytest.raises(ValueError):
        run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path), run_id="../../escaped")
    with pytest.raises(ValueError):
        run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path), run_id="/etc/cron.d/x")


@pytest.mark.unit
def test_price_failure_does_not_lose_the_remaining_tickers(tmp_path, monkeypatch):
    def prices(ticker, *args):
        if ticker == "NVDA":
            raise RuntimeError("unavailable")
        return 0.1, 0.04, 63, "2026-04-10"

    monkeypatch.setattr("finbotagents.backtest.fetch_returns", prices)
    result = run_backtest(["NVDA", "AAPL"], ["2026-01-05"], _config(tmp_path))
    assert result.settlement_failures == [("NVDA", "2026-01-05: ANALYSIS_EXECUTION_FAILED")]
    assert summarize(result).resolved == summarize(result).pending == 1


def test_review_has_no_direction(tmp_path):
    summary = summarize(_log_with(tmp_path, [("NVDA", "2026-01-05", "Unreadable", None)]))
    assert summary.unscored == 1 and summary.resolved == summary.pending == 0


@pytest.mark.unit
def test_pending_note_appears_only_when_something_is_pending(tmp_path):
    settled = [("NVDA", "2026-01-05", DECISION, (0.1, 0.05))]
    assert "Pending" not in summarize(_log_with(tmp_path, settled)).render()
    assert (
        "Pending"
        in summarize(
            _log_with(tmp_path, settled + [("AAPL", "2026-01-05", DECISION, None)])
        ).render()
    )


# --- scoring reads the direction the rating claimed ---------------------------


def _scored(tmp_path, rows):
    log = _log_with(tmp_path, rows)
    return summarize(log).by_rating


@pytest.mark.unit
def test_a_bearish_call_that_fell_counts_as_right(tmp_path):
    """Alpha below the benchmark is the outcome a Sell predicted; scoring it as
    a miss reported the system as wrong exactly when it was right."""
    scores = _scored(
        tmp_path,
        [
            ("NVDA", "2026-01-05", "**Rating**: Sell\n\nx", (-0.08, -0.05)),
            ("AAPL", "2026-01-05", "**Rating**: Sell\n\nx", (-0.03, -0.02)),
        ],
    )
    assert scores["Sell"].hit_rate == 1.0 and scores["Sell"].count == 2


@pytest.mark.unit
def test_a_bearish_call_that_rose_counts_as_wrong(tmp_path):
    scores = _scored(tmp_path, [("NVDA", "2026-01-05", "**Rating**: Sell\n\nx", (0.08, 0.05))])
    assert scores["Sell"].hit_rate == 0.0


@pytest.mark.unit
def test_a_bullish_call_is_scored_the_same_way_as_before(tmp_path):
    scores = _scored(
        tmp_path,
        [
            ("NVDA", "2026-01-05", "**Rating**: Buy\n\nx", (0.10, 0.04)),
            ("AAPL", "2026-01-05", "**Rating**: Buy\n\nx", (-0.02, -0.02)),
        ],
    )
    assert scores["Buy"].hit_rate == 0.5


@pytest.mark.unit
def test_hold_claims_no_direction_so_it_gets_no_hit_rate(tmp_path):
    scores = _scored(tmp_path, [("NVDA", "2026-01-05", "**Rating**: Hold\n\nx", (0.01, 0.005))])
    assert scores["Hold"].hit_rate is None
    assert scores["Hold"].mean_alpha == 0.005


@pytest.mark.unit
def test_the_report_names_the_window_the_scores_cover(tmp_path):
    text = summarize(
        _log_with(tmp_path, [("NVDA", "2026-01-05", "**Rating**: Buy\n\nx", (0.1, 0.05))])
    ).render()
    assert "5" in text and "day" in text.lower()
    assert "Hold" not in text or "no direction" in text.lower()


@pytest.mark.unit
def test_the_window_reported_is_the_one_the_outcomes_used(tmp_path):
    """The log records the window each outcome was measured over; the summary
    must not claim a different one."""
    path = _log_with(tmp_path, [("NVDA", "2026-01-05", DECISION, (0.1, 0.04))], days=21)
    assert "21 trading days" in summarize(path).render()


@pytest.mark.unit
def test_a_backtest_result_is_summarized_directly(tmp_path):
    """The result names its own log, so a caller never builds the log to score it."""
    from finbotagents.backtest import BacktestResult

    path = _log_with(tmp_path, [("NVDA", "2026-01-05", "Rating: Buy\n\nx", (0.10, 0.04))])

    assert summarize(BacktestResult(run_id="r", log_path=path)).resolved == 1


@pytest.mark.unit
def test_a_log_path_that_does_not_exist_is_an_error_not_an_empty_summary(tmp_path):
    missing = tmp_path / "no-such-dir" / "missing.json"

    with pytest.raises(FileNotFoundError):
        summarize(missing)
    assert not missing.parent.exists()


@pytest.mark.unit
def test_a_result_whose_cells_all_failed_summarizes_as_empty(tmp_path):
    from finbotagents.backtest import BacktestResult

    result = BacktestResult(run_id="r", log_path=tmp_path / "never-written.json")

    assert summarize(result).resolved == 0


@pytest.mark.unit
def test_progress_is_reported_before_each_cell(tmp_path):
    seen = []

    run_backtest(
        ["NVDA", "AAPL"],
        ["2026-01-05", "2026-01-12"],
        _config(tmp_path),
        progress=lambda done, total, ticker, date: seen.append((done, total, ticker, date)),
    )

    assert seen == [
        (1, 4, "NVDA", "2026-01-05"),
        (2, 4, "NVDA", "2026-01-12"),
        (3, 4, "AAPL", "2026-01-05"),
        (4, 4, "AAPL", "2026-01-12"),
    ]


@pytest.mark.unit
def test_a_resumed_sweep_reports_only_the_cells_it_runs(tmp_path):
    first = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path))
    seen = []

    run_backtest(
        ["NVDA"],
        ["2026-01-05", "2026-01-12"],
        _config(tmp_path),
        run_id=first.run_id,
        progress=lambda done, total, ticker, date: seen.append((done, total, date)),
    )

    assert seen == [(1, 1, "2026-01-12")]


@pytest.mark.unit
def test_a_ticker_or_date_given_twice_runs_and_settles_once(tmp_path):
    run_backtest(["NVDA", "NVDA"], ["2026-01-05", "2026-01-05"], _config(tmp_path))
    graph = _FakeGraph.instances[-1]
    assert graph.calls == [("NVDA", "2026-01-05")]


@pytest.mark.unit
def test_backtest_refuses_missing_horizon_before_creating_a_sweep(tmp_path):
    config = _config(tmp_path)
    del config["analysis_horizon"]

    with pytest.raises(ValueError, match="Choose an analysis horizon"):
        run_backtest(["NVDA"], ["2026-01-05"], config)

    assert not (tmp_path / "results").exists()


@pytest.mark.unit
def test_review_is_never_scored_and_resume_requires_lock(tmp_path, monkeypatch):
    from finbotagents.dataflows.files import locked

    monkeypatch.setattr(_FakeGraph, "propagate", lambda *args: ({}, "REVIEW"))
    monkeypatch.setattr("finbotagents.backtest.fetch_returns", lambda *args: pytest.fail("scored"))
    args = (["NVDA"], ["2026-01-05"], _config(tmp_path))
    result = run_backtest(*args)
    with locked(result.log_path), pytest.raises(ValueError, match="already running"):
        run_backtest(*args, run_id=result.run_id)
    resumed = run_backtest(*args, run_id=result.run_id)
    assert resumed.skipped == 1
    assert summarize(resumed).unscored == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "change",
    [
        {"quick_think_llm": "new-model"},
        {"deep_think_llm": "different"},
        {"max_debate_rounds": 3},
        {"benchmark_ticker": "QQQ"},
        {"data_vendors": {"news": "new-vendor"}},
        {"asset_type": "crypto"},
        {"selected_analysts": ["news"]},
    ],
)
def test_resume_refuses_mixed_settings_before_model_or_prices(tmp_path, monkeypatch, change):
    config = _config(tmp_path) | {"api_key": "private-key"}
    first = run_backtest(["NVDA"], ["2026-01-05"], config)
    assert "private-key" not in first.log_path.with_name("run.json").read_text()
    before = first.log_path.read_bytes()
    monkeypatch.setattr("finbotagents.backtest.fetch_returns", lambda *a: pytest.fail("priced"))
    args = {k: v for k, v in change.items() if k in ("asset_type", "selected_analysts")}
    with pytest.raises(ValueError, match="configuration changed"):
        run_backtest(
            ["AAPL"], ["2026-01-12"], config | ({} if args else change), run_id=first.run_id, **args
        )
    assert len(_FakeGraph.instances) == 1 and first.log_path.read_bytes() == before


@pytest.mark.unit
def test_resume_extends_grid_but_requires_provenance(tmp_path):
    config = _config(tmp_path)
    first = run_backtest(["NVDA"], ["2026-01-05"], config)
    resumed = run_backtest(
        ["NVDA", "AAPL"], ["2026-01-05"], config | {"llm_max_retries": 5}, run_id=first.run_id
    )
    assert resumed.skipped == resumed.cells_run == 1
    first.log_path.with_name("run.json").unlink()
    assert summarize(first).pending == 2
    with pytest.raises(ValueError, match="run.json"):
        run_backtest(["NVDA"], ["2026-01-05"], config, run_id=first.run_id)
    with pytest.raises(ValueError, match="Unknown run"):
        run_backtest(["NVDA"], ["2026-01-05"], config, run_id="typo")


@pytest.mark.unit
@pytest.mark.parametrize(
    "damage", ["{", "{}", "[{}]", "duplicate", "days", "alpha", "benchmark", "rating"]
)
def test_damaged_scores_are_never_overwritten(tmp_path, damage):
    args = (["NVDA"], ["2026-01-05"], _config(tmp_path))
    first = run_backtest(*args)
    scores = json.loads(first.log_path.read_text())
    if damage == "duplicate":
        damage = json.dumps(scores * 2)
    elif damage in scores[0]:
        scores[0][damage] = {"days": 21, "benchmark": "QQQ", "alpha": float("nan"), "rating": "?"}[
            damage
        ]
        damage = json.dumps(scores)
    first.log_path.write_text(damage)
    with pytest.raises(ValueError, match="scores.json"):
        run_backtest(*args, run_id=first.run_id)
    assert first.log_path.read_text() == damage


@pytest.mark.unit
def test_nonfinite_returns_remain_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "finbotagents.backtest.fetch_returns", lambda *args: (0, float("nan"), 63, None)
    )
    result = run_backtest(["NVDA"], ["2026-01-05"], _config(tmp_path))
    assert result.settlement_failures and summarize(result).pending == 1


@pytest.mark.unit
def test_resume_after_retiring_unused_market_vendor_defaults(tmp_path):
    from finbotagents.backtest import _check_run

    config = {"analysis_horizon": "medium_3m", "data_vendors": {"news_data": "yfinance"}}
    old = config | {"data_vendors": config["data_vendors"] | {
        "core_stock_apis": "yfinance", "technical_indicators": "yfinance",
    }}
    _check_run(tmp_path, old, "stock", ["market"], resume=False)
    _check_run(tmp_path, config, "stock", ["market"], resume=True)
    assert config["data_vendors"] == {"news_data": "yfinance"}
