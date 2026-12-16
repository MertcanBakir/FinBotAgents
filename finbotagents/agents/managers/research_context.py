"""Coordinate validated analyst context for the Research Manager."""

from collections.abc import Mapping

from finbotagents.agents.analyst_support.fundamentals import presentation as fundamentals
from finbotagents.agents.analyst_support.macro import presentation as macro
from finbotagents.agents.analyst_support.market import presentation as market
from finbotagents.agents.analyst_support.news import presentation as news
from finbotagents.agents.analyst_support.research_formatting import render_findings
from finbotagents.agents.managers.research_debate_context import (
    render_debate_context as render_debate_context,
)

ANALYSTS = ("market", "fundamentals", "macro", "news")
_PRESENTATIONS = {"market": market, "fundamentals": fundamentals, "macro": macro, "news": news}


def _metadata_error(name: str, data: object, state: Mapping) -> str | None:
    if not isinstance(data, Mapping):
        return None
    from finbotagents.dataflows.symbols import normalize_symbol
    pairs = (("analyst", name), ("symbol", state.get("company_of_interest")),
             ("analysis_date", state.get("trade_date")), ("horizon", state.get("analysis_horizon")))
    labels = {"analyst": "analyst", "symbol": "symbol", "analysis_date": "analysis date", "horizon": "horizon"}
    for field, expected in pairs:
        actual = data.get(field)
        if actual is None or expected is None:
            continue
        if not isinstance(actual, str) or not isinstance(expected, str):
            return labels[field]
        left, right = actual.strip(), expected.strip()
        if field == "symbol":
            left, right = normalize_symbol(left), normalize_symbol(right)
        elif field == "analyst":
            left, right = left.casefold(), right.casefold()
        if left != right:
            return labels[field]
    return None


def render_market_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("market", data, selected, status=status)


def render_fundamentals_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("fundamentals", data, selected, status=status)


def render_macro_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("macro", data, selected, status=status)


def render_news_findings(data: object, selected=None, *, status=None) -> str:
    return render_analyst_findings("news", data, selected, status=status)


def resolve_analyst_status(name: str, data: object, selected=None, *, mismatch=None) -> str:
    """Resolve once so the prompt and report consume the same status."""
    if selected is not None and name not in selected:
        return "not selected"
    if mismatch:
        return "unavailable"
    if not isinstance(data, Mapping) or not data:
        return "unknown"
    status = data.get("status")
    return status if status in ("available", "partial", "unavailable", "not applicable", "unknown") else "unknown"


def render_analyst_findings(name: str, data: object, selected=None, *, status=None) -> str:
    if status is None:
        status = resolve_analyst_status(name, data, selected)
    return render_findings(name, data, status, _PRESENTATIONS[name])


def build_research_context_details(state: Mapping) -> tuple[str, dict[str, str], dict[str, str]]:
    selected = state.get("selected_analysts")
    if not isinstance(selected, (list, tuple, set)):
        selected = None
    sections = {}
    statuses = {}
    renderers = {"market": render_market_findings, "fundamentals": render_fundamentals_findings,
                 "macro": render_macro_findings, "news": render_news_findings}
    for name in ANALYSTS:
        data = state.get(name + "_key_findings")
        mismatch = _metadata_error(name, data, state) if selected is None or name in selected else None
        status = resolve_analyst_status(name, data, selected, mismatch=mismatch)
        statuses[name] = status
        if mismatch:
            reasons = {"analyst": "Findings belong to a different analyst.",
                       "analysis date": "Findings date does not match the requested analysis date.",
                       "symbol": "Findings symbol does not match the requested instrument.",
                       "horizon": "Findings horizon does not match the selected horizon."}
            sections[name] = f"### {name.title()}\nStatus: {status}\nReason: {reasons[mismatch]}"
        else:
            sections[name] = renderers[name](data, selected, status=status)
    news_data = state.get("news_key_findings")
    if isinstance(news_data, Mapping) and news_data and not _metadata_error("news", news_data, state) and (selected is None or "news" in selected):
        lines = news.context_coverage_lines(state, news_data)
        if lines:
            sections["news"] += "\n" + "\n".join(lines)
    return "\n\n".join(sections.values()), sections, statuses


def build_research_context(state: Mapping) -> tuple[str, dict[str, str]]:
    context, sections, _ = build_research_context_details(state)
    return context, sections
