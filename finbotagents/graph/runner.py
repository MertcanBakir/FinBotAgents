"""One execution lifecycle for interactive, headless and programmatic analyses."""

from .propagation import stream_into


def debug_printer():
    """Print a repeated snapshot message only once per run."""
    printed = set()

    def display(messages, chunk):
        for message in messages:
            key = getattr(message, "id", None) or (type(message).__name__, repr(message.content))
            if key not in printed:
                printed.add(key)
                message.pretty_print()

    return display


def execute_analysis(
    graph,
    ticker,
    trade_date,
    asset_type,
    *,
    request_date=None,
    on_event=None,
    callbacks=None,
    horizon=None,
):
    """Start with fresh state and record the decision only after graph success."""
    initial = graph.create_run_state(ticker, trade_date, asset_type)
    if on_event is None:
        graph.agent_stats.reset()
        args = graph.propagator.get_graph_args(callbacks=[graph.agent_stats])
        state = graph.graph.invoke(initial, **args)
    else:
        args = graph.propagator.get_graph_args(callbacks=callbacks)
        state = {}
        for messages, chunk in stream_into(graph, initial, state, **args):
            on_event(messages, chunk)

    if horizon is not None:
        state["analysis_horizon"] = horizon
    if request_date is not None:
        state["analysis_date"] = str(request_date)
    state["agent_stats"] = graph.agent_stats.snapshot()
    state["statistics_metadata"] = graph.statistics_metadata()
    graph.record_decision(ticker, trade_date, state)
    return state
