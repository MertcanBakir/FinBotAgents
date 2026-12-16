"""Deterministic, point-in-time fundamentals findings from collected evidence."""

from finbotagents.agents.analyst_support.fundamentals.cash_flow import (
    _build_cash_flow,
    _build_fcf as _build_fcf,
    _latest_reported_fcf as _latest_reported_fcf,
)
from finbotagents.agents.analyst_support.fundamentals.data import (
    _facts,
    _safe,
    resolve_latest_standalone_quarter as resolve_latest_standalone_quarter,
)
from finbotagents.agents.analyst_support.fundamentals.growth import _build_growth
from finbotagents.agents.analyst_support.fundamentals.guidance import _build_guidance
from finbotagents.agents.analyst_support.fundamentals.liquidity import _build_liquidity
from finbotagents.agents.analyst_support.fundamentals.quarterly import (
    _apply_medium_quarter,
    _build_latest_quarter,
)
from finbotagents.agents.analyst_support.fundamentals.valuation import (
    _build_price_targets,
    _build_valuation,
)
from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon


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
