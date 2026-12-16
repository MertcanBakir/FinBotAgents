"""Deterministic growth calculations for fundamentals findings."""

from finbotagents.agents.analyst_support.fundamentals.data import _datum, _days, _get, _pct
from finbotagents.agents.analyst_support.fundamentals.reasons import _statement_reason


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
