"""Deterministic, point-in-time fundamentals findings from collected evidence."""

import math
import re
from datetime import date

from finbotagents.dataflows.vendors.sec_edgar import _STATEMENTS
from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon


def _number(value):
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        else None
    )


def _days(start, end):
    try:
        return (date.fromisoformat(end) - date.fromisoformat(start)).days
    except (TypeError, ValueError):
        return None


def _facts(evidence, kind, period_type, day):
    """Select latest filed facts per metric, period and unit; never mix units."""
    selected = {}
    tags = dict(_STATEMENTS[kind])
    for row in evidence.get("facts", {}).get(kind, []):
        observation = row.get("filed_on") or row.get("observed_on") or "9999"
        if observation > day or row.get("end", "9999") > day:
            continue
        duration = _days(row.get("start"), row.get("end"))
        if kind != "balance_sheet":
            if duration is None or not (
                60 <= duration <= 115 if period_type == "quarter" else 300 <= duration <= 400
            ):
                continue
            if period_type == "annual" and not str(row.get("form") or "").startswith(
                ("10-K", "20-F", "40-F")
            ):
                continue
        if _number(row.get("value")) is None:
            continue
        key = (row["metric"], row["end"], row["unit"])
        old = selected.get(key)
        if row.get("source") != "SEC EDGAR":
            if kind != "balance_sheet":
                continue
            if old is None or observation > (old.get("filed_on") or old.get("observed_on") or ""):
                selected[key] = row
            continue
        rank = tags[row["metric"]].index(row["tag"])
        if (
            old is None
            or rank < tags[old["metric"]].index(old["tag"])
            or (row["tag"] == old["tag"] and row["filed_on"] > old["filed_on"])
        ):
            selected[key] = row
    return selected


def _get(facts, metric, end, unit):
    return facts.get((metric, end, unit))


def _datum(row):
    return {
        k: row[k]
        for k in (
            "value",
            "unit",
            "start",
            "end",
            "filed_on",
            "observed_on",
            "tag",
            "source",
            "source_url",
            "basis",
            "precision",
        )
        if row.get(k) is not None
    }


def _pct(current, previous):
    if previous <= 0:
        return None
    return (current - previous) / previous * 100


def _safe(value):
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def resolve_latest_standalone_quarter(evidence, day, current_end=""):
    """Select a newer, dated and comparable directly reported standalone quarter."""
    row = evidence.get("facts", {}).get("release_quarter")
    if not isinstance(row, dict):
        return None
    published, end = row.get("filed_on"), row.get("period_end")
    revenue = row.get("revenue")
    if (
        not published
        or not end
        or _days(published, day) is None
        or _days(end, day) is None
        or published > day
        or end > day
        or _days(end, published) is None
        or published < end
        or end <= current_end
        or row.get("period_type") != "standalone_quarter"
        or row.get("basis") != "gaap"
        or not row.get("source")
        or not row.get("currency")
        or not isinstance(revenue, dict)
        or _number(revenue.get("value")) is None
        or revenue.get("unit") != row.get("currency")
        or revenue.get("end") != end
        or (revenue.get("filed_on") is not None and revenue.get("filed_on") != published)
        or (revenue.get("source") is not None and revenue.get("source") != row.get("source"))
    ):
        return None
    return row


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


def _reason(value):
    msg = str(value.get("unavailable", "")) if isinstance(value, dict) else str(value or "")
    if isinstance(value, dict) and value.get("guidance_unavailable"):
        return value.get("guidance_reason", "no_data_or_reason_unknown")
    if "Historical observations are not available" in msg:
        return "historical_data_unavailable"
    if "DATA_UNAVAILABLE" in msg or "retrieved" in msg:
        return "provider_error"
    if "NO_DATA_AVAILABLE" in msg or "No usable data returned" in msg or msg == "No data returned.":
        return "no_data_returned"
    return "no_data_or_reason_unknown"


def _statement_reason(name, evidence, sources):
    method = {
        "income_statement": "get_income_statement",
        "balance_sheet": "get_balance_sheet",
        "cashflow": "get_cashflow",
    }[name]
    if method in evidence.get("errors", {}):
        return "provider_error"
    result = _reason(sources.get(method))
    return result if result != "no_data_or_reason_unknown" else "structured_statement_unavailable"


