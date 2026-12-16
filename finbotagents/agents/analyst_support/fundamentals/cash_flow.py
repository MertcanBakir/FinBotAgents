"""Deterministic cash flow calculations for fundamentals findings."""

from finbotagents.agents.analyst_support.fundamentals.data import _datum, _days, _get, _number, _pct
from finbotagents.agents.analyst_support.fundamentals.reasons import _statement_reason


def _add_reported_fcf_comparison(group, evidence, day, missing):
    current = group.get("reported_free_cash_flow")
    if not current:
        return
    missing.setdefault(
        "cash_flow.free_cash_flow_growth_yoy_pct", "comparable_prior_period_unavailable"
    )
    end, start = current.get("end"), current.get("start")
    span = _days(start, end)
    if span is None:
        return
    candidates = [
        r
        for r in evidence.get("facts", {}).get("reported_fcf", [])
        if r.get("unit") == current.get("unit")
        and r.get("tag") == current.get("tag")
        and r.get("source") == current.get("source")
        and r.get("basis") == current.get("basis")
        and r.get("verified_definition")
        and r.get("filed_on")
        and r["filed_on"] <= day
        and (gap := _days(r.get("end"), end)) is not None
        and 330 <= gap <= 400
        and (duration := _days(r.get("start"), r.get("end"))) is not None
        and abs(duration - span) <= 14
        and _number(r.get("value")) is not None
    ]
    # _datum deliberately omits the internal comparison identifier; recover it
    # only from a unique matching current source record.
    originals = [
        r
        for r in evidence.get("facts", {}).get("reported_fcf", [])
        if r.get("end") == end
        and r.get("start") == start
        and r.get("unit") == current.get("unit")
        and r.get("tag") == current.get("tag")
        and r.get("source") == current.get("source")
        and r.get("filed_on") == current.get("filed_on")
        and r.get("value") == current.get("value")
    ]
    if len(originals) != 1 or not originals[0].get("verified_definition"):
        return
    candidates = [
        r for r in candidates if r["verified_definition"] == originals[0]["verified_definition"]
    ]
    if not candidates:
        return
    latest_end = max(r["end"] for r in candidates)
    matches = [r for r in candidates if r["end"] == latest_end]
    prior = max(matches, key=lambda r: r["filed_on"])
    if len({(r["start"], r["value"]) for r in matches if r["filed_on"] == prior["filed_on"]}) != 1:
        return
    group["prior_reported_free_cash_flow"] = _datum(prior)
    group["reported_free_cash_flow_change"] = current["value"] - prior["value"]
    if prior["value"] < 0 < current["value"]:
        group["free_cash_flow_transition"] = "negative_to_positive"
    elif prior["value"] > 0 > current["value"]:
        group["free_cash_flow_transition"] = "positive_to_negative"
    growth = _pct(current["value"], prior["value"])
    if growth is None:
        missing["cash_flow.free_cash_flow_growth_yoy_pct"] = "nonpositive_prior_value"
    else:
        group["reported_free_cash_flow_growth_yoy_pct"] = growth
        group["free_cash_flow_growth_method"] = "issuer_reported"
        missing.pop("cash_flow.free_cash_flow_growth_yoy_pct", None)

def _latest_reported_fcf(evidence, day, period):
    """Select the latest unambiguous reported fact independently of statements."""
    rows = []
    for row in evidence.get("facts", {}).get("reported_fcf", []):
        duration = _days(row.get("start"), row.get("end"))
        if (duration is None or not (60 <= duration <= 115 if period == "quarter" else 300 <= duration <= 400)
                or not row.get("end") or not row.get("filed_on") or row["end"] > day or row["filed_on"] > day
                or _days(row["end"], row["filed_on"]) is None or row["filed_on"] < row["end"]
                or _number(row.get("value")) is None):
            continue
        rows.append(row)
    if not rows:
        return None, None
    latest = max(row["end"] for row in rows)
    candidates = [row for row in rows if row["end"] == latest]
    identities = {(row.get("unit"), row.get("tag"), row.get("start"), row.get("source"), row.get("basis"))
                  for row in candidates}
    if len(identities) != 1 or any(not part for part in next(iter(identities))[:4]):
        return None, "ambiguous_reported_free_cash_flow"
    filed = max(row["filed_on"] for row in candidates)
    matches = [row for row in candidates if row["filed_on"] == filed]
    if len({row["value"] for row in matches}) != 1:
        return None, "ambiguous_reported_free_cash_flow"
    return matches[0], None

