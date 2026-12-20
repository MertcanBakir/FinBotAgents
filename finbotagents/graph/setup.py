from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from finbotagents.agents import (
    create_fundamentals_analyst,
    create_macro_analyst,
    create_market_analyst,
    create_news_analyst,
    create_research_manager,
    create_trader,
)
from finbotagents.agents.researchers.common import create_researcher, render_debate
from finbotagents.agents.state import AgentState

from .analyst_execution import build_analyst_execution_plan


def _analyst_graph(spec, agent):
    """Keep each analyst's messages private and publish only its report."""
    fields = {spec.report_key: str, f"{spec.key}_key_findings": dict}
    if spec.key == "market":
        fields.update(market_data_vendor=str, market_data_adjustment=str, market_data_provenance=dict)
    output = TypedDict(f"{spec.key.capitalize()}Report", fields)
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
        max_debate_rounds: int = 1,
    ):
        """Initialize with required components."""
        self.quick_thinking_llm = quick_thinking_llm
        self.deep_thinking_llm = deep_thinking_llm
        self.max_debate_rounds = max_debate_rounds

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

        manager = create_research_manager(self.deep_thinking_llm)
        def research_manager_node(state):
            return manager({**state, "selected_analysts": list(selected_analysts)})
        trader_node = create_trader(self.quick_thinking_llm)


        workflow = StateGraph(AgentState)

        for spec in plan.specs:
            workflow.add_node(spec.agent_node,
                              _analyst_graph(spec, analyst_factories[spec.key]()))

        workflow.add_node("Research Manager", research_manager_node)
        workflow.add_node("Trader", trader_node)

        # The analysts work at the same time; the research debate starts once
        # every one of them has filed its report. The memory log settles past
        # decisions alongside them: the Research Manager reads its lessons.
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
        rounds = self.max_debate_rounds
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
        workflow.add_edge("Trader", END)

        return workflow