def _build_guidance(groups, sources, day, findings, missing):
    if "guidance" in groups:
        company = sources.get("get_company_guidance")
        rows = company.get("guidance", []) if isinstance(company, dict) else []
        rows = [row for row in rows if row.get("filed_on") and row["filed_on"] <= day]
        withdrawal = company.get("withdrawal_filed_on") if isinstance(company, dict) else None
        if not withdrawal and isinstance(company, dict):
            match = re.fullmatch(
                r"Company withdrew guidance in its (\d{4}-\d{2}-\d{2}) release\.",
                str(company.get("guidance_unavailable", "")),
            )
            withdrawal = match.group(1) if match else None
        if (
            not rows
            and withdrawal
            and _days(withdrawal, day) is not None
            and withdrawal <= day
            and isinstance(company.get("withdrawal_source_url"), str)
            and company["withdrawal_source_url"]
        ):
            findings["guidance"] = {
                "status": "withdrawn",
                "source": company.get("source") or "SEC EDGAR",
                "filed_on": withdrawal,
                "source_url": company["withdrawal_source_url"],
            }
        elif rows:
            items = []
            for index, row in enumerate(rows):
                item = {key: value for key, value in row.items() if value is not None}
                if not row.get("currency"):
                    item["currency"] = None
                    missing[f"guidance.items[{index}].currency"] = "currency_could_not_be_verified"
                if "period_ends" in item:
                    item["period_end_candidates"] = item.pop("period_ends")
                items.append(item)
            findings["guidance"] = {"source": company.get("source"), "items": items}
        else:
            missing["guidance"] = _reason(company)


def _build_profitability(profile, period, end, unit, income, rev, old, findings, missing):
    profitability = {"period_type": period, "period_end": end, "currency": unit}
    provenance = {}
    for label, key in [
        ("Gross Profit", "gross_margin_pct"),
        ("Operating Income", "operating_margin_pct"),
        ("Net Income", "net_margin_pct"),
    ]:
        if key not in profile["fundamentals_margins"]:
            continue
        item = _get(income, label, end, unit)
        if item and item["start"] == rev["start"] and rev["value"] > 0:
            profitability[key] = item["value"] / rev["value"] * 100
            provenance[key] = {"numerator": _datum(item), "revenue": _datum(rev)}
            prev = _get(income, label, old["end"], unit) if old else None
            if prev and prev["start"] == old["start"] and old["value"] > 0:
                profitability[key.replace("_pct", "_yoy_change_pp")] = (
                    profitability[key] - prev["value"] / old["value"] * 100
                )
                provenance[key + "_yoy_change"] = {
                    "numerator": _datum(prev),
                    "revenue": _datum(old),
                }
            else:
                missing["profitability." + key.replace("_pct", "_yoy_change_pp")] = (
                    "comparable_prior_period_unavailable"
                )
        else:
            missing["profitability." + key] = "insufficient_comparable_data"
    if len(profitability) > 3:
        records = [row for inputs in provenance.values() for row in inputs.values()]
        keys = ("source", "filed_on", "observed_on")
        shared = {
            key: records[0].get(key)
            for key in keys
            if records[0].get(key) is not None
            and all(row.get(key) == records[0].get(key) for row in records)
        }
        profitability.update(shared)
        if not all(all(row.get(key) == records[0].get(key) for key in keys) for row in records):
            profitability["provenance"] = provenance
        findings["profitability"] = profitability


