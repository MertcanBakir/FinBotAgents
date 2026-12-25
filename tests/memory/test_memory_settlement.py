
import pandas as pd
import pytest

from finbotagents.graph.trading_graph import FinBotAgentsGraph
from finbotagents.memory import TradingMemoryLog, settlement
from finbotagents.memory.reflection import Reflector
from tests.support.memory_cases import DECISION_BUY, make_log


@pytest.mark.unit
def test_a_failed_reflection_leaves_the_entry_pending_and_lets_the_run_start(tmp_path, monkeypatch):
    """Settling past decisions happens on the way into a new run, and reflection
    calls an LLM. A transient failure there must not stop the new analysis."""
    from finbotagents.graph.trading_graph import FinBotAgentsGraph
    from finbotagents.memory import TradingMemoryLog

    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"memory_log_path": str(tmp_path / "m.md")}
    graph.memory_log = TradingMemoryLog(graph.config)
    graph.memory_log.store_decision("NVDA", "2026-01-05", "Rating: Buy\n\nx")
    graph.memory_log.store_decision("NVDA", "2026-01-12", "Rating: Sell\n\ny")
    monkeypatch.setattr(settlement, "resolve_benchmark", lambda t, c: "SPY")
    monkeypatch.setattr(settlement, "fetch_returns",
                        lambda t, d, holding_days=5, benchmark=None: (0.01, 0.005, holding_days, "2026-01-19"))

    class _Reflector:
        calls = 0

        def reflect_on_final_decision(self, **kw):
            _Reflector.calls += 1
            if _Reflector.calls == 1:
                raise RuntimeError("provider timed out")
            return "second one worked"

    graph.reflector = _Reflector()

    graph.settle_pending("NVDA")  # must not raise

    entries = graph.memory_log.load_entries()
    assert [e["pending"] for e in entries] == [True, False]  # the failed one waits for next time


@pytest.mark.unit
def test_the_holding_window_is_configurable(tmp_path, monkeypatch):
    """A decision written for months should not be graded at a week without the
    operator choosing that window."""
    from finbotagents.graph.trading_graph import FinBotAgentsGraph
    from finbotagents.memory import TradingMemoryLog

    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"memory_log_path": str(tmp_path / "m.md"), "holding_period_days": 21}
    graph.memory_log = TradingMemoryLog(graph.config)
    graph.memory_log.store_decision("NVDA", "2026-01-05", "**Rating**: Buy\n\nx")
    monkeypatch.setattr(settlement, "resolve_benchmark", lambda t, c: "SPY")
    asked = {}

    def _returns(ticker, date, holding_days=5, benchmark=None):
        asked["holding_days"] = holding_days
        return 0.05, 0.02, holding_days, "2026-02-02"

    monkeypatch.setattr(settlement, "fetch_returns", _returns)
    graph.reflector = type("R", (), {"reflect_on_final_decision": lambda self, **kw: "lesson"})()

    graph.settle_pending("NVDA")

    assert asked["holding_days"] == 21
    assert graph.memory_log.load_entries()[0]["holding"] == "21d"


@pytest.mark.unit
def test_the_reflection_states_the_window_it_judges():
    """Judging a months-long thesis on a week's alpha, without saying so, turns
    a scope mismatch into a lesson that the call was wrong."""

    prompt = Reflector(None)._system_prompt(holding_days=5)
    assert "5" in prompt and "trading day" in prompt


@pytest.mark.unit
def test_a_longer_window_asks_for_enough_price_history(monkeypatch):
    """Trading days are not calendar days: a 21-day window needs about a month
    of bars, and asking for 28 days left every outcome unsettled."""
    asked = {}

    class _Ticker:
        def __init__(self, symbol):
            self.symbol = symbol

        def history(self, start, end):
            asked["start"], asked["end"] = start, end
            import pandas as pd
            days = pd.bdate_range(start, end)
            return pd.DataFrame({"Close": range(len(days))}, index=days)

    monkeypatch.setattr("finbotagents.dataflows.vendors.yahoo.market.yf.Ticker", _Ticker)

    raw, alpha, days, resolved = settlement.fetch_returns("NVDA", "2026-06-01", 21, benchmark="SPY")

    assert days == 21 and resolved is not None, (raw, alpha, days, resolved)


