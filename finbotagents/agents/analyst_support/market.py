"""Market data loading and shared technical calculations."""

from dataclasses import dataclass

from finbotagents.agent_stats import track_data
from finbotagents.dataflows.errors import (
    NoMarketDataError,
    VendorError,
    VendorNotConfiguredError,
    VendorUnavailableError,
)
from finbotagents.dataflows.market_data import MarketData
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.tiingo import load_daily_prices
from finbotagents.dataflows.vendors.yahoo.candles import latest_daily_candle
from finbotagents.dataflows.vendors.yahoo.snapshot import load_verified_market_rows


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


@dataclass(frozen=True)
class MarketEvidence:
    """One shared market-data snapshot for the report and local findings."""

    reason: str | None = None
    data: object = None
    candle: object = None
    latest_price: object = None
    completed: object = None
    groups: object = None
    calculated: object = None
    zones: object = None


def prepare_market_calculations(completed, profile):
    """Calculate the shared report and findings evidence once from completed candles."""
    from finbotagents.technical_analysis.indicators import calculate_indicators, profile_indicators
    from finbotagents.technical_analysis.zones import calculate_scipy_zones

    missing = {column: float("nan") for column in ("Open", "High", "Low", "Volume") if column not in completed}
    if missing:
        completed = completed.assign(**missing)
    available = profile_indicators(profile)
    groups = {group: available[group] for group in profile["market_groups"]}
    if "obv" in groups:
        groups["obv"] = groups["obv"][1:]
    calculated = calculate_indicators(completed, groups, profile["target_days"])
    atr = calculated.get(available["atr"][0].name)
    zones = calculate_scipy_zones(completed, profile["zone_lookback"], atr.values if atr is not None else None)
    return completed, groups, calculated, zones


def collect_market_evidence(state):
    """Load prices, select completed candles and calculate the shared evidence."""
    from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon

    horizon = parse_analysis_horizon(state.get("analysis_horizon"))
    profile = HORIZON_CONFIG[horizon]
    try:
        data = load_prices(state["company_of_interest"], state["trade_date"],
                           history_rows=profile["history_rows"], interval=profile["primary_timeframe"])
    except NoMarketDataError:
        return MarketEvidence(reason="no_market_data")
    except VendorUnavailableError as exc:
        reason = "providers_unavailable" if str(exc) == "Yahoo and Tiingo market data unavailable" else "provider_unavailable"
        return MarketEvidence(reason=reason)
    rows = data.rows if isinstance(data, MarketData) else data
    if rows is None or rows.empty:
        return MarketEvidence(reason="no_market_data")
    candle = data.latest_candle if isinstance(data, MarketData) else latest_daily_candle(rows)
    completed = rows if candle.closed is True else rows.iloc[:-1]
    if completed.empty:
        return MarketEvidence(reason="no_completed_candle", candle=candle, latest_price=rows["Close"].iloc[-1])
    completed, groups, calculated, zones = prepare_market_calculations(completed, profile)
    return MarketEvidence(data=data if isinstance(data, MarketData) else None, candle=candle,
                          latest_price=rows["Close"].iloc[-1], completed=completed,
                          groups=groups, calculated=calculated, zones=zones)


def market_findings_from_evidence(state, evidence):
    from finbotagents.horizons import parse_analysis_horizon
    from finbotagents.technical_analysis.key_findings import (
        build_market_findings,
        unavailable_market_findings,
    )

    horizon = parse_analysis_horizon(state.get("analysis_horizon"))
    if evidence.reason:
        return unavailable_market_findings(state, horizon, evidence.reason)
    return build_market_findings(state, horizon, evidence.completed, evidence.groups,
                                 evidence.calculated, evidence.zones, evidence.data)


def run_market_findings(state):
    """Collect market evidence without creating a graph or calling an LLM."""
    return market_findings_from_evidence(state, collect_market_evidence(state))