def _build_growth(profile, period, income, evidence, sources, findings, missing):
    # A single currency is required for each comparison; ambiguous units are withheld.
    revenue = [r for r in income.values() if r["metric"] == "Revenue" and len(r["unit"]) == 3]
    if revenue:
        end = max(r["end"] for r in revenue)
        candidates = [r for r in revenue if r["end"] == end]
        if len(candidates) == 1:
            rev = candidates[0]
            unit = rev["unit"]
            prior = [
                r
                for r in revenue
                if r["unit"] == unit
                and 330 <= (_days(r["end"], end) or 0) <= 400
                and abs(_days(r["start"], r["end"]) - _days(rev["start"], end)) <= 14
            ]
            old = max(prior, key=lambda r: r["end"]) if prior else None
            growth = {"period_type": period, "revenue": _datum(rev)}
            if period == "annual":
                duration = _days(rev["start"], rev["end"]) + 1
                if duration in (364, 371):
                    growth["fiscal_year_weeks"] = duration // 7
            if old:
                growth["prior_revenue"] = _datum(old)
                value = _pct(rev["value"], old["value"])
                if value is not None:
                    growth["revenue_growth_yoy_pct"] = value
                else:
                    missing["growth.revenue_growth_yoy_pct"] = "nonpositive_prior_value"
            else:
                missing["growth.revenue_growth_yoy_pct"] = "comparable_prior_period_unavailable"
            eps = _get(income, "Diluted EPS", end, unit + "/shares")
            old_eps = _get(income, "Diluted EPS", old["end"], unit + "/shares") if old else None
            if eps and eps["start"] != rev["start"]:
                eps = None
            if old_eps and old_eps["start"] != old["start"]:
                old_eps = None
            if eps:
                growth["eps"] = _datum(eps)
                if old_eps:
                    growth["prior_eps"] = _datum(old_eps)
                    growth["eps_change_absolute"] = eps["value"] - old_eps["value"]
                    if old_eps["value"] < 0 and eps["value"] < 0:
                        growth["eps_transition"] = (
                            "loss_narrowed"
                            if eps["value"] > old_eps["value"]
                            else "loss_widened"
                            if eps["value"] < old_eps["value"]
                            else "loss_unchanged"
                        )
                    value = _pct(eps["value"], old_eps["value"])
                    if value is not None:
                        growth["eps_growth_yoy_pct"] = value
                        if old_eps["value"] > 0 > eps["value"]:
                            growth["eps_transition"] = "profit_to_loss"
                    else:
                        missing["growth.eps_growth_yoy_pct"] = "nonpositive_prior_value"
                        if old_eps["value"] < 0 < eps["value"]:
                            growth["eps_transition"] = "loss_to_profit"
                else:
                    missing["growth.eps_growth_yoy_pct"] = "comparable_prior_period_unavailable"
            else:
                missing["growth.eps"] = "no_data_or_reason_unknown"
            findings["growth"] = growth
            _build_profitability(profile, period, end, unit, income, rev, old, findings, missing)
        else:
            missing["growth"] = missing["profitability"] = "ambiguous_currency"
    else:
        missing["growth"] = missing["profitability"] = _statement_reason(
            "income_statement", evidence, sources
        )


def _build_liquidity(source, evidence, sources, day, period, findings, missing):
    if not source:
        missing["liquidity"] = _statement_reason("balance_sheet", evidence, sources)
        return
    end = max(row["end"] for row in source.values())
    group = {"period_type": "instant", "period_end": end}
    wanted = ("Cash and Equivalents", "Current Assets", "Current Liabilities")
    for name in wanted:
        matches = [row for row in source.values() if row["end"] == end and row["metric"] == name]
        if len(matches) == 1:
            group[name] = _datum(matches[0])
        else:
            missing["liquidity." + name] = "insufficient_or_ambiguous_data"
    if all(name in group for name in wanted[1:]):
        assets, liabilities = (group[name] for name in wanted[1:])
        if assets["unit"] == liabilities["unit"] and liabilities["value"] > 0:
            group["current_ratio"] = assets["value"] / liabilities["value"]
        else:
            missing["liquidity.current_ratio"] = "incompatible_currency_or_nonpositive_denominator"
    if len(group) > 2:
        findings["liquidity"] = group
    else:
        missing["liquidity"] = "insufficient_or_ambiguous_data"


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


