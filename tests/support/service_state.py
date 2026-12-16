"""Representative graph state used by service tests."""

import pytest


@pytest.fixture
def state():
    return {
        "company_of_interest": "NVDA",
        "trade_date": "2026-10-17",
        "market_report": "Technical evidence",
        "fundamentals_report": "Fundamental evidence",
        "news_report": "News evidence",
        "macro_report": "Sentiment evidence",
        "investment_debate_state": {
            "bull_history": "Bull evidence",
            "bear_history": "Bear evidence",
        },
        "investment_plan": "Research-manager rationale",
        "trader_investment_plan": "**Action**: Buy\n\n**Reasoning**: Measured entry.",
        "risk_debate_state": {
            "aggressive_history": "Aggressive evidence",
            "conservative_history": "Conservative evidence",
            "neutral_history": "Neutral evidence",
        },
        "final_trade_decision": "**Rating**: Overweight\n\n**Executive Summary**: Staged entry.\n\n**Investment Thesis**: Evidence, not certainty.",
        "final_rating": "Overweight",
    }

