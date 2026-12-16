"""Prepare indicator and zone inputs from completed candles."""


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


def zone_distances(findings):
    """Return valid zone positions and distances from the reference close."""
    import math
    from collections.abc import Mapping

    zones = findings.get("zones")
    close = findings.get("close")
    if not isinstance(zones, Mapping) or not isinstance(zones.get("items"), list):
        return []
    if isinstance(close, bool) or not isinstance(close, (int, float)) or not math.isfinite(close) or close <= 0:
        return []
    result = []
    for i, zone in enumerate(zones["items"], 1):
        if not isinstance(zone, Mapping):
            continue
        lo, hi = zone.get("lower"), zone.get("upper")
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in (lo, hi)) or lo > hi:
            continue
        position = "below" if close < lo else "above" if close > hi else "inside"
        distance = lo - close if close < lo else close - hi if close > hi else 0
        result.append((i, position, distance, distance / close * 100))
    return result
