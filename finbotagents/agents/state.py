from typing import Annotated

from langgraph.graph import MessagesState
from typing_extensions import TypedDict

from finbotagents.horizons import AnalysisHorizon


# Researcher team state
class InvestDebateState(TypedDict):
    rounds: list[dict[str, str]]
    bull_update: str
    bear_update: str
    bull_initial: str
    bear_initial: str
    bull_response: str
    bear_response: str
    bull_history: Annotated[
        str, "Bullish Conversation history"
    ]
    bear_history: Annotated[
        str, "Bearish Conversation history"
    ]
    history: Annotated[str, "Conversation history"]
    current_response: Annotated[str, "Latest response"]
    count: Annotated[int, "Length of the current conversation"]


class AgentState(MessagesState):
    company_of_interest: Annotated[str, "Company that we are interested in trading"]
    asset_type: Annotated[str, "Asset type under analysis such as stock or crypto"]
    instrument_context: Annotated[str, "Deterministic ticker identity resolved at run start"]
    instrument_identity: dict
    trade_date: Annotated[str, "The analysis date; data is served as of it"]
    analysis_horizon: Annotated[AnalysisHorizon, "User-selected analysis horizon"]

    # research step
    market_report: Annotated[str, "Report from the Market Analyst"]
    market_key_findings: dict
    market_data_vendor: str
    market_data_adjustment: str
    market_data_provenance: dict
    macro_report: Annotated[str, "Report from the Macro Analyst"]
    macro_key_findings: dict
    news_report: Annotated[str, "Report from the News Analyst on company and world news"]
    news_key_findings: dict
    fundamentals_report: Annotated[str, "Report from the Fundamentals Analyst"]
    fundamentals_key_findings: dict

    bull_initial: str
    bear_initial: str
    bull_response: str
    bear_response: str
    bull_update: str
    bear_update: str

    # researcher team discussion step
    investment_debate_state: Annotated[
        InvestDebateState, "Current state of the debate on if to invest or not"
    ]
    selected_analysts: list[str]
    research_manager_context: dict
    research_plan: dict
    trader_proposal: dict
    investment_plan: Annotated[str, "Investment plan from the Research Manager"]

    trader_investment_plan: Annotated[str, "Transaction proposal from the Trader"]

    final_trade_decision: Annotated[str, "Final combined research and trader decision"]
    final_rating: Annotated[str, "Research Manager rating"]
    past_context: Annotated[str, "Memory log context for the Research Manager (same-ticker decisions + cross-ticker lessons), written by the Memory Log step"]
    memory_note: Annotated[str, "What the Memory Log step could not settle or read this run, for the report; empty when all went well"]
    portfolio_context: Annotated[str, "Caller-supplied holdings and cash, rendered at run start; empty when not provided"]
