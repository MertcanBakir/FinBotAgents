"""Portfolio Manager: synthesises the research and trading plans into the final decision.

Uses LangChain's ``with_structured_output`` so the LLM produces a typed
``PortfolioDecision`` directly, in a single call. Its rating is the run's
``final_rating``, and the decision is rendered to markdown as
``final_trade_decision`` for the memory log, CLI display and saved reports.
When a provider does not expose structured output, the agent falls back to
free-text generation and the rating is read from that text.
"""

from __future__ import annotations

import re

from finbotagents.agents.context import (
    get_instrument_context_from_state,
    get_language_instruction,
    get_portfolio_context_from_state,
)
from finbotagents.agents.rating import parse_rating
from finbotagents.agents.schemas import PortfolioDecision, render_pm_decision
from finbotagents.agents.structured import NO_EXTERNAL_TOOLS, bind_structured, invoke_structured
from finbotagents.dataflows.config import get_config
from finbotagents.horizons import horizon_context, horizon_label, parse_analysis_horizon

_HORIZON_LINE = re.compile(
    r"(?im)^[ \t]*(?:[-*][ \t]+|#{1,6}[ \t]+)?(?:\*\*|__)?"
    r"(?:Time Horizon|Analysis Horizon|Analiz Vadesi|Vade)"
    r"[ \t]*(?:\*\*|__)?[ \t]*:.*$"
)


def create_portfolio_manager(llm):
    structured_llm = bind_structured(llm, PortfolioDecision, "Portfolio Manager")

    def portfolio_manager_node(state) -> dict:
        instrument_context = get_instrument_context_from_state(state)
        portfolio_context = get_portfolio_context_from_state(state)

        horizon = parse_analysis_horizon(state.get("analysis_horizon"))
        horizon_instruction = horizon_context(horizon) + " Assess the decision and any price target for this horizon."
        selected_label = horizon_label(horizon, get_config().get("output_language", "English"))

        research_plan = state["investment_plan"]
        trader_plan = state["trader_investment_plan"]

        past_context = state.get("past_context", "")
        lessons_line = (
            f"- Lessons from prior decisions and outcomes:\n{past_context}\n"
            if past_context
            else ""
        )

        prompt = f"""As the Portfolio Manager, evaluate the research and trading plans and deliver the final trading decision.

{instrument_context}

{portfolio_context}

{horizon_instruction}

---

**Rating Scale** (use exactly one):
- **Buy**: Strong conviction to enter or add to position
- **Overweight**: Favorable outlook, gradually increase exposure
- **Hold**: Maintain current position, no action needed
- **Underweight**: Reduce exposure, take partial profits
- **Sell**: Exit position or avoid entry

**Context:**
- Research Manager's investment plan: **{research_plan}**
- Trader's transaction proposal: **{trader_plan}**
{lessons_line}

---

Ground every conclusion in the research and trading plans. Weigh potential returns against risks and uncertainties; conflict alone is not a reason to Hold. Choose Hold when the evidence is balanced or too thin to support a directional call.

## Output

Write these sections, in this order, starting with the rating on its own line:

- **Rating**: exactly one of Buy / Overweight / Hold / Underweight / Sell
- **Executive Summary**: the call and how to act on it
- **Investment Thesis**: the evidence that decided it, and what would change it

{NO_EXTERNAL_TOOLS}{get_language_instruction()}"""

        # The typed rating is the decision; the rendered text only carries it.
        # Read back from text, a rating the thesis quotes could replace it.
        decision = invoke_structured(structured_llm, prompt, "Portfolio Manager")
        if decision is not None:
            final_trade_decision = render_pm_decision(decision, horizon_label=selected_label)
            final_rating = decision.rating.value
        else:
            final_trade_decision = llm.invoke(prompt).content
            final_rating = parse_rating(final_trade_decision)
            final_trade_decision = _HORIZON_LINE.sub("", final_trade_decision).rstrip()
            final_trade_decision += f"\n\n**Time Horizon**: {selected_label}"

        return {
            "final_trade_decision": final_trade_decision,
            "final_rating": final_rating,
        }

    return portfolio_manager_node
