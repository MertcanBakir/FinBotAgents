"""Shared point-in-time macro collection and deterministic calculations."""
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from finbotagents.agents.analyst_support.collection import fetch_evidence, submit_context
from finbotagents.agents.analyst_support.macro.evidence import macro_windows
from finbotagents.agents.tools import get_global_news
from finbotagents.dataflows.router import route_to_vendor
from finbotagents.dataflows.vendors.fred import resolve_series_id
from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon

MACRO_INDICATORS = ("cpi", "core_pce", "fed_funds_rate", "10y_treasury", "unemployment", "yield_curve")


def _fetch(indicator, day, days):
    try:
        result = route_to_vendor("get_macro_observations", indicator, day, days)
        if isinstance(result, dict):
            return result
        return {"reason": "api_key_missing" if "FRED_API_KEY" in str(result) else "provider_error"}
    except Exception as exc:
        from finbotagents.dataflows.vendors.fred import FredNotConfiguredError
        return {"reason": "api_key_missing" if isinstance(exc, FredNotConfiguredError) else "provider_error"}


def collect_macro_evidence(state, horizons, include_news=False):
    day = state["trade_date"]
    windows = [dict(macro_windows(day, h)) for h in horizons]
    indicators = [name for name in MACRO_INDICATORS if name != "unemployment" or include_news
                  or any(HORIZON_CONFIG[h]["macro_unemployment"] for h in horizons)]
    widest = {name: max(w[name] for w in windows) for name in indicators}
    with ThreadPoolExecutor(max_workers=7 if include_news else 6) as pool:
        jobs = {name: submit_context(pool, _fetch, name, day, days) for name, days in widest.items()}
        news = submit_context(pool, fetch_evidence, get_global_news, curr_date=day, trade_date=day) if include_news else None
        return {"series": {name: job.result() for name, job in jobs.items()},
                "news": news.result() if news else None}


def _points(data, start, end):
    points = {}
    invalid_dates = []
    invalid = False
    for row in data.get("observations", []):
        try:
            day = date.fromisoformat(row["date"])
            if not start <= day <= end:
                continue
            raw = row.get("value")
            if raw in (None, "", "."):
                continue
            try:
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError("non-finite")
                points[day] = value
            except (ValueError, TypeError, OverflowError):
                invalid = True
                invalid_dates.append(day)
        except (ValueError, TypeError, KeyError, AttributeError):
            invalid = True
    return points, invalid, invalid_dates


def calculate_macro(evidence, day, horizon):
    """Calculate observations once for both the report and findings."""
    end = date.fromisoformat(day)
    windows = dict(macro_windows(day, horizon))
    calculated = {}
    for name, data in evidence["series"].items():
        if name not in MACRO_INDICATORS:
            continue
        expected_id = resolve_series_id(name)
        entry = {"series_id": data.get("series_id"), "vintage_date": data.get("vintage_date"),
                 "metadata": data.get("metadata", {}), "points": {}, "values": {}, "references": {},
                 "errors": {}}
        calculated[name] = entry
        if data.get("reason"):
            entry["reason"] = data["reason"]
            continue
        if data.get("series_id") != expected_id:
            entry["reason"] = "series_id_mismatch"
            continue
        try:
            vintage = date.fromisoformat(data["vintage_date"])
        except (KeyError, TypeError, ValueError):
            entry["reason"] = "invalid_vintage_date"
            continue
        if vintage > end:
            entry["reason"] = "vintage_after_analysis_date"
            continue
        points, invalid, invalid_dates = _points(data, end - timedelta(days=windows[name]), end)
        entry["points"] = points
        if not points:
            entry["reason"] = data.get("reason") or ("invalid_numeric_value" if invalid else "no_observations")
            continue
        latest = max(points)
        if invalid_dates and max(invalid_dates) >= latest:
            entry["latest_observation_error"] = "invalid_numeric_value"
        entry["observation_date"] = latest.isoformat()
        entry["latest"] = points[latest]
        monthly = name in {"cpi", "core_pce", "fed_funds_rate", "unemployment"}

        def ref(months, latest=latest, monthly=monthly, points=points):
            target = latest - relativedelta(months=months)
            if monthly:
                return target if target in points else None
            candidates = [d for d in points if d <= target and (target-d).days <= 7]
            return max(candidates) if candidates else None

        def inflation(months, points=points, latest=latest, ref=ref):
            reference = ref(months)
            if reference is None:
                return None, None, "reference_observation_missing"
            if points[reference] <= 0:
                return None, reference, "zero_base" if points[reference] == 0 else "invalid_numeric_value"
            if points[latest] <= 0:
                return None, reference, "invalid_numeric_value"
            return (points[latest] / points[reference] - 1) * 100, reference, None

        if name in {"cpi", "core_pce"}:
            for months, key in ((1, "mom_pct"), (12, "yoy_pct")):
                value, reference, error = inflation(months)
                if error:
                    entry["errors"][key] = error
                else:
                    entry["values"][key] = value
                    entry["references"][key] = reference.isoformat()
            for months in (3, 12):
                if months > HORIZON_CONFIG[horizon]["macro_change_months"]:
                    continue
                key = f"yoy_change_{months}m_pp"
                prior, base = ref(months), ref(months + 12)
                if "yoy_pct" not in entry["values"]:
                    entry["errors"][key] = entry["errors"]["yoy_pct"]
                elif prior is None or base is None:
                    entry["errors"][key] = "reference_observation_missing"
                elif points[base] <= 0 or points[prior] <= 0:
                    entry["errors"][key] = "zero_base" if points[base] == 0 else "invalid_numeric_value"
                else:
                    entry["values"][key] = entry["values"]["yoy_pct"] - (points[prior] / points[base] - 1) * 100
                    entry["references"][key] = [prior.isoformat(), base.isoformat()]
        else:
            entry["values"]["spread_bps" if name == "yield_curve" else "value_pct"] = points[latest] * (100 if name == "yield_curve" else 1)
            if name == "yield_curve":
                entry["values"]["inverted"] = points[latest] < 0
            for months in (1, 3, 12):
                if months > HORIZON_CONFIG[horizon]["macro_change_months"]:
                    continue
                key = f"change_{months}m_" + ("pp" if name == "unemployment" else "bps")
                reference = ref(months)
                if reference is None:
                    entry["errors"][key] = "reference_observation_missing"
                else:
                    entry["values"][key] = (points[latest] - points[reference]) * (1 if name == "unemployment" else 100)
                    entry["references"][key] = reference.isoformat()
    return calculated