def _apply_medium_quarter(horizon, evidence, day, profile, findings, missing):
    if horizon == "medium_3m":
        current_end = findings.get("growth", {}).get("revenue", {}).get("end", "")
        release = resolve_latest_standalone_quarter(evidence, day, current_end)
        if release:
            for key in list(missing):
                if (
                    key == "growth"
                    or key.startswith("growth.")
                    or key == "profitability"
                    or key.startswith("profitability.")
                ):
                    del missing[key]
            growth = {
                "period_type": "quarter",
                "revenue": dict(release["revenue"]),
                "fiscal_period": release.get("fiscal_period"),
                "source_url": release.get("source_url"),
            }
            if _number(release.get("revenue_growth_yoy_pct")) is not None:
                growth["revenue_growth_yoy_pct"] = release["revenue_growth_yoy_pct"]
            else:
                missing["growth.revenue_growth_yoy_pct"] = "not_reported_for_selected_quarter"
            missing["growth.eps"] = "not_reported_for_selected_quarter"
            findings["growth"] = growth
            profitability = {
                "period_type": "quarter",
                "period_end": release["period_end"],
                "currency": release["currency"],
                "source": release["source"],
                "filed_on": release["filed_on"],
                "source_url": release.get("source_url"),
            }
            for metric in profile["fundamentals_margins"]:
                if _number(release.get(metric)) is not None:
                    profitability[metric] = release[metric]
                else:
                    missing["profitability." + metric] = "not_reported_for_selected_quarter"
                missing["profitability." + metric.replace("_pct", "_yoy_change_pp")] = (
                    "not_reported_for_selected_quarter"
                )
            findings["profitability"] = profitability
        elif current_end:
            annual = _facts(evidence, "income_statement", "annual", day)
            newer = [
                row["end"]
                for row in annual.values()
                if row["metric"] == "Revenue" and row["end"] > current_end
            ]
            if newer:
                findings["growth"]["period_status"] = "latest_available_standalone_quarter"
                findings.get("profitability", {})["period_status"] = (
                    "latest_available_standalone_quarter"
                )
                missing["growth.latest_quarter"] = "newer_annual_period_quarter_not_verified"


def _build_latest_quarter(profile, evidence, sources, day, findings, missing):
    if "latest_quarter" in profile["fundamentals_required_groups"]:
        quarterly = _facts(evidence, "income_statement", "quarter", day)
        revenue = [
            row
            for row in quarterly.values()
            if row["metric"] == "Revenue" and len(row["unit"]) == 3
        ]
        if revenue:
            end = max(row["end"] for row in revenue)
            current = [row for row in revenue if row["end"] == end]
            if len(current) == 1:
                rev = current[0]
                earlier = [
                    row
                    for row in revenue
                    if row["unit"] == rev["unit"]
                    and 330 <= (_days(row["end"], end) or 0) <= 400
                    and abs(_days(row["start"], row["end"]) - _days(rev["start"], end)) <= 14
                ]
                prior = max(earlier, key=lambda row: row["end"]) if earlier else None
                latest = {
                    "period_type": "standalone_quarter",
                    "period_end": end,
                    "revenue": _datum(rev),
                }
                if prior and _pct(rev["value"], prior["value"]) is not None:
                    latest["revenue_growth_yoy_pct"] = _pct(rev["value"], prior["value"])
                    latest["comparison_period_end"] = prior["end"]
                else:
                    missing["latest_quarter.revenue_growth_yoy_pct"] = (
                        "comparable_prior_period_unavailable"
                    )
                for label, key in (
                    ("Gross Profit", "gross_margin_pct"),
                    ("Operating Income", "operating_margin_pct"),
                ):
                    item = _get(quarterly, label, end, rev["unit"])
                    if item and item["start"] == rev["start"] and rev["value"] > 0:
                        latest[key] = item["value"] / rev["value"] * 100
                        latest[key + "_source"] = {
                            k: item[k] for k in ("source", "filed_on") if item.get(k)
                        }
                    else:
                        missing["latest_quarter." + key] = "insufficient_comparable_data"
                annual_end = findings.get("growth", {}).get("revenue", {}).get("end")
                if annual_end and annual_end > end:
                    findings["latest_available_standalone_quarter"] = latest
                    missing["latest_quarter"] = "newer_annual_period_quarter_not_verified"
                else:
                    findings["latest_quarter"] = latest
            else:
                missing["latest_quarter"] = "ambiguous_currency"
        else:
            missing["latest_quarter"] = _statement_reason("income_statement", evidence, sources)
    if "latest_quarter" in profile["fundamentals_required_groups"]:
        current = (
            findings.get("latest_quarter")
            or findings.get("latest_available_standalone_quarter")
            or {}
        )
        release_quarter = resolve_latest_standalone_quarter(
            evidence, day, current.get("period_end", "")
        )
        if release_quarter:
            findings.pop("latest_available_standalone_quarter", None)
            findings["latest_quarter"] = dict(release_quarter)
            for key in list(missing):
                if key == "latest_quarter" or key.startswith("latest_quarter."):
                    del missing[key]


