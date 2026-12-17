"""Macroeconomic analysis, one model invocation per report."""
from langchain_core.messages import HumanMessage, SystemMessage

from finbotagents.analyst_metrics import measured_analyst, timed_call
from finbotagents.agents.analyst_support.collection import (
    format_evidence,
)
from finbotagents.agents.analyst_support.macro.evidence import macro_news_only
from finbotagents.agents.analyst_support.macro.findings import (
    build_macro_findings,
    calculate_macro,
    collect_macro_evidence,
    render_macro,
)
from finbotagents.agents.context import get_instrument_context_from_state, get_language_instruction
from finbotagents.agents.structured import NO_EXTERNAL_TOOLS


def create_macro_analyst(llm):
    """Collect macro evidence and generate a report with exactly one model invocation."""
    @measured_analyst
    def macro_node(state):
        trade_date = state["trade_date"]
        horizon = state.get("analysis_horizon", "medium_3m")
        collected = timed_call("collection_seconds", collect_macro_evidence, state, [horizon], include_news=True)
        calculated = calculate_macro(collected, trade_date, horizon)
        findings = build_macro_findings(state, calculated)
        evidence = "\n\n".join([
            *[format_evidence(f"FRED {indicator}", render_macro(item))
              for indicator, item in calculated.items()],
            format_evidence("Global macro news", macro_news_only(collected["news"])),
        ])
        result = timed_call("llm_seconds", llm.invoke, [
            SystemMessage(content=(
                "You are the Macro Analyst. Produce a compact indicator table, a brief explanation "
                "of conflicting signals and at most three evidence-supported transmission channels "
                "for the instrument and analysis horizon. Use supplied calculations: monthly/yearly "
                "percent changes for inflation, basis-point changes for rates and the yield curve, "
                "and percentage-point changes for unemployment; omit relative rate percentages. "
                "State observation dates and units. FRED's supplied Vintage field identifies the "
                "realtime snapshot used; distinguish it from observation and individual release dates. "
                "Do not claim publication dates were checked or extend this guarantee to news. "
                "Missing calendar reference values mean the comparison is unavailable. "
                "Include only relevant macro headlines, briefly labeling unverified claims. "
                "Do not list unsupported channels or repeat company news; use one short coverage note. "
                "Do not infer causality, forecast prices, assign ratings or recommend trades. "
                + NO_EXTERNAL_TOOLS + get_language_instruction(preserve_decision_labels=False)
            )),
            HumanMessage(content=(f"Analysis date: {trade_date}\n"
                f"Analysis horizon: {state.get('analysis_horizon', 'unspecified')}\n"
                f"{get_instrument_context_from_state(state)}\n\n{evidence}")),
        ])
        return {"messages": [result], "macro_report": result.text, "macro_key_findings": findings}
    return macro_node
