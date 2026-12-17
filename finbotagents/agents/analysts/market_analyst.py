"""Collect market evidence and produce the report and key findings."""

from langchain_core.messages import HumanMessage, SystemMessage

from finbotagents.analyst_metrics import measured_analyst, timed_call
from finbotagents.agents.analyst_support.market.evidence import collect_market_evidence
from finbotagents.agents.analyst_support.market.findings import market_findings_from_evidence
from finbotagents.agents.context import get_instrument_context_from_state, get_language_instruction
from finbotagents.dataflows.config import get_config
from finbotagents.horizons import HORIZON_CONFIG, horizon_context, parse_analysis_horizon
from finbotagents.technical_analysis.reporting import (
    indicator_context,
    price_context,
    render_market_report,
    render_zones,
    unavailable_report,
)


def create_market_analyst(llm):
    @measured_analyst
    def market_analyst_node(state):
        date = state["trade_date"]
        horizon = parse_analysis_horizon(state.get("analysis_horizon"))
        profile = HORIZON_CONFIG[horizon]
        history_rows = profile["history_rows"]
        language = get_config().get("output_language", "English")

        market_evidence = timed_call("collection_seconds", collect_market_evidence, state)
        findings = market_findings_from_evidence(state, market_evidence)
        if market_evidence.reason:
            report = unavailable_report(
                market_evidence.reason, language, market_evidence.candle, market_evidence.latest_price,
            )
            return {"messages": [], "market_report": report, "market_key_findings": findings}

        market_data = market_evidence.data
        candle = market_evidence.candle
        latest_price = market_evidence.latest_price
        completed = market_evidence.completed
        selected_groups = market_evidence.groups
        calculated = market_evidence.calculated
        zones = market_evidence.zones
        context = f"{get_instrument_context_from_state(state)}\n{horizon_context(horizon)}"
        indicator_lines = indicator_context(completed, selected_groups, calculated)
        notes = []
        if len(completed) < history_rows:
            notes.append(f"Only {len(completed)} of {history_rows} requested daily bars are confirmed complete.")
        evidence = "\n".join([
            f"Calculations used {len(completed)} completed daily bars. "
            "The following price table and the indicator series are recent excerpts.",
            "Completed daily OHLCV only:", price_context(completed, 20),
            *indicator_lines, *(["SciPy price zones:", render_zones(zones)] if zones else []), *notes,
        ])
        indicator_headings = ", ".join(f"### {name}" for name in selected_groups) or "none"
        result = timed_call("llm_seconds", llm.invoke, [
            SystemMessage(content=(
                "You are the Market Analyst. Write a concise technical report in Markdown. "
                "Use these sections in order: Price and Volume, Selected Indicators, "
                "Technical Outlook. Translate the section titles into the report language. "
                "Start Price and Volume directly with the observed price and volume changes. "
                "Use dates to identify the price or volume observations you discuss. "
                "Omit any introductory recap of the ticker, analysis date, horizon or candle metadata. "
                "The candle status and timestamp appear in a separate block. Use only completed daily bars. "
                "Under Selected Indicators, use one level-three heading per selected group "
                f"in this exact order: {indicator_headings}. Keep the group codes unchanged. "
                "For each group, give its latest values and significance or explicitly mark unavailable evidence. "
                "Interpret supplied ATR %, Price-to-MA % and MA Slope % alongside their raw indicators. "
                "Explain where the supplied indicators agree or conflict, citing the provided numerical comparisons. "
                "When supplied, interpret support and resistance as price zones. "
                "The dedicated zone section lists exact ranges, formation dates and total contacts. "
                "Discuss only the broader implication of the zones in the prose. Avoid repeating those records "
                "or presenting zones as price targets. "
                "State data limitations and avoid inventing contacts. "
                "Use completed daily prices and available indicators to assess observed moves. "
                "Keep Technical Outlook to the observed technical picture without scenario sections. "
                "Keep the report descriptive. Omit ratings, transaction proposals, buy/sell instructions, "
                "price targets and odds. "
                "Use only the supplied dated data for numerical claims and do not infer "
                "crossovers or historical price behavior without supporting rows. "
                "Round displayed prices, indicators and percentages to two decimal places; "
                "keep dates, period lengths, counts and volume integers unchanged. "
                "Do not include a summary table or repeat the indicator list in the outlook. "
                "Frame the outlook for the selected analysis horizon. "
                + get_language_instruction(preserve_decision_labels=False)
            )),
            HumanMessage(content=f"Analysis date: {date}\n{context}\n{evidence}"),
        ])
        report = render_market_report(
            result.text, candle, completed, latest_price, zones, language=language,
        )
        if market_data and market_data.source == "tiingo":
            note = ("Fiyat serisi Tiingo'nun bölünme ve temettüye göre düzeltilmiş verisidir; "
                    "Yahoo ile düzeltme yöntemi eşdeğerliği doğrulanmamıştır."
                    if language.strip().casefold() in {"tr", "turkish", "türkçe"}
                    else "Prices use Tiingo split- and dividend-adjusted data; equivalence with Yahoo's adjustments has not been verified.")
            report += f"\n\n{note}"
        output = {
            "messages": [result],
            "market_report": report,
            "market_key_findings": findings,
        }
        if market_data:
            output["market_data_vendor"] = market_data.source
            output["market_data_adjustment"] = market_data.adjustment
            output["market_data_provenance"] = {
                "source": market_data.source, "symbol": market_data.source_symbol,
                "currency": market_data.currency, "timezone": market_data.timezone,
                "observed_at": market_data.observed_at, "adjustment": market_data.adjustment,
                "latest_candle_date": candle.date, "latest_candle_closed": candle.closed,
            }
        return output

    return market_analyst_node
