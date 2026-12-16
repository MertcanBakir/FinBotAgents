"""Deterministic valuation calculations for fundamentals findings."""

from finbotagents.agents.analyst_support.fundamentals.data import _days, _number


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
