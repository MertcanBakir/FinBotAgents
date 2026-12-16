"""Run a basic, configured analysis from the command line."""

from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.graph.trading_graph import FinBotAgentsGraph


def main():
    # DEFAULT_CONFIG already applies FINBOTAGENTS_* env-var overrides
    # (llm_provider, deep_think_llm, quick_think_llm, backend_url, etc.),
    # so users can switch models or endpoints purely via .env without
    # editing this script. Override individual keys here only when you
    # want a hard-coded value that should ignore the environment.
    config = {**DEFAULT_CONFIG, "analysis_horizon": "medium_3m"}

    # Initialize with custom config
    ta = FinBotAgentsGraph(debug=True, config=config)

    # forward propagate
    _, decision = ta.propagate("NVDA", "2026-09-01")
    print(decision)


if __name__ == "__main__":
    main()
