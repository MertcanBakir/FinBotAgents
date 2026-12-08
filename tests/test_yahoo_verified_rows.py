"""Tests for verified market rows and price formatting."""

from __future__ import annotations

import pandas as pd
import pytest

import finbotagents.dataflows.vendors.yahoo.snapshot as validator
from finbotagents.dataflows.errors import NoMarketDataError


def _sample_ohlcv() -> pd.DataFrame:
    dates = pd.bdate_range("2026-04-01", "2026-05-20")
    closes = [100 + i for i in range(len(dates))]
    return pd.DataFrame({
        "Date": dates,
        "Open": [c - 0.5 for c in closes],
        "High": [c + 1.0 for c in closes],
        "Low": [c - 1.0 for c in closes],
        "Close": closes,
        "Volume": [1_000_000 + i for i in range(len(dates))],
    })


@pytest.mark.unit
class TestVerifiedRows:
    def test_excludes_future_rows_and_sorts(self, monkeypatch):
        data = pd.concat([
            _sample_ohlcv(),
            pd.DataFrame({"Date": [pd.Timestamp("2026-06-01")], "Close": [999.0]}),
        ], ignore_index=True).iloc[::-1]
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: data)
        rows = validator.load_verified_market_rows("COF", "2026-05-13")
        assert rows["Date"].is_monotonic_increasing
        assert rows["Date"].max() == pd.Timestamp("2026-05-13")
        assert 999.0 not in rows["Close"].values

    def test_previous_trading_day_for_weekend(self, monkeypatch):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: _sample_ohlcv())
        rows = validator.load_verified_market_rows("COF", "2026-05-16")
        assert rows["Date"].max() == pd.Timestamp("2026-05-15")

    @pytest.mark.parametrize("date, empty", [("2020-01-01", False), ("2026-05-13", True)])
    def test_missing_rows_raise(self, monkeypatch, date, empty):
        monkeypatch.setattr(validator, "load_ohlcv", lambda s, d, fill_gaps=True: pd.DataFrame() if empty else _sample_ohlcv())
        with pytest.raises(NoMarketDataError):
            validator.load_verified_market_rows("COF", date)


@pytest.mark.unit
class TestPricesKeepTheirDigits:
    """A price prints with its significant digits: a sub-cent coin is not 0.00, a rate keeps its pips."""

    @pytest.mark.parametrize("value, text", [
        (0.00000503123456, "0.00000503123"),
        (1.123456, "1.12346"),
        (763.960022, "763.96"),
        (81074.1875, "81074.19"),
        (100.0, "100.00"),
        (-0.0012345678, "-0.00123457"),
        (0.0, "0.00"),
    ])
    def test_price_text(self, value, text):
        from finbotagents.dataflows.vendors.yahoo.common import price_text
        assert price_text(value) == text

    def test_the_price_table_shows_a_sub_cent_close(self, monkeypatch):
        from finbotagents.dataflows.vendors.yahoo import market

        days = pd.bdate_range("2026-05-11", "2026-05-15")
        frame = pd.DataFrame({"Open": 0.00000501, "High": 0.00000512, "Low": 0.00000499,
                              "Close": 0.00000503, "Volume": 10**9}, index=days)

        class _Ticker:
            def __init__(self, symbol):
                pass

            def history(self, **kwargs):
                return frame

        monkeypatch.setattr(market.yf, "Ticker", _Ticker)
        text = market.get_YFin_data_online("SHIB-USD", "2026-05-11", "2026-05-15")
        assert "0.00000503" in text and ",0.0," not in text