def _build_valuation(groups, profile, evidence, day, findings, missing):
    if "valuation" in groups:
        valuation_profile = evidence.get("profile", {})
        fields = valuation_profile.get("fields", {})
        if valuation_profile.get("observed_on") and valuation_profile["observed_on"] <= day:
            selected = {
                key: fields.get(field) for key, field in profile["fundamentals_valuation_fields"]
            }
            for key in selected:
                if _number(selected[key]) is None:
                    missing[f"valuation.{key}"] = "no_data_returned"
            if _number(selected.get("roe_pct")) is not None:
                selected["roe_pct"] *= 100
            selected = {
                key: _number(value) for key, value in selected.items() if _number(value) is not None
            }
            if selected:
                findings["valuation"] = {
                    "source": valuation_profile["source"],
                    "observed_on": valuation_profile["observed_on"],
                    **selected,
                }
            else:
                missing["valuation"] = "no_data_returned"
        else:
            missing["valuation"] = "structured_point_in_time_valuation_unavailable"


def _build_price_targets(groups, sources, day, findings):
    if "valuation" in groups:
        targets = sources.get("get_analyst_price_targets")
        if (
            isinstance(targets, dict)
            and targets.get("observed_on")
            and targets["observed_on"] <= day
            and targets.get("target_currency")
            and any(
                _number(targets.get(key)) is not None for key in ("mean", "median", "low", "high")
            )
        ):
            findings["price_targets"] = {
                key: targets[key]
                for key in (
                    "source",
                    "observed_on",
                    "target_currency",
                    "current",
                    "low",
                    "high",
                    "mean",
                    "median",
                )
                if key in targets
            }
            findings["price_targets"]["reference_price_date"] = targets.get("reference_price_date")
            reference_date = targets.get("reference_price_date")
            if reference_date and reference_date <= day and _days(reference_date, day) is not None:
                if _number(targets.get("median_vs_reference_pct")) is not None:
                    findings["price_targets"]["median_vs_reference_pct"] = targets[
                        "median_vs_reference_pct"
                    ]
            else:
                findings["price_targets"]["reference_price_date_status"] = "unavailable"


def build_fundamentals_findings(state, evidence):
    """Build a horizon-specific result from shared, structured evidence."""
    horizon = parse_analysis_horizon(state.get("analysis_horizon", "medium_3m"))
    day = state["trade_date"]
    profile = HORIZON_CONFIG[horizon]
    groups = profile["fundamentals_groups"]
    sources = evidence["sources"]
    findings, missing = {}, {}
    _build_guidance(groups, sources, day, findings, missing)
    if any(group in groups for group in ("growth", "profitability", "cash_flow", "liquidity")):
        period = profile["fundamentals_period"]
        income = _facts(evidence, "income_statement", period, day)
        balances = _facts(evidence, "balance_sheet", period, day)
        cash = _facts(evidence, "cashflow", period, day)
        _build_growth(profile, period, income, evidence, sources, findings, missing)
        _build_liquidity(balances, evidence, sources, day, period, findings, missing)
        _build_cash_flow(cash, evidence, sources, day, period, findings, missing)
    _apply_medium_quarter(horizon, evidence, day, profile, findings, missing)
    _build_latest_quarter(profile, evidence, sources, day, findings, missing)
    _build_valuation(groups, profile, evidence, day, findings, missing)
    _build_price_targets(groups, sources, day, findings)
    required = profile["fundamentals_required_groups"]
    for group in required:
        if group not in findings and group not in missing:
            missing[group] = "no_usable_data"
    required_missing = any(key.split(".", 1)[0] in required for key in missing)
    status = "unavailable" if not findings else "partial" if required_missing else "available"
    return _safe(
        {
            "schema_version": 1,
            "analyst": "fundamentals",
            "symbol": state["company_of_interest"],
            "analysis_date": day,
            "horizon": horizon,
            "status": status,
            "findings": findings,
            "unavailable": missing,
        }
    )
