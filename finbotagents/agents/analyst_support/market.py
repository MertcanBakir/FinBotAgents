"""Market data loading and validated indicator-group selection."""
import json

from finbotagents.agent_stats import track_data
from finbotagents.dataflows.errors import (
    VendorError,
    VendorNotConfiguredError,
    VendorUnavailableError,
)
from finbotagents.dataflows.market_data import MarketData
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.tiingo import load_daily_prices
from finbotagents.dataflows.vendors.yahoo.candles import latest_daily_candle
from finbotagents.dataflows.vendors.yahoo.snapshot import load_verified_market_rows

MAX_GROUPS = 8


@track_data("market_price_history")
def load_prices(symbol, date, *, history_rows, interval):
    yahoo = None
    try:
        yahoo = load_verified_market_rows(symbol, date, history_rows=history_rows, interval=interval)
    except VendorError as yahoo_error:
        try:
            rows = load_daily_prices(symbol, date, history_rows=history_rows, interval=interval)
        except VendorNotConfiguredError:
            raise yahoo_error from None
        except VendorError as tiingo_error:
            raise VendorUnavailableError("Yahoo and Tiingo market data unavailable") from tiingo_error
        return _market_data(rows, symbol, "tiingo")
    # A shorter history is usable, but check whether Tiingo can improve it.
    if len(yahoo) < history_rows:
        try:
            alternative = load_daily_prices(symbol, date, history_rows=history_rows, interval=interval)
            # Never replace a more recent Yahoo observation with an older one.
            candle = latest_daily_candle(yahoo)
            confirmed = yahoo if candle.closed is True else yahoo.iloc[:-1]
            if (len(alternative) > len(confirmed) and not confirmed.empty and
                    alternative["Date"].max() >= confirmed["Date"].max()):
                return _market_data(alternative, symbol, "tiingo")
        except VendorError:
            pass
    return _market_data(yahoo, symbol, "yfinance")


def _market_data(rows, symbol, source):
    metadata = rows.attrs.get("yahoo_daily_provenance", {})
    candle = latest_daily_candle(rows)
    return MarketData(
        rows=rows, source=source,
        source_symbol=rows.attrs.get("source_symbol", normalize_symbol(symbol)),
        currency=metadata.get("currency"), timezone=metadata.get("exchange_timezone"),
        observed_at=(metadata.get("observed_at") if source == "yfinance"
                     else rows.attrs.get("tiingo_completed_at")),
        adjustment="split_dividend_adjusted" if source == "tiingo" else "yfinance_auto_adjust",
        latest_candle=candle,
    )


def select_indicator_groups(text, optional, required):
    selected = list(required)
    notes = []
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2][:-3].strip()
    try:
        items = json.loads(text)["groups"]
    except (ValueError, KeyError, TypeError):
        return selected, ["No readable optional indicator group selection."]
    if not isinstance(items, list):
        return selected, ["No readable optional indicator group selection."]
    invalid_count = 0
    overflow = False
    for item in items:
        if not isinstance(item, str) or item not in optional:
            invalid_count += 1
        elif item not in selected:
            if len(selected) < MAX_GROUPS:
                selected.append(item)
            else:
                overflow = True
    if invalid_count:
        notes.append(f"{invalid_count} requested indicator groups are outside the allowed list.")
    if overflow:
        notes.append("Additional indicator groups omitted because the limit is eight.")
    if not any(group not in required for group in selected):
        notes.append("No optional indicator groups selected.")
    return selected, notes
