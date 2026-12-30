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
    on_checkpoint=None,
    callbacks=None,
    horizon=None,
):
    """Use the public date for resume identity and the market date for evidence."""
    checkpoint_date = str(request_date) if request_date is not None else trade_date
    initial = graph.create_run_state(ticker, trade_date, asset_type)
    with graph.checkpoint_scope(ticker, checkpoint_date, asset_type) as thread:
        if on_event is None:
            graph.agent_stats.reset()
            callbacks = [graph.agent_stats]
        args = graph.propagator.get_graph_args(callbacks=callbacks)
        if thread is not None:
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = thread
            if on_checkpoint is not None:
                on_checkpoint()
        graph_input = graph.checkpoint_input(initial)
        if on_event is None:
            state = graph.graph.invoke(graph_input, **args)
        else:
            state = {}
            for messages, chunk in stream_into(graph, graph_input, state, **args):
                on_event(messages, chunk)

        if horizon is not None:
            state["analysis_horizon"] = horizon
        if request_date is not None:
            state["analysis_date"] = checkpoint_date
        state["agent_stats"] = graph.agent_stats.snapshot()
        state["statistics_metadata"] = graph.statistics_metadata()
        if graph._resuming:
            state["statistics_metadata"]["resumed"] = True
        # A failed write must leave the checkpoint available to retry.
        graph.record_decision(ticker, trade_date, state)
        graph.clear_checkpoint_on_success(ticker, checkpoint_date, asset_type)
        return state
