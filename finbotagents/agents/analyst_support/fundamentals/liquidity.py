"""Deterministic liquidity calculations for fundamentals findings."""

from finbotagents.agents.analyst_support.fundamentals.data import _datum
from finbotagents.agents.analyst_support.fundamentals.reasons import _statement_reason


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
