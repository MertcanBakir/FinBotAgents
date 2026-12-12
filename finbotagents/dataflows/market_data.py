"""Provider-independent daily market data passed to the Market Analyst."""
from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class DailyCandle:
    date: str | None = None
    closed: bool | None = None
    as_of_timestamp: str | None = None
    timezone: str | None = None
    timestamp_basis: str | None = None


@dataclass(frozen=True)
class MarketData:
    rows: pd.DataFrame
    source: str
    source_symbol: str
    currency: str | None
    timezone: str | None
    observed_at: str | None
    adjustment: str
    latest_candle: DailyCandle
