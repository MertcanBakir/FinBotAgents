import pytest
from langchain_core.outputs import LLMResult

from finbotagents.agent_stats import AgentStatsHandler


@pytest.mark.parametrize("key", ["usage", "token_usage"])
def test_live_and_report_share_token_fallback(key):
    handler = AgentStatsHandler()
    handler.on_chain_start({}, {}, run_id="a", metadata={"langgraph_node": "Trader"})
    handler.on_chat_model_start({}, [[]], run_id="b", parent_run_id="a")
    handler.on_tool_start({}, "input", run_id="c", parent_run_id="a")
    usage = {"prompt_tokens": 12, "completion_tokens": 7}
    handler.on_llm_end(LLMResult(generations=[], llm_output={key: usage}), run_id="b")
    totals = handler.get_stats()
    assert totals == {"llm_calls": 1, "tool_calls": 1, "tokens_in": 12, "tokens_out": 7}
    row = handler.snapshot()[0]
    for field in ("llm_calls", "tokens_in", "tokens_out"):
        assert totals[field] == row[field]
    handler.reset()
    assert not any(handler.get_stats().values())
