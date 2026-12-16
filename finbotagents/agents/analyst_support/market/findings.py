"""Assemble deterministic findings from market evidence."""

from finbotagents.agents.analyst_support.market.evidence import collect_market_evidence


def market_findings_from_evidence(state, evidence):
    from finbotagents.horizons import parse_analysis_horizon
    from finbotagents.technical_analysis.key_findings import (
        build_market_findings,
        unavailable_market_findings,
    )

    horizon = parse_analysis_horizon(state.get("analysis_horizon"))
    if evidence.reason:
        return unavailable_market_findings(state, horizon, evidence.reason)
    return build_market_findings(state, horizon, evidence.completed, evidence.groups,
                                 evidence.calculated, evidence.zones, evidence.data)

def run_market_findings(state):
    """Collect market evidence without creating a graph or calling an LLM."""
    return market_findings_from_evidence(state, collect_market_evidence(state))
