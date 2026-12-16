"""Prepare period-limited financial statement evidence."""
import logging
import re
from calendar import monthrange
from datetime import date

from finbotagents.agents import tools
from finbotagents.dataflows.vendors.sec_edgar import statement_capture
from finbotagents.dataflows.vendors.yahoo.fundamentals import profile_capture
from finbotagents.dataflows.vendors.yahoo.valuation import compare_pe_benchmarks

logger = logging.getLogger(__name__)

_SEC_PERIOD_ROW = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: \(\d+ months\))?,")


def _months_before(day, months):
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def limit_statement_history(data, months):
    """Keep recent SEC period rows and their original headers and units."""
    if not isinstance(data, str) or "\n# SEC EDGAR facts filed on or before " not in data:
        return data
    lines = data.splitlines(keepends=True)
    periods = {
        index: date.fromisoformat(match[1])
        for index, line in enumerate(lines)
        if (match := _SEC_PERIOD_ROW.match(line))
    }
    if not periods:
        return data
    latest = max(periods.values())
    cutoff = _months_before(latest, months)
    return "".join(
        line for index, line in enumerate(lines)
        if index not in periods or periods[index] >= cutoff
    )


def collect_fundamentals_evidence(state):
    """Collect report inputs and original SEC facts in one provider pass."""
    args = {"ticker": state["company_of_interest"], "curr_date": state["trade_date"],
            "trade_date": state["trade_date"]}
    sources = (tools.get_fundamentals, tools.get_income_statement, tools.get_balance_sheet,
               tools.get_cashflow, tools.get_company_guidance, tools.get_analyst_price_targets,
               tools.get_valuation_benchmarks)
    data, facts, errors, profile = {}, {}, {}, {}
    token = statement_capture.set(facts)
    profile_token = profile_capture.set(profile)
    try:
        for tool in sources:
            try:
                result = tool.func(**args)
            except Exception as exc:
                logger.warning("Fundamentals source %s failed (%s)", tool.name, type(exc).__name__)
                errors[tool.name] = "provider_error"
                result = "Data could not be retrieved."
            data[tool.name] = result or "No data returned."
    finally:
        statement_capture.reset(token)
        profile_capture.reset(profile_token)
    benchmarks = data[tools.get_valuation_benchmarks.name]
    if isinstance(benchmarks, dict):
        data[tools.get_valuation_benchmarks.name] = compare_pe_benchmarks(
            data[tools.get_fundamentals.name], benchmarks)
    return {"sources": data, "facts": facts, "errors": errors, "profile": profile}


def run_fundamentals_findings(state):
    from finbotagents.agents.analyst_support.fundamentals.findings import (
        build_fundamentals_findings,
    )
    return build_fundamentals_findings(state, collect_fundamentals_evidence(state))
