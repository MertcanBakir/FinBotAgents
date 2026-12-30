"""Representative live report for database and transport tests."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.memory.central import build_report, market_day


def example(horizon="short_1m"):
    now = datetime.now(UTC) - timedelta(days=3)
    day = market_day(now).isoformat()
    state = {
        "company_of_interest": "NVDA",
        "trade_date": day,
        "analysis_horizon": horizon,
        "final_rating": "Hold",
        "selected_analysts": ["market"],
        "market_report": "evidence",
        "market_key_findings": {"status": "available", "currency": "USD"},
        "instrument_identity": {"sector": "Technology"},
        "investment_debate_state": {"bull_history": "growth", "bear_history": "risk"},
        "investment_plan": "Balanced evidence",
        "trader_investment_plan": "Action: Hold",
        "final_trade_decision": "**Rating**: Hold\n\n**Decisive Evidence**: balanced",
        "research_plan": {
            "recommendation": "Hold",
            "decisive_evidence": "balanced",
            "strongest_counterargument": "risk",
            "missing_or_unreliable_evidence": "",
            "invalidation_condition": "change",
        },
        "trader_proposal": {
            "action": "Hold",
            "execution_status": "wait",
            "timing_reasoning": "balanced",
            "reference_price": 100,
            "reference_date": day,
            "price_status": "no_trade",
            "entry_source": None,
            "stop_source": None,
        },
        "agent_stats": [
            {
                "agent": "Research Manager",
                "tokens_in": 5,
                "tokens_out": 7,
                "llm_calls": 1,
                "usage_missing": 0,
                "errors": 0,
                "data_accesses": {},
                "llm_details": ["private"],
            }
        ],
    }
    return build_report(state, DEFAULT_CONFIG, uuid4(), now)
