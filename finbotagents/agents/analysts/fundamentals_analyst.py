import json
import logging
from time import monotonic

from langchain_core.messages import HumanMessage, SystemMessage

from finbotagents.agent_stats import record_fundamentals_performance
from finbotagents.agents.analyst_support.fundamentals.evidence import (
    collect_fundamentals_evidence,
    limit_statement_history,
)
from finbotagents.agents.analyst_support.fundamentals.findings import build_fundamentals_findings
from finbotagents.agents.context import get_instrument_context_from_state, get_language_instruction
from finbotagents.agents.structured import NO_EXTERNAL_TOOLS
from finbotagents.agents.tools import (
    get_balance_sheet,
    get_cashflow,
    get_income_statement,
)
from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon

logger = logging.getLogger(__name__)
def create_fundamentals_analyst(llm):
    def fundamentals_analyst_node(state):
        trade_date = state["trade_date"]
        horizon = parse_analysis_horizon(state.get("analysis_horizon", "medium_3m"))
        months = HORIZON_CONFIG[horizon]["fundamentals_lookback_months"]
        instrument_context = get_instrument_context_from_state(state)
        collected = collect_fundamentals_evidence(state)
        findings = build_fundamentals_findings(state, collected)
        data_by_source = dict(collected["sources"])
        for tool in (get_income_statement, get_balance_sheet, get_cashflow):
            data_by_source[tool.__name__] = limit_statement_history(data_by_source[tool.__name__], months)
        evidence = [
            f"### {name}\n{data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)}"
            for name, data in data_by_source.items()
        ]

        system_message = (
            "You are the Fundamentals Analyst. Write a concise Markdown report for the research team. "
            "Use exactly six level-three headings in this order: Company Overview and Valuation, "
            "Income Statement, Balance Sheet, Cash Flow, "
            "Company Guidance, and Analyst Price Targets. "
            "Translate the headings into the report language. Use the corresponding source block "
            "for each section. Give key figures with their periods and units once. Use compact bullets "
            "or a small table for comparisons. Add a sentence after them only if it contributes a new "
            "comparison or implication. State a data gap briefly when it prevents a requested finding. "
            "Include get_valuation_benchmarks under Company Overview and Valuation. Briefly give the company "
            "historical trailing P/E mean and median with the date range and observation count. Identify the "
            "industry and exchange or market. Label FMP's aggregate as published and use only supplied percentage "
            "comparisons. Label a Yahoo sample as selected peers and state its count, mean and median. "
            "When either industry benchmark is available, report the supplied benchmark without discussing the other provider. "
            "Use the company overview's trailing P/E as the single current trailing P/E for both benchmarks. "
            "In Income Statement, compare the latest standalone quarter with the same quarter last year "
            "when both are supplied. Otherwise use the most recent comparable standalone quarter if supplied. "
            "When both comparisons are possible, include the sequential comparison only if it adds a distinct finding. "
            "In Balance Sheet, use "
            "the current ratio to summarize liquidity when supported. In Cash Flow, compare like reported "
            "periods, label year-to-date figures, and give free cash flow when supported. Use reported periods "
            "for cash flow and omit standalone quarters derived by subtracting cumulative totals. "
            "For company guidance, cite its filing date and source link. "
            "Do not expose internal field names or present inferred fiscal period candidates as dates stated "
            "by the company. "
            "For Yahoo aggregate targets, give the median, mean, range and any supplied difference from the "
            "reference price in one line. Use the supplied currency and attribute the data to Yahoo. "
            "Omit the introduction, closing summary, summary table, and trade recommendations. "
            + NO_EXTERNAL_TOOLS
            + get_language_instruction(preserve_decision_labels=False)
        )
        source_data = "\n\n".join(evidence)
        llm_started = monotonic()
        try:
            result = llm.invoke([
                SystemMessage(content=system_message),
                HumanMessage(content=f"Analysis date: {trade_date}\n{instrument_context}\n\n{source_data}"),
            ])
        finally:
            if "performance" in collected:
                collected["performance"]["llm_seconds"] = monotonic() - llm_started
                record_fundamentals_performance(collected["performance"])

        return {
            "messages": [result],
            "fundamentals_report": result.text,
            "fundamentals_key_findings": findings,
        }

    return fundamentals_analyst_node
