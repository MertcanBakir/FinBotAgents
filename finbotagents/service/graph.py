"""Small graph adapter: no auto-settlement, report files or CLI changes."""

from __future__ import annotations

from finbotagents.graph.trading_graph import FinBotAgentsGraph
from finbotagents.market_clock import historical_request

from .memory import BoundMemory


class HeadlessTradingGraph(FinBotAgentsGraph):
    def __init__(self, *, config: dict, analysts: tuple[str, ...], memory: BoundMemory | None):
        super().__init__(
            selected_analysts=analysts, debug=False, config=config, update_global_config=False
        )
        self.live_memory = memory
        self.memory_read_failed = False

    def _memory_step(self, state):
        bound = self.live_memory
        if bound is None or historical_request():
            return {"past_context": "", "memory_records_used": 0, "memory_note": ""}
        try:
            if state["company_of_interest"] != bound.ticker:
                raise ValueError("MEMORY_SCOPE_MISMATCH")
            context = bound.repository.read_live(
                state, user_id=bound.user_id, as_of=bound.as_of, max_chars=bound.max_chars
            )
            return {
                "past_context": context.text,
                "memory_records_used": context.count,
                "memory_note": "",
            }
        except Exception:
            self.memory_read_failed = True
            return {"past_context": "", "memory_note": "MEMORY_READ_UNAVAILABLE"}

    def record_decision(self, company_name, trade_date, final_state):
        # The worker persists normalized live reports with job completion.
        return None
