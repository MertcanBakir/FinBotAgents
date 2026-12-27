import pytest
from pydantic import ValidationError

from finbotagents.agents.schemas import (
    ResearchPlan,
    TraderProposal,
    render_final_decision,
    render_research_plan,
)
from finbotagents.agents.structured import invoke_required_structured


def research():
    return ResearchPlan(recommendation="Buy", decisive_evidence="Evidence and mechanism", strongest_counterargument="Counter", missing_or_unreliable_evidence="Missing", invalidation_condition="Revenue falls")


@pytest.mark.parametrize("language", ["tr", "Turkish", "Türkçe", "English", "German"])
def test_combines_research_and_wait_without_changing_rating(language):
    trader = TraderProposal(execution_status="wait", action="Hold", timing_reasoning="Await earnings")
    result = render_final_decision(research(), trader, "medium_3m", language)
    assert "**Rating**: Buy" in result
    assert "**Recommendation**:" not in result
    assert "**Recommendation**: Buy" in render_research_plan(research())
    assert "**Time Horizon**: Medium (3 months)" in result
    assert "**Entry Price**: No new trade" in result
    assert "**Stop Loss**: Not applicable" in result
    assert "**Execution Status**: wait" in result and "**Action**: Hold" in result
    assert "Evidence and mechanism" in result and "Revenue falls" in result
    assert "Position Sizing" not in result


def test_conditional_requires_trigger():
    with pytest.raises(ValidationError):
        TraderProposal(execution_status="conditional", action="Buy", timing_reasoning="Wait")


def test_unsupported_structured_output_fails_explicitly():
    with pytest.raises(RuntimeError, match="structured output"):
        invoke_required_structured(None, "", ResearchPlan, "Research Manager")


def test_research_rejects_portfolio_rating():
    with pytest.raises(ValidationError):
        ResearchPlan(recommendation="Unsupported", decisive_evidence="e", strongest_counterargument="c", missing_or_unreliable_evidence="m", invalidation_condition="i")


def test_memory_reaches_research_but_not_trader():
    from unittest.mock import Mock

    from finbotagents.agents.managers.research_manager import create_research_manager
    from finbotagents.agents.trader.trader import create_trader
    llm = Mock()
    structured = llm.with_structured_output.return_value
    structured.invoke.return_value = research()
    debate = {key: key for key in ("bull_initial", "bear_initial", "bull_response", "bear_response", "bull_update", "bear_update")}
    state = {"company_of_interest": "NVDA", "analysis_horizon": "medium_3m", "investment_debate_state": debate, "past_context": "LESSON"}
    state.update(create_research_manager(llm)(state))
    assert "LESSON" in structured.invoke.call_args.args[0]
    structured.invoke.return_value = TraderProposal(execution_status="wait", action="Hold", timing_reasoning="Await earnings")
    state["market_report"] = "Price data"
    output = create_trader(llm)(state)
    prompt = structured.invoke.call_args.args[0]
    assert "LESSON" not in prompt and "Price data" in prompt
    assert output["final_trade_decision"].startswith("**Rating**: Buy")


def test_structured_failure_retries_then_fails():
    from unittest.mock import Mock
    llm = Mock()
    llm.invoke.side_effect = ValueError("bad response")
    with pytest.raises(RuntimeError, match="could not produce"):
        invoke_required_structured(llm, "prompt", ResearchPlan, "Research Manager")
    assert llm.invoke.call_count == 2


def test_wait_cannot_claim_an_immediate_buy():
    with pytest.raises(ValidationError):
        TraderProposal(execution_status="wait", action="Buy", timing_reasoning="Wait")


@pytest.mark.parametrize("value,expected", [("15%", None), ("$1,234.50", 1234.5), ("100-120", None), ("189.5", 189.5)])
def test_price_levels_only_accept_absolute_numbers(value, expected):
    trader = TraderProposal(execution_status="act_now", action="Buy", timing_reasoning="Price supports entry", entry_price=value)
    assert trader.entry_price == expected
