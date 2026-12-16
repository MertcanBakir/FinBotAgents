"""Market presentation contract for Research Manager context."""

import re
from collections.abc import Mapping

from finbotagents.agents.analyst_support.market.calculations import zone_distances
from finbotagents.agents.analyst_support.research_formatting import (
    _COMMON,
    _OMIT,
    _label,
    _render_mapping,
)

INCLUDED_FIELDS = _COMMON | frozenset({"last_completed_candle_date", "adjustment", "close", "sma", "ema", "price_to_ma_pct", "fast_vs_slow_pct", "macd", "signal", "histogram", "histogram_abs_change_3_bars", "change_5_bars_points", "atr_pct", "roc_pct", "middle", "upper", "lower", "zones", "side", "lookback_bars_used", "formation_date", "contact_count"})

EXCLUDED_FIELDS = _OMIT

_MARKET_DYNAMIC = re.compile(r"(?:\d+|(?:rsi|rvol|adx|atr|obv_change)_\d+|macd_\d+_\d+_\d+|bollinger_\d+_\d+|slope_\d+_bars_pct)")

_MARKET_UNAVAILABLE = re.compile(
    r"(?:close_\d+_(?:sma|ema)|(?:macd|macds|macdh)_\d+,\d+,\d+|"
    r"(?:rsi|atr|rvol|adx|roc|obv_change)_\d+|"
    r"bollinger_(?:middle|upper|lower)_\d+_\d+)(?:_lag_\d+)?"
)


DYNAMIC_FIELDS = (_MARKET_DYNAMIC,)
UNAVAILABLE_DYNAMIC_FIELDS = (_MARKET_UNAVAILABLE,)


def contract_key(key: object, *, parent: str = "") -> bool:
    if not isinstance(key, str):
        return False
    if key in INCLUDED_FIELDS:
        return True
    return any(pattern.fullmatch(key) for pattern in DYNAMIC_FIELDS)


def allowed_unavailable(key: object) -> bool:
    if not isinstance(key, str):
        return False
    parts = [part for part in re.split(r"[.\[\]]+", key) if part and not part.isdigit()]
    if not parts:
        return False
    return all(contract_key(part) or part == "market_data" or any(pattern.fullmatch(part) for pattern in UNAVAILABLE_DYNAMIC_FIELDS) for part in parts)




def _market_zones(findings: Mapping) -> list[str]:
    return [f"- Zone {i} price position: {position}; distance to zone: {distance:.12g}; distance: {percentage:.12g}% of reference price"
            for i, position, distance, percentage in zone_distances(findings)]




def prepare(findings):
    return findings


def render_group(key, value):
    return _render_mapping(value, _label(key), analyst="market", compact_number=compact_number, number_key=number_key)


def additional_lines(findings, original):
    return _market_zones(findings)


def compact_number(key):
    return bool(re.fullmatch(r"(?:rsi|adx)_\d+", key))


def number_key(key, label):
    return "adx_14" if key == "value" and re.fullmatch(r"adx \d+", label) else key
