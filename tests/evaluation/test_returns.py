import pandas as pd
import pytest

from finbotagents import returns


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

    raw, alpha, days, resolved = returns.fetch_returns("NVDA", "2026-06-01", 21, benchmark="SPY")

    assert days == 21 and resolved is not None, (raw, alpha, days, resolved)


def _closes(by_symbol):
    """A get_closes stand-in serving each symbol's series between the dates asked."""

    def get_closes(symbol, start_date, end_date):
        series = by_symbol[symbol]
        return series[(series.index >= start_date) & (series.index < end_date)]

    return get_closes


@pytest.mark.unit
class TestSettlementWindow:
    """Stock and benchmark are measured over the same dates, whatever their calendars."""

    def test_a_seven_day_market_is_scored_against_the_benchmark_over_the_same_dates(
        self, monkeypatch
    ):
        coin = pd.Series(
            [100.0 + i for i in range(10)], index=pd.date_range("2026-01-03", periods=10, freq="D")
        )
        weekdays = pd.bdate_range("2025-12-29", "2026-01-16")
        spy = pd.Series([400.0 + 2 * i for i in range(len(weekdays))], index=weekdays)
        monkeypatch.setattr(returns, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        raw, alpha, days, resolved = returns.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY")

        # Decided Sat 3, the coin is held Sun 4 -> Fri 9; SPY over the same span is Fri 2 -> Fri 9.
        assert resolved == "2026-01-09"
        assert raw == pytest.approx(106.0 / 101.0 - 1)
        assert alpha == pytest.approx(raw - (spy["2026-01-09"] / spy["2026-01-02"] - 1))

    def test_bars_stamped_in_different_time_zones_meet_on_their_dates(self, monkeypatch):
        # Yahoo stamps a coin's daily bar at midnight UTC and SPY's at midnight
        # New York, five hours later: the same day, not the day after.
        coin = pd.Series(
            [100.0 + i for i in range(10)],
            index=pd.date_range("2026-01-03", periods=10, freq="D", tz="UTC"),
        )
        weekdays = pd.bdate_range("2025-12-29", "2026-01-16", tz="America/New_York")
        spy = pd.Series([400.0 + 2 * i for i in range(len(weekdays))], index=weekdays)
        monkeypatch.setattr(returns, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        raw, alpha, _, resolved = returns.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY")

        assert resolved == "2026-01-09"
        spy_by_day = spy.tz_localize(None)
        assert alpha == pytest.approx(
            raw - (spy_by_day["2026-01-09"] / spy_by_day["2026-01-02"] - 1)
        )

    def test_the_outcome_waits_for_the_benchmark_to_trade_through_the_window(self, monkeypatch):
        coin = pd.Series(
            [100.0 + i for i in range(10)], index=pd.date_range("2026-01-03", periods=10, freq="D")
        )
        spy = pd.Series(
            [400.0, 401.0, 402.0], index=pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
        )
        monkeypatch.setattr(returns, "get_closes", _closes({"BTC-USD": coin, "SPY": spy}))

        assert returns.fetch_returns("BTC-USD", "2026-01-03", 5, "SPY") == (None, None, None, None)

    def test_a_missing_close_is_skipped_not_scored(self, monkeypatch):
        idx = pd.bdate_range("2026-01-05", periods=8)
        stock = pd.Series(
            [100.0, float("nan"), 101.0, 102.0, 103.0, 104.0, 105.0, 106.0], index=idx
        )
        spy = pd.Series([400.0 + i for i in range(8)], index=idx)
        monkeypatch.setattr(returns, "get_closes", _closes({"NVDA": stock, "SPY": spy}))

        raw, alpha, _, resolved = returns.fetch_returns("NVDA", "2026-01-05", 5, "SPY")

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
        monkeypatch.setattr(
            returns, "get_closes", _closes({"600519.SS": stock, "000001.SS": index})
        )
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-01-13 01:12", tz="UTC"))

        # Decided Mon 5: entry Tue 6, exit five sessions later on Tue 13, today.
        assert returns.fetch_returns("600519.SS", "2026-01-05", 5, "000001.SS") == (
            None,
            None,
            None,
            None,
        )

        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-01-14 01:12", tz="UTC"))
        assert returns.fetch_returns("600519.SS", "2026-01-05", 5, "000001.SS")[3] == "2026-01-13"

    def test_a_decision_before_a_long_market_closure_settles(self, monkeypatch):
        # The exchange is shut Thu 1 to Wed 7 October.
        days = pd.bdate_range("2026-09-21", "2026-10-30")
        days = days[(days < "2026-10-01") | (days > "2026-10-07")]
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        index = pd.Series([3000.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(
            returns, "get_closes", _closes({"600519.SS": stock, "000001.SS": index})
        )
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-11-02 08:00", tz="UTC"))

        raw, alpha, days_held, resolved = returns.fetch_returns(
            "600519.SS", "2026-09-29", 5, "000001.SS"
        )

        # Entry Wed 30 September, then five sessions from Thu 8 October.
        assert resolved == "2026-10-14" and days_held == 5

    def test_a_market_whose_clocks_skip_midnight_still_settles(self, monkeypatch):
        # Santiago springs forward at midnight: 2026-09-06 has no 00:00.
        days = pd.bdate_range("2026-08-21", "2026-09-04", tz="America/Santiago")
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        index = pd.Series([6000.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(returns, "get_closes", _closes({"SQM-B.SN": stock, "^IPSA": index}))
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-09-06 15:00", tz="UTC"))

        assert returns.fetch_returns("SQM-B.SN", "2026-08-24", 5, "^IPSA")[3] == "2026-09-01"

    def test_a_benchmark_shut_past_the_window_is_fetched_again(self, monkeypatch):
        days = pd.bdate_range("2026-09-14", "2026-10-30")
        stock = pd.Series([100.0 + i for i in range(len(days))], index=days)
        shut = days[(days < "2026-09-30") | (days > "2026-10-20")]
        index = pd.Series([3000.0 + i for i in range(len(shut))], index=shut)
        monkeypatch.setattr(returns, "get_closes", _closes({"AAPL": stock, "000001.SS": index}))
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-11-02 08:00", tz="UTC"))

        assert returns.fetch_returns("AAPL", "2026-09-29", 5, "000001.SS")[3] == "2026-10-07"

    def test_a_series_with_no_usable_close_stays_pending(self, monkeypatch):
        # Yahoo can answer with a dated, time-zoned frame whose closes are all missing.
        days = pd.bdate_range("2026-01-02", "2026-01-30", tz="America/New_York")
        empty = pd.Series([float("nan")] * len(days), index=days)
        index = pd.Series([400.0 + i for i in range(len(days))], index=days)
        monkeypatch.setattr(returns, "get_closes", _closes({"NVDA": empty, "SPY": index}))
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-02-02 12:00", tz="UTC"))

        assert returns.fetch_returns("NVDA", "2026-01-05", 5, "SPY") == (None, None, None, None)

    def test_a_window_that_cannot_have_traded_asks_for_no_prices(self, monkeypatch):
        monkeypatch.setattr(returns, "_now", lambda: pd.Timestamp("2026-01-08 22:00", tz="UTC"))
        monkeypatch.setattr(returns, "get_closes", lambda *a: pytest.fail("fetched prices"))

        assert returns.fetch_returns("NVDA", "2026-01-05", 5, "SPY") == (None, None, None, None)


@pytest.mark.unit
def test_a_close_that_is_not_a_price_is_skipped_not_scored(monkeypatch):
    """A zero close would score as an infinite return and corrupt the aggregate."""
    idx = pd.bdate_range("2026-01-05", periods=8)
    stock = pd.Series([0.0, 100.0, 101.0, 102.0, 103.0, 104.0, 105.0, 106.0], index=idx)
    spy = pd.Series([400.0 + i for i in range(8)], index=idx)
    monkeypatch.setattr(returns, "get_closes", _closes({"NVDA": stock, "SPY": spy}))

    raw, alpha, _, _ = returns.fetch_returns("NVDA", "2026-01-02", 5, "SPY")

    assert raw == pytest.approx(105.0 / 100.0 - 1)  # the window opens on the first real close
