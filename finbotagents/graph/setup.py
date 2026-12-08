from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from finbotagents.agents import (
    create_aggressive_debator,
    create_conservative_debator,
    create_fundamentals_analyst,
    create_macro_analyst,
    create_market_analyst,
    create_neutral_debator,
    create_news_analyst,
    create_portfolio_manager,
    create_research_manager,
    create_trader,
)
from finbotagents.agents.researchers.common import create_researcher, render_debate
from finbotagents.agents.state import AgentState

from .analyst_execution import build_analyst_execution_plan
from .conditional_logic import ConditionalLogic

# Every target a shared conditional router can return. Each edge driven by the
# router maps all of them, so a fall-through return (e.g. under prompt/i18n/
# refactor drift in the speaker labels) can never hit a missing path_map entry
# and crash LangGraph mid-run (#1088).
RISK_ANALYSIS_PATH_MAP = {
    "Aggressive Analyst": "Aggressive Analyst",
    "Conservative Analyst": "Conservative Analyst",
    "Neutral Analyst": "Neutral Analyst",
    "Portfolio Manager": "Portfolio Manager",
}


def _analyst_graph(spec, agent):
    """Keep each analyst's messages private and publish only its report."""
    output = TypedDict(f"{spec.key.capitalize()}Report", {spec.report_key: str})
    graph = StateGraph(AgentState, output_schema=output)
    graph.add_node("agent", agent)
    graph.add_edge(START, "agent")
    graph.add_edge("agent", END)
    return graph.compile()


class GraphSetup:
    """Handles the setup and configuration of the agent graph."""

    def __init__(
        self,
        quick_thinking_llm: Any,
        deep_thinking_llm: Any,
        conditional_logic: ConditionalLogic,
    ):
        """Initialize with required components."""
        self.quick_thinking_llm = quick_thinking_llm
        self.deep_thinking_llm = deep_thinking_llm
        self.conditional_logic = conditional_logic

    def setup_graph(
        self, selected_analysts=("market", "macro", "news", "fundamentals"), memory_node=None
    ):
        """Set up and compile the agent workflow graph.

        Args:
            selected_analysts (list): List of analyst types to include. Options are:
                - "market": Market analyst
                - "macro": Sentiment analyst
                - "news": News analyst
                - "fundamentals": Fundamentals analyst
            memory_node: Node that settles past decisions and returns the run's
                ``past_context``. It runs alongside the analysts.
        """
        plan = build_analyst_execution_plan(selected_analysts)

        analyst_factories = {
            "market": lambda: create_market_analyst(self.quick_thinking_llm),
            "macro": lambda: create_macro_analyst(self.quick_thinking_llm),
            "news": lambda: create_news_analyst(self.quick_thinking_llm),
            "fundamentals": lambda: create_fundamentals_analyst(self.quick_thinking_llm),
        }

        research_manager_node = create_research_manager(self.deep_thinking_llm)
        trader_node = create_trader(self.quick_thinking_llm)

        aggressive_analyst = create_aggressive_debator(self.quick_thinking_llm)
        neutral_analyst = create_neutral_debator(self.quick_thinking_llm)
        conservative_analyst = create_conservative_debator(self.quick_thinking_llm)
        portfolio_manager_node = create_portfolio_manager(self.deep_thinking_llm)

        workflow = StateGraph(AgentState)

        for spec in plan.specs:
            workflow.add_node(spec.agent_node,
                              _analyst_graph(spec, analyst_factories[spec.key]()))

        workflow.add_node("Research Manager", research_manager_node)
        workflow.add_node("Trader", trader_node)
        workflow.add_node("Aggressive Analyst", aggressive_analyst)
        workflow.add_node("Neutral Analyst", neutral_analyst)
        workflow.add_node("Conservative Analyst", conservative_analyst)
        workflow.add_node("Portfolio Manager", portfolio_manager_node)

        # The analysts work at the same time; the research debate starts once
        # every one of them has filed its report. The memory log settles past
        # decisions alongside them: only the Portfolio Manager reads its lessons.
        first_steps = [spec.agent_node for spec in plan.specs]
        if memory_node is not None:
            workflow.add_node("Memory Log", memory_node)
            first_steps.append("Memory Log")
        for node in first_steps:
            workflow.add_edge(START, node)
        phases = (("initial", "Bull Researcher", "Bear Researcher"),
                  ("response", "Bull Response", "Bear Response"),
                  ("update", "Bull Update", "Bear Update"))
        for phase, bull_name, bear_name in phases:
            workflow.add_node(bull_name, create_researcher(self.quick_thinking_llm, "bull", phase))
            workflow.add_node(bear_name, create_researcher(self.quick_thinking_llm, "bear", phase))
            def merge(state, phase=phase):
                debate = dict(state["investment_debate_state"])
                for side in ("bull", "bear"):
                    key = f"{side}_{phase}"
                    value = state.get(key)
                    if not value:
                        raise ValueError(f"Missing researcher result: {key}")
                    debate[key] = value
                if phase == "update":
                    debate["rounds"] = [*debate.get("rounds", []), {f"{side}_{kind}": debate[f"{side}_{kind}"] for kind in ("response", "update") for side in ("bull", "bear")} ]
                    debate = render_debate(debate)
                return {"investment_debate_state": debate}
            workflow.add_node(f"Merge {phase}", merge)
            workflow.add_edge([bull_name, bear_name], f"Merge {phase}")
        for node in ("Bull Researcher", "Bear Researcher"):
            workflow.add_edge(first_steps, node)
        for phase, targets in (("initial", ("Bull Response", "Bear Response")),
                               ("response", ("Bull Update", "Bear Update"))):
            for target in targets:
                workflow.add_edge(f"Merge {phase}", target)
        rounds = self.conditional_logic.max_debate_rounds
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= 5:
            raise ValueError("max_debate_rounds must be between 1 and 5")
        def next_round(state):
            if len(state["investment_debate_state"].get("rounds", [])) >= rounds:
                return ["Research Manager"]
            return ["Bull Response", "Bear Response"]
        workflow.add_conditional_edges("Merge update", next_round, {
            "Research Manager": "Research Manager", "Bull Response": "Bull Response", "Bear Response": "Bear Response",
        })
        workflow.add_edge("Research Manager", "Trader")
        workflow.add_edge("Trader", "Aggressive Analyst")
        # All three risk edges share the complete RISK_ANALYSIS_PATH_MAP (#1088).
        for risk_node in ("Aggressive Analyst", "Conservative Analyst", "Neutral Analyst"):
            workflow.add_conditional_edges(
                risk_node,
                self.conditional_logic.should_continue_risk_analysis,
                RISK_ANALYSIS_PATH_MAP,
            )

        workflow.add_edge("Portfolio Manager", END)

        return workflow
