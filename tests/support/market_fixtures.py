"""Market price rows for deterministic findings tests."""

import pandas as pd


def _rows_for_findings(count=350):
    close = pd.Series(range(100, 100 + count), dtype=float)
    rows = pd.DataFrame({"Date": pd.bdate_range(end="2026-11-03", periods=count),
                         "Open": close, "High": close + 1, "Low": close - 1,
                         "Close": close, "Volume": 1000.0})
    rows.attrs["yahoo_daily_provenance"] = {"observed_at": "2026-11-04T13:00:00+00:00",
                                             "exchange_timezone": "America/New_York"}
    return rows

