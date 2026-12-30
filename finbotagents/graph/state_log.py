"""Serialize the report fields explicitly, excluding private graph messages."""

import json
from pathlib import Path

from finbotagents.agents.rating import run_rating
from finbotagents.horizons import parse_analysis_horizon


def write_state_log(directory: Path, trade_date, final_state, settings):
    """Write a run's final state to JSON under the run's own ticker."""
    entry = {
        "company_of_interest": final_state["company_of_interest"],
        "trade_date": final_state["trade_date"],
        "analysis_horizon": final_state["analysis_horizon"],
        "market_report": final_state["market_report"],
        "market_data_vendor": final_state.get("market_data_vendor"),
        "market_data_adjustment": final_state.get("market_data_adjustment"),
        "market_data_provenance": final_state.get("market_data_provenance"),
        "macro_report": final_state["macro_report"],
        "news_report": final_state["news_report"],
        "fundamentals_report": final_state["fundamentals_report"],
        "investment_debate_state": {
            "rounds": final_state["investment_debate_state"].get("rounds", []),
            "bull_update": final_state["investment_debate_state"].get("bull_update", ""),
            "bear_update": final_state["investment_debate_state"].get("bear_update", ""),
            "bull_initial": final_state["investment_debate_state"].get("bull_initial", ""),
            "bear_initial": final_state["investment_debate_state"].get("bear_initial", ""),
            "bull_response": final_state["investment_debate_state"].get("bull_response", ""),
            "bear_response": final_state["investment_debate_state"].get("bear_response", ""),
            "bull_history": final_state["investment_debate_state"]["bull_history"],
            "bear_history": final_state["investment_debate_state"]["bear_history"],
            "history": final_state["investment_debate_state"]["history"],
            "current_response": final_state["investment_debate_state"]["current_response"],
        },
        "trader_proposal": final_state.get("trader_proposal"),
        "trader_investment_plan": final_state["trader_investment_plan"],
        "investment_plan": final_state["investment_plan"],
        "final_trade_decision": final_state["final_trade_decision"],
        "final_rating": run_rating(final_state),
        "run_settings": settings,
        "agent_stats": final_state.get("agent_stats", []),
    }

    directory.mkdir(parents=True, exist_ok=True)

    horizon = parse_analysis_horizon(final_state["analysis_horizon"])
    log_path = directory / f"full_states_log_{trade_date}_{horizon}.json"
    with open(log_path, "w", encoding="utf-8") as f:
        # Reports can be in any language and this file is read by a person.
        json.dump(entry, f, indent=4, ensure_ascii=False)
