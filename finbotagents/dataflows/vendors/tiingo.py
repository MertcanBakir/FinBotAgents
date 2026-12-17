"""Tiingo end-of-day adjusted equity prices for the Market Analyst."""
import os
import re

import pandas as pd
import requests

from finbotagents.analyst_metrics import http_attempt
from finbotagents.dataflows.errors import (
    NoMarketDataError,
    VendorNotConfiguredError,
    VendorUnavailableError,
)
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.yahoo.ohlcv import _assert_ohlcv_not_stale


def tiingo_symbol(symbol):
    """Allow ordinary US ticker syntax only; do not guess other markets."""
    raw = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z]{1,5}", raw) or normalize_symbol(raw) != raw:
        raise NoMarketDataError(symbol, detail="No verified Tiingo equity symbol mapping")
    return raw


def load_daily_prices(symbol, as_of_date, *, history_rows, interval="1d"):
    if interval != "1d" or history_rows < 1:
        raise ValueError("Tiingo requires a positive daily history window")
    key = os.getenv("TIINGO_API_KEY", "").strip()
    if not key:
        raise VendorNotConfiguredError("TIINGO_API_KEY is not configured")
    canonical = tiingo_symbol(symbol)
    day = pd.Timestamp(as_of_date).normalize()
    start = day - pd.Timedelta(days=history_rows * 2 + 30)
    try:
        with http_attempt():
            response = requests.get(
                f"https://api.tiingo.com/tiingo/daily/{canonical}/prices",
                params={"startDate": start.strftime("%Y-%m-%d"), "endDate": day.strftime("%Y-%m-%d")},
                headers={"Authorization": f"Token {key}"}, timeout=10, allow_redirects=False,
            )
        if response.status_code == 404:
            raise NoMarketDataError(symbol, detail="Tiingo symbol not found")
        if response.status_code != 200:
            raise VendorUnavailableError(f"Tiingo returned HTTP {response.status_code}")
        records = response.json()
    except (requests.RequestException, ValueError):
        raise VendorUnavailableError("Tiingo price request failed") from None
    if not isinstance(records, list):
        raise VendorUnavailableError("Tiingo returned an unexpected response")
    columns = {"date": "Date", "adjOpen": "Open", "adjHigh": "High", "adjLow": "Low",
               "adjClose": "Close", "adjVolume": "Volume"}
    data = pd.DataFrame(records).rename(columns=columns)
    if not {"Date", "Close"}.issubset(data.columns):
        raise NoMarketDataError(symbol, detail="Tiingo returned no usable adjusted prices")
    data = data.reindex(columns=list(columns.values()))
    data["Date"] = pd.to_datetime(data["Date"], errors="coerce", utc=True).dt.tz_localize(None)
    for column in ("Open", "High", "Low", "Close", "Volume"):
        data[column] = pd.to_numeric(data[column], errors="coerce")
    now = pd.Timestamp.now(tz="UTC")
    cutoff = now.tz_localize(None) - pd.Timedelta(hours=48)
    data = data.dropna(subset=["Date", "Close"])
    data = data[(data.Date <= day) & (data.Date <= cutoff) & (data.Close > 0)
                & (data.Close < float("inf"))]
    data = data.sort_values("Date").drop_duplicates("Date", keep=False).tail(history_rows).copy()
    if data.empty:
        raise NoMarketDataError(symbol, detail="Tiingo returned no confirmed completed prices")
    _assert_ohlcv_not_stale(data, as_of_date, symbol)
    data.attrs["tiingo_completed_at"] = now.isoformat()
    data.attrs["source_symbol"] = canonical
    return data
