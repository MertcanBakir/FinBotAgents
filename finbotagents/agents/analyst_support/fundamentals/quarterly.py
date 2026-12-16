"""Deterministic quarterly calculations for fundamentals findings."""

from finbotagents.agents.analyst_support.fundamentals.data import (
    _datum,
    _days,
    _facts,
    _get,
    _number,
    _pct,
    resolve_latest_standalone_quarter,
)
from finbotagents.agents.analyst_support.fundamentals.reasons import _statement_reason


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
