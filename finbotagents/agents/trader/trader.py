"""Assess trade timing against the research thesis and available market data."""

import json

from langchain_core.messages import AIMessage

from finbotagents.agents.context import get_instrument_context_from_state, get_language_instruction
from finbotagents.agents.schemas import (
    ResearchPlan,
    TraderProposal,
    render_final_decision,
    render_trader_proposal,
)
from finbotagents.agents.structured import (
    NO_EXTERNAL_TOOLS,
    bind_structured,
    invoke_required_structured,
)
from finbotagents.agents.trader.pricing import price_snapshot, resolve_plan
from finbotagents.dataflows.config import get_config
from finbotagents.horizons import horizon_context, parse_analysis_horizon


def create_trader(llm):
    structured_llm = bind_structured(llm, TraderProposal, "Trader")

    def trader_node(state):
        horizon = parse_analysis_horizon(state.get("analysis_horizon"))
        snapshot = price_snapshot(state)
        prompt = f"""Evaluate whether to act now, wait, or act conditionally on a specific trigger. Action is Buy, Hold or Sell; conditional action describes the action only if the trigger occurs. Wait means Hold. A research Buy or Sell does not automatically imply action now. Explain timing using current price and volatility if available. Use JSON numbers for absolute prices. For immediate action use the completed close as planned entry unless another level is supported. For conditional action supply trigger_price for a price threshold and entry_price for the planned entry level, trigger_rule (close_above, close_below or other), and describe all conditions. Never assume a fill. For Sell identify sell_intent as exit (closing a long) or short. Provide a supported stop_loss below a Buy or above a short entry. Leave unsupported levels null. Hold requires wait and no levels. Do not repeat the horizon or reference date in the explanation.
Verified levels: {json.dumps(snapshot, allow_nan=False)}
Never propose portfolio sizing. Do not invent market data.
{get_instrument_context_from_state(state)}
{horizon_context(horizon)}
Research plan: {state["investment_plan"]}
Market report: {state.get("market_report") or "unavailable"}
{NO_EXTERNAL_TOOLS}{get_language_instruction()}"""
        proposal = invoke_required_structured(structured_llm, prompt, TraderProposal, "Trader")
        proposal = resolve_plan(proposal, snapshot)
        language = get_config().get("output_language", "English")
        rendered = render_trader_proposal(proposal, language)
        research = ResearchPlan.model_validate(state["research_plan"])
        decision = render_final_decision(research, proposal, horizon, language)
        return {
            "messages": [AIMessage(content=rendered)],
            "trader_proposal": proposal.model_dump(mode="json"),
            "trader_investment_plan": rendered,
            "final_trade_decision": decision,
        }

    return trader_node