@pytest.mark.unit
def test_concurrent_writers_keep_every_decision_and_outcome(tmp_path):
    """Graphs sharing one log record and settle at the same time; none may lose another's write."""
    import threading

    path = tmp_path / "memory.md"
    tickers = [f"T{i}" for i in range(8)]
    dates = [f"2026-01-{day:02d}" for day in range(1, 13)]
    errors = []

    def work(ticker):
        log = TradingMemoryLog({"memory_log_path": str(path)})
        try:
            for date in dates:
                log.store_decision(ticker, date, "**Rating**: Buy")
                log.update_with_outcome(ticker, date, 0.01, 0.005, 5, "held up")
        except Exception as exc:  # noqa: BLE001 — collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(t,)) for t in tickers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    entries = TradingMemoryLog({"memory_log_path": str(path)}).load_entries()
    assert errors == []
    assert len(entries) == len(tickers) * len(dates)
    assert all(not e["pending"] for e in entries)


def _closes(by_symbol):
    """A get_closes stand-in serving each symbol's series between the dates asked."""
    def get_closes(symbol, start_date, end_date):
        series = by_symbol[symbol]
        return series[(series.index >= start_date) & (series.index < end_date)]
    return get_closes


@pytest.mark.unit
class TestSettlementWindow:
    """Stock and benchmark are measured over the same dates, whatever their calendars."""

    def test_a_seven_day_market_is_scored_against_the_benchmark_over_the_same_dates(self, monkeypatch):
        coin = pd.Series([100.0 + i for i in range(10)], index=pd.date_range("2026-01-03", periods=10, freq="D"))
        weekdays = pd.bdate_range("2025-12-29", "2026-01-16")
        spy = pd.Series([400.0 + 2 * i for i in range(len(weekdays))], index=weekdays)
        monkeypatch.setattr(settlement, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        raw, alpha, days, resolved = settlement.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY")

        # Decided Sat 3, the coin is held Sun 4 -> Fri 9; SPY over the same span is Fri 2 -> Fri 9.
        assert resolved == "2026-01-09"
        assert raw == pytest.approx(106.0 / 101.0 - 1)
        assert alpha == pytest.approx(raw - (spy["2026-01-09"] / spy["2026-01-02"] - 1))

    def test_bars_stamped_in_different_time_zones_meet_on_their_dates(self, monkeypatch):
        # Yahoo stamps a coin's daily bar at midnight UTC and SPY's at midnight
        # New York, five hours later: the same day, not the day after.
        coin = pd.Series([100.0 + i for i in range(10)],
                         index=pd.date_range("2026-01-03", periods=10, freq="D", tz="UTC"))
        weekdays = pd.bdate_range("2025-12-29", "2026-01-16", tz="America/New_York")
        spy = pd.Series([400.0 + 2 * i for i in range(len(weekdays))], index=weekdays)
        monkeypatch.setattr(settlement, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        raw, alpha, _, resolved = settlement.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY")

        assert resolved == "2026-01-09"
        spy_by_day = spy.tz_localize(None)
        assert alpha == pytest.approx(raw - (spy_by_day["2026-01-09"] / spy_by_day["2026-01-02"] - 1))

    def test_the_outcome_waits_for_the_benchmark_to_trade_through_the_window(self, monkeypatch):
        coin = pd.Series([100.0 + i for i in range(10)], index=pd.date_range("2026-01-03", periods=10, freq="D"))
        spy = pd.Series([400.0, 401.0, 402.0], index=pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"]))
        monkeypatch.setattr(settlement, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        assert settlement.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY") == (None, None, None, None)

    def test_a_missing_close_is_skipped_not_scored(self, monkeypatch):
        idx = pd.bdate_range("2026-01-05", periods=8)
        stock = pd.Series([100.0, float("nan"), 101.0, 102.0, 103.0, 104.0, 105.0, 106.0], index=idx)
        spy = pd.Series([400.0 + i for i in range(8)], index=idx)
        monkeypatch.setattr(settlement, "get_closes", _closes({"NVDA": stock, "SPY": spy}))

        raw, alpha, _, resolved = settlement.fetch_returns("NVDA", "2026-01-05", 5, "SPY")

        # Entered at the first real close after the decision: Wed 7, past the missing Tue 6.
        assert raw == pytest.approx(106.0 / 101.0 - 1)
        assert resolved == "2026-01-14"
        assert alpha == pytest.approx(raw - (spy["2026-01-14"] / spy["2026-01-07"] - 1))


@pytest.mark.unit
class TestSettlementUsesFinalCloses:
    """A decision settles on closes that are final, whenever the pass runs."""

    def test_a_bar_of_a_session_still_trading_is_not_scored(self, monkeypatch):
        # 09:12 in Shanghai on Tue 13: Yahoo already serves that day's bar at the live price.
        days = pd.bdate_range("2026-01-02", "2026-01-13", tz="Asia/Shanghai")
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        index = pd.Series([3000.0] * len(days), index=days)
        monkeypatch.setattr(settlement, "get_closes", _closes({"600519.SS": stock, "000001.SS": index}))
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-01-13 01:12", tz="UTC"))

        # Decided Mon 5: entry Tue 6, exit five sessions later on Tue 13, today.
        assert settlement.fetch_returns("600519.SS", "2026-01-05", 5, "000001.SS") == (None, None, None, None)

        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-01-14 01:12", tz="UTC"))
        assert settlement.fetch_returns("600519.SS", "2026-01-05", 5, "000001.SS")[3] == "2026-01-13"

    def test_a_decision_before_a_long_market_closure_settles(self, monkeypatch):
        # The exchange is shut Thu 1 to Wed 7 October.
        days = pd.bdate_range("2026-09-21", "2026-10-30")
        days = days[(days < "2026-10-01") | (days > "2026-10-07")]
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        index = pd.Series([3000.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(settlement, "get_closes", _closes({"600519.SS": stock, "000001.SS": index}))
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-11-02 08:00", tz="UTC"))

        raw, alpha, days_held, resolved = settlement.fetch_returns("600519.SS", "2026-09-29", 5, "000001.SS")

        # Entry Wed 30 September, then five sessions from Thu 8 October.
        assert resolved == "2026-10-14" and days_held == 5

    def test_a_market_whose_clocks_skip_midnight_still_settles(self, monkeypatch):
        # Santiago springs forward at midnight: 2026-09-06 has no 00:00.
        days = pd.bdate_range("2026-08-21", "2026-09-04", tz="America/Santiago")
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        index = pd.Series([6000.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(settlement, "get_closes", _closes({"SQM-B.SN": stock, "^IPSA": index}))
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-09-06 15:00", tz="UTC"))

        assert settlement.fetch_returns("SQM-B.SN", "2026-08-24", 5, "^IPSA")[3] == "2026-09-01"

    def test_a_benchmark_shut_past_the_window_is_fetched_again(self, monkeypatch):
        days = pd.bdate_range("2026-09-14", "2026-10-30")
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        shut = days[(days < "2026-09-30") | (days > "2026-10-20")]
        index = pd.Series([3000.0 + i for i in range(len(shut))], index=shut)
        monkeypatch.setattr(settlement, "get_closes", _closes({"AAPL": stock, "000001.SS": index}))
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-11-02 08:00", tz="UTC"))

        assert settlement.fetch_returns("AAPL", "2026-09-29", 5, "000001.SS")[3] == "2026-10-07"

    def test_a_series_with_no_usable_close_stays_pending(self, monkeypatch):
        # Yahoo can answer with a dated, time-zoned frame whose closes are all missing.
        days = pd.bdate_range("2026-01-02", "2026-01-30", tz="America/New_York")
        empty = pd.Series([float("nan")] * len(days), index=days)
        index = pd.Series([400.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(settlement, "get_closes", _closes({"NVDA": empty, "SPY": index}))
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-02-02 12:00", tz="UTC"))

        assert settlement.fetch_returns("NVDA", "2026-01-05", 5, "SPY") == (None, None, None, None)

    def test_a_window_that_cannot_have_traded_asks_for_no_prices(self, monkeypatch):
        monkeypatch.setattr(settlement, "_now", lambda: pd.Timestamp("2026-01-08 22:00", tz="UTC"))
        monkeypatch.setattr(settlement, "get_closes", lambda *a: pytest.fail("fetched prices"))

        assert settlement.fetch_returns("NVDA", "2026-01-05", 5, "SPY") == (None, None, None, None)


@pytest.mark.unit
def test_a_close_that_is_not_a_price_is_skipped_not_scored(monkeypatch):
    """A zero close would score as an infinite return and be written to the memory log."""
    idx = pd.bdate_range("2026-01-05", periods=8)
    stock = pd.Series([0.0, 100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0], index=idx)
    spy = pd.Series([400.0 + i for i in range(8)], index=idx)
    monkeypatch.setattr(settlement, "get_closes", _closes({"NVDA": stock, "SPY": spy}))

    raw, alpha, _, _ = settlement.fetch_returns("NVDA", "2026-01-02", 5, "SPY")

    assert raw == pytest.approx(105.0 / 100.0 - 1)   # the window opens on the first real close


@pytest.mark.unit
class TestSettleAll:
    """A scheduler that stops analysing a ticker can still settle its decisions (#1445)."""

    def _setup(self, tmp_path, monkeypatch):
        log = make_log(tmp_path)
        log.store_decision("AAPL", "2026-01-05", DECISION_BUY)
        log.store_decision("MSFT", "2026-01-05", DECISION_BUY)
        idx = pd.bdate_range("2026-01-02", periods=12)
        series = pd.Series([100.0 + i for i in range(12)], index=idx)
        monkeypatch.setattr(settlement, "get_closes", _closes({"AAPL": series, "MSFT": series, "SPY": series}))

        class _Reflector:
            def reflect_on_final_decision(self, **kwargs):
                return "Held up."
        return log, _Reflector()

    def test_every_ticker_with_a_due_decision_is_settled(self, tmp_path, monkeypatch):
        log, reflector = self._setup(tmp_path, monkeypatch)

        result = settlement.settle_all_pending(log, reflector, {"holding_period_days": 5})

        assert sorted(result.settled) == [("AAPL", "2026-01-05"), ("MSFT", "2026-01-05")]
        assert result.failed == []
        assert not log.get_pending_entries()

    def test_a_failed_reflection_is_reported_and_left_pending(self, tmp_path, monkeypatch):
        log, _ = self._setup(tmp_path, monkeypatch)

        class _Down:
            def reflect_on_final_decision(self, **kwargs):
                raise RuntimeError("provider down")

        result = settlement.settle_pending("AAPL", log, _Down(), {"holding_period_days": 5})

        assert result.settled == [] and [f[:2] for f in result.failed] == [("AAPL", "2026-01-05")]
        assert {e["ticker"] for e in log.get_pending_entries()} == {"AAPL", "MSFT"}


@pytest.mark.unit
def test_the_graph_settles_every_ticker_under_its_own_config(tmp_path, monkeypatch):
    from finbotagents.dataflows.config import get_config

    graph = object.__new__(FinBotAgentsGraph)
    graph.config = {"holding_period_days": 5, "output_language": "Deutsch"}
    graph.memory_log, graph.reflector = make_log(tmp_path), object()
    seen = []
    monkeypatch.setattr(settlement, "settle_all_pending",
                        lambda log, reflector, config, wait=True: seen.append(get_config()["output_language"])
                        or settlement.Settlement(settled=[("AAPL", "2026-01-05")]))

    assert graph.settle_all_pending().settled == [("AAPL", "2026-01-05")]
    assert seen == ["Deutsch"]


@pytest.mark.unit
class TestSettlementOnceAndDurably:
    """Settlement is paid for in reflection calls, so it runs once per decision and
    keeps what it finished; what it could not do is reported (#1428, #1445)."""

    def _log(self, tmp_path, monkeypatch, *dates):
        log = make_log(tmp_path)
        for date in dates:
            log.store_decision("AAPL", date, DECISION_BUY)
        series = pd.Series([100.0 + i for i in range(40)], index=pd.bdate_range("2026-01-02", periods=40))
        monkeypatch.setattr(settlement, "get_closes", _closes({"AAPL": series, "SPY": series}))
        return log

    def test_two_runs_settling_at_once_reflect_once(self, tmp_path, monkeypatch):
        import threading
        start = threading.Barrier(2, timeout=10)

        self._log(tmp_path, monkeypatch, "2026-01-05")
        calls = []

        class _Slow:
            def reflect_on_final_decision(self, **kwargs):
                calls.append(1)
                return "Held up."

        results = []
        def run():
            log = make_log(tmp_path)
            start.wait()
            results.append(settlement.settle_pending("AAPL", log, _Slow(), {"holding_period_days": 5}))

        threads = [threading.Thread(target=run)
            for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        assert len(calls) == 1
        assert sorted(len(r.settled) for r in results) == [0, 1]

    def test_an_interrupted_pass_keeps_the_outcomes_it_finished(self, tmp_path, monkeypatch):
        log = self._log(tmp_path, monkeypatch, "2026-01-05", "2026-01-12")

        class _Interrupted:
            calls = 0

            def reflect_on_final_decision(self, **kwargs):
                _Interrupted.calls += 1
                if _Interrupted.calls == 2:
                    raise KeyboardInterrupt
                return "Held up."

        with pytest.raises(KeyboardInterrupt):
            settlement.settle_pending("AAPL", log, _Interrupted(), {"holding_period_days": 5})

        assert [e["date"] for e in log.get_pending_entries()] == ["2026-01-12"]

    def test_a_price_request_that_fails_is_reported_not_taken_for_not_due(self, tmp_path, monkeypatch):
        from finbotagents.dataflows.errors import VendorUnavailableError

        log = self._log(tmp_path, monkeypatch, "2026-01-05")

        def down(*args, **kwargs):
            raise VendorUnavailableError("Yahoo Finance request failed: TimeoutError")

        monkeypatch.setattr(settlement, "get_closes", down)

        result = settlement.settle_pending("AAPL", log, object(), {"holding_period_days": 5})

        assert result.settled == [] and "prices unavailable" in result.failed[0][2]


@pytest.mark.unit
def test_any_failure_to_price_a_decision_is_reported(tmp_path, monkeypatch):
    log = make_log(tmp_path)
    log.store_decision("AAPL", "2026-01-05", DECISION_BUY)

    def broken(*args, **kwargs):
        raise RuntimeError("vendor outage")

    monkeypatch.setattr(settlement, "get_closes", broken)

    result = settlement.settle_pending("AAPL", log, object(), {"holding_period_days": 5})

    assert result.settled == [] and "vendor outage" in result.failed[0][2]


@pytest.mark.unit
def test_a_run_does_not_wait_on_another_settlement_pass(tmp_path):
    """The other pass settles the same log; a run's step goes on without waiting."""
    import threading
    import time

    log = make_log(tmp_path)
    log.store_decision("AAPL", "2026-01-05", DECISION_BUY)
    held, release = threading.Event(), threading.Event()

    def other_pass():
        with make_log(tmp_path).settling():
            held.set()
            release.wait(5)

    worker = threading.Thread(target=other_pass)
    worker.start()
    held.wait(5)
    started = time.monotonic()
    result = settlement.settle_all_pending(log, object(), {"holding_period_days": 5}, wait=False)
    elapsed = time.monotonic() - started
    release.set()
    worker.join()

    assert elapsed < 1 and result.settled == [] and result.failed == []