def build_macro_findings(state, calculated):
    horizon = parse_analysis_horizon(state.get("analysis_horizon", "medium_3m"))
    profile = HORIZON_CONFIG[horizon]
    findings, missing = {}, {}
    for name, entry in calculated.items():
        if name == "unemployment" and not profile["macro_unemployment"]:
            continue
        output_name = "treasury_10y" if name == "10y_treasury" else name
        if name in {"cpi", "core_pce"}:
            fields = profile["macro_inflation_fields"]
        else:
            fields = ("spread_bps" if name == "yield_curve" else "value_pct", f"change_{profile['macro_change_months']}m_" + ("pp" if name == "unemployment" else "bps"))
            if name == "yield_curve" and horizon == "long_12m":
                fields += ("inverted",)
        if "observation_date" not in entry:
            missing[output_name] = entry["reason"]
            continue
        if entry.get("latest_observation_error"):
            missing[f"{output_name}.latest_observation"] = entry["latest_observation_error"]
        result = {"series_id": entry["series_id"], "observation_date": entry["observation_date"], "vintage_date": entry["vintage_date"]}
        metadata = entry.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        if isinstance(metadata.get("frequency"), str) and metadata["frequency"]:
            result["frequency"] = metadata["frequency"]
        units = metadata.get("units_short") or metadata.get("units")
        result["observation_unit"] = units if isinstance(units, str) and units else "unknown"
        # Keep the already collected observation and comparison observations;
        # they are separate from the selected derived changes below.
        latest = entry.get("latest")
        if name in {"cpi", "core_pce", "yield_curve"} and isinstance(latest, (int, float)) and math.isfinite(latest):
            result["observation_value"] = latest
        refs = {}
        reference_observations = {}
        for field in fields:
            if field in entry["values"] and (isinstance(entry["values"][field], bool) or math.isfinite(entry["values"][field])):
                result[field] = entry["values"][field]
                if field in entry["references"]:
                    reference = entry["references"][field]
                    refs[field] = reference
                    dates = reference if isinstance(reference, list) else [reference]
                    observations = []
                    for reference_date in dates:
                        try:
                            point = entry.get("points", {}).get(date.fromisoformat(reference_date))
                        except (TypeError, ValueError):
                            continue
                        if isinstance(point, (int, float)) and math.isfinite(point):
                            observations.append({"date": reference_date, "value_in_observation_unit": point})
                    if observations:
                        reference_observations[field] = observations
            else:
                missing[f"{output_name}.{field}"] = entry["errors"].get(field, "invalid_numeric_value")
        if any(field in result for field in fields):
            if refs:
                result["reference_dates"] = refs
            if reference_observations:
                result["reference_observations"] = reference_observations
            findings[output_name] = result
    return {"schema_version": 1, "analyst": "macro", "symbol": state["company_of_interest"],
            "analysis_date": state["trade_date"], "horizon": horizon,
            "status": "unavailable" if not findings else "partial" if missing else "available",
            "source": "FRED", "findings": findings, "unavailable": missing}


def render_macro(entry):
    if "observation_date" not in entry:
        return "DATA_UNAVAILABLE: " + entry.get("reason", "no_observations")
    meta = entry["metadata"]
    lines = [f"## FRED: {meta.get('title', entry['series_id'])} ({entry['series_id']})",
             f"- Units: {meta.get('units_short') or meta.get('units', '')}",
             f"- Frequency: {meta.get('frequency', '')}", f"- Vintage: {entry['vintage_date']}",
             f"Latest observation: {entry['observation_date']}: {entry['latest']:.2f}"]
    if entry.get("latest_observation_error"):
        lines.append("Latest reported observation: unavailable (invalid numeric value); using prior valid observation.")
    for key, value in entry["values"].items():
        if key in ("value_pct", "spread_bps", "inverted"):
            continue
        unit = "percentage points" if key.endswith("_pp") else "basis points" if key.endswith("_bps") else "%"
        lines.append(f"{key} ({entry['references'].get(key)}): {value:+.2f} {unit}")
    for key, error in entry["errors"].items():
        lines.append(f"{key}: unavailable ({error})")
    lines.append("Most recent observations:")
    lines.extend(f"{d}: {entry['points'][d]:.2f}" for d in sorted(entry["points"])[-5:])
    return "\n".join(lines)
