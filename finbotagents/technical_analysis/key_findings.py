"""Deterministic market evidence from the same calculations used by the report."""
import math

import pandas as pd

from finbotagents.horizons import HORIZON_CONFIG
from finbotagents.technical_analysis.indicators import _percentage_change


def _number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _base(state, horizon):
    return {"schema_version": 1, "analyst": "market", "symbol": state["company_of_interest"],
            "analysis_date": state["trade_date"], "horizon": horizon}


def _record_missing_values(value, missing, path=""):
    """Every null finding has a corresponding reason at its JSON path."""
    if isinstance(value, dict):
        for key, item in value.items():
            _record_missing_values(item, missing, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _record_missing_values(item, missing, f"{path}[{index}]")
    elif value is None:
        missing.setdefault(path, "insufficient_or_invalid_data")


def unavailable_market_findings(state, horizon, reason):
    return {**_base(state, horizon), "last_completed_candle_date": None, "source": None,
            "adjustment": None, "currency": None, "completed_bars": 0,
            "status": "unavailable", "findings": {}, "unavailable": {"market_data": reason}}


def build_market_findings(state, horizon, rows, groups, calculated, zones, market_data):
    profile = HORIZON_CONFIG[horizon]
    missing = {}
    findings = {}

    def value(name, offset=0):
        result = calculated.get(name)
        v = _number(result.values.iloc[-1-offset]) if result is not None and len(result.values) > offset else None
        if v is None:
            missing[name if not offset else f"{name}_lag_{offset}"] = "insufficient_or_invalid_data"
        return v

    close = _number(rows["Close"].iloc[-1])
    findings["close"] = close
    if close is None:
        missing["close"] = "insufficient_or_invalid_data"
    for family in ("sma", "ema"):
        if family not in groups:
            continue
        averages = {}
        vals = []
        for period, spec in zip(profile[family], groups[family], strict=True):
            current = value(spec.name)
            previous = value(spec.name, profile["target_days"])
            vals.append(current)
            averages[str(period)] = {"value": current,
                "price_to_ma_pct": _number(_percentage_change(close, current)) if close is not None and current is not None else None,
                f"slope_{profile['target_days']}_bars_pct": _number(_percentage_change(current, previous)) if current is not None and previous is not None else None}
        averages["fast_vs_slow_pct"] = _number(_percentage_change(*vals)) if all(v is not None for v in vals) else None
        findings[family] = averages
    for group in ("rsi", "rvol"):
        if group in groups:
            name = groups[group][0].name
            findings[name] = value(name)
    if "macd" in groups:
        names = [s.name for s in groups["macd"]]
        components = [value(name) for name in names]
        macd = dict(zip(("macd", "signal", "histogram"), components, strict=True))
        hist = [value(names[2], n) for n in (2, 1, 0)]
        if all(v is not None for v in hist):
            a, b, c = map(abs, hist)
            macd["histogram_abs_change_3_bars"] = "expanding" if a < b < c else "contracting" if a > b > c else "not steadily expanding or contracting"
        else:
            macd["histogram_abs_change_3_bars"] = None
        findings["macd_" + "_".join(map(str, profile["macd"]))] = macd
    if "adx" in groups:
        name = groups["adx"][0].name
        current, previous = value(name), value(name, 5)
        findings[name] = {"value": current, "change_5_bars_points": _number(current - previous) if current is not None and previous is not None else None}
    name = groups["atr"][0].name
    atr = value(name)
    findings[name] = {"value": atr, "atr_pct": _number(100 * atr / close) if atr is not None and close is not None and close > 0 else None}
    if "roc" in groups:
        findings["roc_pct"] = {str(period): value(spec.name) for period, spec in zip(profile["roc"], groups["roc"], strict=True)}
    if "obv" in groups:
        spec = groups["obv"][0]
        findings[spec.name] = value(spec.name)
    if "bollinger" in groups:
        findings[f"bollinger_{profile['bollinger'][0]}_{profile['bollinger'][1]}"] = {
            part: value(spec.name) for part, spec in zip(("middle", "upper", "lower"), groups["bollinger"], strict=True)}
    atr_series = calculated.get(name)
    window = rows.tail(profile["zone_lookback"])
    valid_ranges = (window[["High", "Low"]].notna().all(axis=1)
                    & window[["High", "Low"]].abs().lt(float("inf")).all(axis=1)
                    & window["High"].ge(window["Low"]))
    atr_values = (atr_series.values.tail(len(window)).reset_index(drop=True)
                  if atr_series is not None else pd.Series(dtype=float))
    valid_atr = atr_values.gt(0) & atr_values.lt(float("inf"))
    eligible = (valid_ranges.reset_index(drop=True).rolling(3).sum().eq(3)
                & valid_atr.shift(1, fill_value=False))
    usable = close is not None and close > 0 and bool(eligible.any())
    if not usable:
        zone_status = "unavailable"
    elif (len(window) < profile["zone_lookback"] or not bool(valid_ranges.all())
          or not bool(valid_atr.all())):
        zone_status = "partial"
    else:
        zone_status = "available"
    if zone_status == "unavailable":
        missing["zones"] = "insufficient_or_invalid_price_or_atr_data"
    elif zone_status == "partial":
        missing["zones"] = "incomplete_price_or_atr_data"
    findings["zones"] = {"status": zone_status, "items": [
        {"side": z.side, "lookback_bars_used": z.period, "lower": z.bounds[0], "upper": z.bounds[1],
         "formation_date": z.formation_date.isoformat(), "contact_count": z.contact_count}
        for z in zones] if zone_status != "unavailable" else []}
    _record_missing_values(findings, missing)
    return {**_base(state, horizon), "last_completed_candle_date": str(rows["Date"].iloc[-1].date()),
            "source": market_data.source if market_data else None,
            "adjustment": market_data.adjustment if market_data else None,
            "currency": market_data.currency if market_data else None, "completed_bars": len(rows),
            "status": "partial" if missing else "available", "findings": findings, "unavailable": missing}
