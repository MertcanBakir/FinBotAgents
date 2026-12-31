"""Assess the same graph outputs for CLI memory and API reports."""

import re
from typing import NamedTuple

from finbotagents.agents.rating import resolve_decision
from finbotagents.agents.schemas import TradePlan

_ANALYST_SECTIONS = {
    "market": "technical",
    "fundamentals": "fundamentals",
    "news": "news",
    "macro": "macro",
}


class ReportAssessment(NamedTuple):
    quality: str
    rating: str
    action: str | None
    plan: TradePlan | None
    summary: str | None
    warnings: tuple[str, ...]


def evidence_statuses(state, selected):
    return {
        name: (state.get(name + "_key_findings") or {}).get("status", "unavailable")
        for name in selected
    }


def _legacy_summary(decision):
    match = re.search(
        r"(?ims)^\s*\*\*(?:Decisive Evidence|Executive Summary)\*\*\s*:[ \t]*(.*?)"
        r"(?=^\s*\*\*[^\n]+\*\*\s*:|\Z)",
        decision,
    )
    return match.group(1).strip() if match else None


def assess_report(state, selected):
    research = resolve_decision(state)
    warnings = list(research.warnings)
    trade = state.get("trader_investment_plan")
    plan = None
    if raw_plan := state.get("trader_proposal"):
        plan = TradePlan.model_validate(raw_plan)
        action = plan.action.value
    else:
        match = re.search(
            r"(?im)^\s*(?:[-*]\s+)?Action\s*:\s*(Buy|Hold|Sell)\b",
            trade.replace("**", "") if isinstance(trade, str) else "",
        )
        action = match.group(1).title() if match else None
    if action is None:
        warnings.append("TRADE_ACTION_UNPARSEABLE")

    research_plan = state.get("research_plan")
    if research_plan is None:
        summary = _legacy_summary(state.get("final_trade_decision") or "")
    else:
        evidence = (
            research_plan.get("decisive_evidence")
            if isinstance(research_plan, dict)
            else getattr(research_plan, "decisive_evidence", None)
        )
        summary = evidence.strip() if isinstance(evidence, str) else None
    debate = state.get("investment_debate_state") or {}
    required = {
        "executive_summary": summary,
        **{
            code: state.get(name + "_report")
            for name, code in _ANALYST_SECTIONS.items()
            if name in selected
        },
        "bull": debate.get("bull_history"),
        "bear": debate.get("bear_history"),
        "trade_plan": trade,
    }
    for code, text in required.items():
        if not isinstance(text, str) or not text.strip():
            warnings.append(f"MISSING_SECTION_{code.upper()}")
    investment = state.get("investment_plan")
    if not isinstance(investment, str) or not investment.strip():
        warnings.append("MISSING_RESEARCH_PLAN")
    for name, status in evidence_statuses(state, selected).items():
        if status not in {"available", "partial"}:
            warnings.append(f"UNAVAILABLE_EVIDENCE_{name.upper()}")

    if research.rating == "REVIEW" or action is None:
        quality = "needs_review"
    else:
        quality = "partial" if warnings else "complete"
    return ReportAssessment(quality, research.rating, action, plan, summary, tuple(warnings))
