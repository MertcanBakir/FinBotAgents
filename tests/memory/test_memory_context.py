from finbotagents.graph.propagation import Propagator

# ---------------------------------------------------------------------------
# Memory context in state
# ---------------------------------------------------------------------------

class TestMemoryContext:

    # past_context in initial state

    def test_past_context_in_initial_state(self):
        propagator = Propagator()
        state = propagator.create_initial_state("NVDA", "2026-01-10", analysis_horizon="medium_3m", past_context="some context")
        assert "past_context" in state
        assert state["past_context"] == "some context"

    def test_past_context_defaults_to_empty(self):
        propagator = Propagator()
        state = propagator.create_initial_state("NVDA", "2026-01-10", analysis_horizon="medium_3m")
        assert state["past_context"] == ""
