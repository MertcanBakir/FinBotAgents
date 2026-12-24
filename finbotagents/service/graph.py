"""Small graph adapter: no auto-settlement, report files or CLI changes."""

from __future__ import annotations

from finbotagents.graph.trading_graph import FinBotAgentsGraph
from finbotagents.market_clock import historical_request

from .memory import BoundMemory


class HeadlessTradingGraph(FinBotAgentsGraph):
    def __init__(self, *, config: dict, analysts: tuple[str, ...], memory: BoundMemory):
        super().__init__(
            selected_analysts=analysts, debug=False, config=config, update_global_config=False
        )
        self.memory_log = memory
        self.memory_read_failed = False

    def _memory_step(self, state):
        try:
            bound = self.memory_log
            if getattr(bound.repository, "central", False) is True:
                if state["company_of_interest"] != bound.ticker:
                    raise ValueError("MEMORY_SCOPE_MISMATCH")
                if historical_request():
                    return {"past_context": "", "memory_records_used": 0, "memory_note": ""}
                context = bound.repository.read_live(
                    state, user_id=bound.user_id, as_of=bound.as_of, max_chars=bound.max_chars
                )
                return {
                    "past_context": context.text,
                    "memory_records_used": context.count,
                    "memory_note": "",
                }
            return {
                "past_context": self.memory_log.get_past_context(state["company_of_interest"]),
                "memory_note": "",
            }
        except Exception:
            self.memory_read_failed = True
            return {"past_context": "", "memory_note": "MEMORY_READ_UNAVAILABLE"}

    def record_decision(self, company_name, trade_date, final_state):
        # AnalysisEngine records only a successfully normalized, complete result.
        # In particular, do not write the upstream ticker/date state file or the
        # CLI's shared markdown memory. No LLM is called by this hook.
        return None
