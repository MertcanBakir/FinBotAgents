"""Yahoo analyst price targets and current valuation observations."""

import math
from datetime import date

import yfinance as yf

from finbotagents.dataflows.date_window import get_current_date
from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.symbols import normalize_symbol, safe_ticker_component
from finbotagents.dataflows.vendors.yahoo.common import yf_retry
from finbotagents.dataflows.vendors.yahoo.fundamentals import (
    _MAIN_UNIT,
    profile_capture,
    recent_identity_profile,
    record_profile_reuse,
)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        return None
    return value


def _observation(ticker, as_of_date, _name, fetch):
    """Fetch current Yahoo data only; historical live observations are unavailable."""
    symbol = safe_ticker_component(normalize_symbol(ticker))
    today = get_current_date()
    day = date.fromisoformat(as_of_date or today).isoformat()
    if day < today:
        return {"source": "Yahoo Finance", "unavailable": "Historical observations are not available."}
    data = fetch(symbol, day)
    if not data:
        return {"source": "Yahoo Finance", "unavailable": "No usable data returned."}
    return {"source": "Yahoo Finance", "observed_on": today, **data}


def get_analyst_price_targets(ticker, as_of_date=None):
    def fetch(symbol, _day):
        profile = recent_identity_profile(symbol, _day)
        raw = {
            "current": profile.get("currentPrice"), "currency": profile.get("currency"),
            **{key: profile.get(f"target{key.title()}Price") for key in ("low", "high", "mean", "median")},
        }
        if (raw["currency"] and all((_number(raw[k]) or 0) > 0
                                    for k in ("current", "low", "high", "mean", "median"))
                and raw["low"] <= raw["median"] <= raw["high"]
                and raw["low"] <= raw["mean"] <= raw["high"]):
            record_profile_reuse(_day)
        else:
            raw = yf_retry(lambda: yf.Ticker(symbol).get_analyst_price_targets()) or {}
        targets = {key: _number(raw.get(key)) for key in ("current", "low", "high", "mean", "median")}
        if not any(targets[key] is not None for key in ("low", "high", "mean", "median")):
            return {}
        try:
            currency = raw.get("currency") or profile.get("currency")
            if not currency and profile_capture.get() is None:
                currency = (yf_retry(lambda: yf.Ticker(symbol).get_info()) or {}).get("currency")
        except VendorUnavailableError:
            currency = None
        targets["quote_currency"] = currency
        targets["target_currency"] = currency if currency not in _MAIN_UNIT else None
        current, median = targets["current"], targets["median"]
        if targets["target_currency"] and current and current > 0 and median is not None:
            targets["median_vs_reference_pct"] = round((median / current - 1) * 100, 2)
        return targets

    return _observation(ticker, as_of_date, "price_targets", fetch)
