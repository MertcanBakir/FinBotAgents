"""Synthesize the debate into a horizon-specific research view."""
from finbotagents.agents.context import get_instrument_context_from_state, get_language_instruction
from finbotagents.agents.schemas import ResearchPlan, render_research_plan
from finbotagents.agents.structured import (
    NO_EXTERNAL_TOOLS,
    bind_structured,
    invoke_required_structured,
)
from finbotagents.horizons import horizon_context, parse_analysis_horizon


def create_research_manager(llm):
    structured_llm = bind_structured(llm, ResearchPlan, "Research Manager")

    def research_manager_node(state):
        debate = state["investment_debate_state"]
        keys = ("bull_initial", "bear_initial", "bull_response", "bear_response", "bull_update", "bear_update")
        if not all(debate.get(key) for key in keys):
            raise ValueError("Incomplete research debate")
        history = debate.get("history") or "\n\n".join(f"{key}:\n{debate[key]}" for key in keys)
        prompt = f'''You are the Research Manager. Determine a Buy, Hold or Sell research view for the selected horizon.
        Compare each side's strongest supported claim by evidence and causal mechanism, not vote counting or repetition.
        Conflict alone is not a reason to Hold; Hold is appropriate when evidence is balanced or insufficient.
        Distinguish observations, missing data and hypothetical scenarios.
        Explain the strongest counterargument, unreliable or missing evidence, and a concrete observable invalidation condition.
        Do not invent evidence, thresholds or sources. Do not propose trade levels, timing or position sizing.
        {get_instrument_context_from_state(state)}
        {horizon_context(parse_analysis_horizon(state.get("analysis_horizon")))}
        Past lessons (not current market evidence): {state.get("past_context", "") or "none"}
        Debate:\n{history}
{NO_EXTERNAL_TOOLS}{get_language_instruction()}'''
        plan = invoke_required_structured(structured_llm, prompt, ResearchPlan, "Research Manager")
        rendered = render_research_plan(plan)
        return {"research_plan": plan.model_dump(mode="json"), "investment_plan": rendered,
                "final_rating": plan.recommendation.value,
                "investment_debate_state": {**debate, "current_response": rendered}}
    return research_manager_node
