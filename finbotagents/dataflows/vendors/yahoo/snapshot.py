"""Load date-verified market rows for the market analyst."""

from __future__ import annotations

import pandas as pd

from finbotagents.dataflows.errors import NoMarketDataError
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.yahoo.common import price_text
from finbotagents.dataflows.vendors.yahoo.ohlcv import load_ohlcv


def load_verified_market_rows(
    symbol: str, as_of_date: str, *, history_rows: int | None = None, interval: str = "1d",
) -> pd.DataFrame:
    """OHLCV on or before as_of_date, date-sorted. Raises NoMarketDataError if nothing usable.

    ``load_ohlcv`` already normalizes the Date column and filters out
    look-ahead rows, but we re-apply the cutoff defensively — this is a
    verification path, so it must not trust its input to be pre-filtered.
    """
    # As reported: this snapshot is quoted by the agents as exact prices, so a
    # gap-filled cell would put the previous session's number under this date.
    window = {"history_rows": history_rows, "interval": interval} if history_rows is not None else {}
    data = load_ohlcv(symbol, as_of_date, fill_gaps=False, **window)
    if data is None or data.empty:
        raise NoMarketDataError(symbol, normalize_symbol(symbol), "no price rows")

    df = data.copy()
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"])
    df = df[df["Date"] <= pd.to_datetime(as_of_date)].sort_values("Date")
    if df.empty:
        raise NoMarketDataError(symbol, normalize_symbol(symbol), f"no price rows on or before {as_of_date}")
    return df



def _fmt(value) -> str:
    if value is None or pd.isna(value):
        return "N/A"
    if isinstance(value, pd.Timestamp):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return price_text(value)
    return str(value)