def _build_fcf(group, source, day, period, end, missing):
    """Derive FCF only from matching reported cash-flow line items."""
    wanted = ("Operating Cash Flow", "Capital Expenditure")
    if not all(name in group for name in wanted):
        return
    a, b = (group[name] for name in wanted)
    if not (a["unit"] == b["unit"] and a["source"] == b["source"]
            and a["start"] == b["start"] and b["value"] >= 0):
        if "reported_free_cash_flow" not in group:
            missing["cash_flow.derived_free_cash_flow"] = "incompatible_inputs"
        return
    reported = group.get("reported_free_cash_flow")
    if reported and reported.get("end") == end and reported.get("start") == a["start"] and reported.get("unit") == a["unit"]:
        return
    derived = a["value"] - b["value"]
    group["derived_free_cash_flow"] = {"value": derived, "unit": a["unit"],
        "method": "operating_cash_flow_minus_reported_capex"}
    if reported and (reported.get("end") != end or reported.get("start") != a["start"]):
        group["derived_free_cash_flow"]["period_start"] = a["start"]
        group["derived_free_cash_flow"]["period_end"] = end
    if period != "annual":
        return
    prior = [r for r in source.values() if r["metric"] == "Operating Cash Flow"
             and r["unit"] == a["unit"] and 330 <= (_days(r["end"], end) or 0) <= 400
             and abs(_days(r["start"], r["end"]) - _days(a["start"], end)) <= 14]
    previous = max(prior, key=lambda r: r["end"]) if prior else None
    capex = _get(source, "Capital Expenditure", previous["end"], a["unit"]) if previous else None
    missing_key = ("cash_flow.derived_free_cash_flow_growth_yoy_pct" if reported
                   else "cash_flow.free_cash_flow_growth_yoy_pct")
    if not (previous and capex and capex["start"] == previous["start"] and capex["value"] >= 0
            and a["source"] == b["source"] == previous["source"] == capex["source"]
            and a["tag"] == previous["tag"] and b["tag"] == capex["tag"]):
        missing[missing_key] = "comparable_prior_period_unavailable"
        return
    old = previous["value"] - capex["value"]
    group["derived_free_cash_flow_change"] = derived - old
    group["prior_derived_free_cash_flow"] = {"value": old, "unit": a["unit"], "period_end": previous["end"]}
    transition_key = "derived_free_cash_flow_transition" if reported else "free_cash_flow_transition"
    if old < 0 < derived:
        group[transition_key] = "negative_to_positive"
    elif old > 0 > derived:
        group[transition_key] = "positive_to_negative"
    growth = _pct(derived, old)
    if growth is None:
        missing[missing_key] = "nonpositive_prior_value"
    else:
        group["derived_free_cash_flow_growth_yoy_pct"] = growth
        method_key = "derived_free_cash_flow_growth_method" if reported else "free_cash_flow_growth_method"
        group[method_key] = "operating_cash_flow_minus_reported_capex"

def _build_cash_flow(source, evidence, sources, day, period, findings, missing):
    reported, reported_error = _latest_reported_fcf(evidence, day, period)
    if not source and not reported:
        missing["cash_flow"] = reported_error or _statement_reason("cashflow", evidence, sources)
        return
    end = max((row["end"] for row in source.values()), default=None)
    group = {"period_type": period}
    if end:
        group["period_end"] = end
        for name in ("Operating Cash Flow", "Capital Expenditure"):
            matches = [row for row in source.values() if row["end"] == end and row["metric"] == name]
            if len(matches) == 1:
                group[name] = _datum(matches[0])
            else:
                missing["cash_flow." + name] = "insufficient_or_ambiguous_data"
    else:
        group["period_end"] = reported["end"]
        missing["cash_flow.operating_cash_flow"] = _statement_reason("cashflow", evidence, sources)
    if reported:
        group["reported_free_cash_flow"] = _datum(reported)
        starts = {group[name].get("start") for name in ("Operating Cash Flow", "Capital Expenditure") if name in group}
        if end and (reported["end"] != end or (starts and reported["start"] not in starts)):
            group["statement_period_end"] = group.pop("period_end")
            group["reported_fcf_period_end"] = reported["end"]
    elif reported_error:
        missing["cash_flow.reported_free_cash_flow"] = reported_error
    _build_fcf(group, source, day, period, end, missing)
    if reported and period == "annual":
        _add_reported_fcf_comparison(group, evidence, day, missing)
    if len(group) > 2:
        findings["cash_flow"] = group
    else:
        missing["cash_flow"] = "insufficient_or_ambiguous_data"
