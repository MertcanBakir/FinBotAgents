"""Historical closes for performance evaluation."""

import pandas as pd
import yfinance as yf

from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.yahoo.common import yf_retry


def get_closes(symbol: str, start_date: str, end_date: str) -> pd.Series:
    """Daily closes from ``start_date`` up to, not including, ``end_date``."""
    canonical = normalize_symbol(symbol)
    history = yf_retry(lambda: yf.Ticker(canonical).history(start=start_date, end=end_date))
    return history["Close"] if history is not None and "Close" in history else pd.Series(dtype=float)
