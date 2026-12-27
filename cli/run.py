"""Running one analysis from the CLI: build the graph, stream it into the live view, save the report."""

import sys
import time
from pathlib import Path

import typer
from rich.live import Live

from cli.display import (
    ANALYST_ORDER,
    AnalystWallTimeTracker,
    classify_message_type,
    console,
    create_layout,
    update_analyst_statuses,
    update_display,
    update_research_team_status,
)
from cli.display_buffer import MessageBuffer
from cli.reports import offer_reports
from cli.run_writer import RunWriter
from cli.selections import get_user_selections, unattended_gaps
from cli.stats_handler import StatsCallbackHandler
from finbotagents.agents.rating import is_review, run_rating
from finbotagents.dataflows.symbols import safe_ticker_component
from finbotagents.default_config import DEFAULT_CONFIG, brand_env
from finbotagents.graph.analyst_execution import (
    build_analyst_execution_plan,
)
from finbotagents.graph.propagation import stream_into
from finbotagents.graph.trading_graph import FinBotAgentsGraph


def _run_directory(config: dict, ticker: str, trade_date: str) -> Path:
    """Where this run writes, with the ticker validated as a path component.

    Every other path that interpolates a ticker checks it first; a value of
    ".." here would place the run outside the results directory.
    """
    directory = Path(config["results_dir"]) / safe_ticker_component(ticker) / trade_date
    return directory / config["analysis_horizon"]


def _announce_checkpoint_state(graph, message_buffer, ticker: str, trade_date: str) -> None:
    """Say whether this run resumed a saved one, where the user can see it.

    The graph logs this, but nothing in the CLI configures logging and the live
    view owns the screen, so a resume was invisible.
    """
    if getattr(graph, "_resuming", False):
        message_buffer.add_message("System", f"Resuming the saved run for {ticker} on {trade_date}")
    else:
        message_buffer.add_message("System", f"Starting fresh for {ticker} on {trade_date}")


def _build_run_config(selections: dict, checkpoint: bool | None) -> dict:
    """Assemble the run config from interactive selections, honoring env precedence.

    Round counts and checkpoint follow "explicit env/flag wins": an env-applied
    value on DEFAULT_CONFIG is preserved unless the user overrode it on the CLI.
    """
    config = DEFAULT_CONFIG.copy()
    # Explicit environment overrides continue to take precedence over the selection.
    if brand_env("FINBOTAGENTS_MAX_DEBATE_ROUNDS"):
        console.print(
            f"max_debate_rounds from FINBOTAGENTS_MAX_DEBATE_ROUNDS: {config['max_debate_rounds']}"
        )
    else:
        config["max_debate_rounds"] = selections["research_depth"]
    config["quick_think_llm"] = selections["quick_think_llm"]
    config["deep_think_llm"] = selections["deep_think_llm"]
    config["backend_url"] = selections["backend_url"]
    config["llm_provider"] = selections["llm_provider"].lower()
    # Provider-specific thinking configuration. Only the main provider's is
    # asked; a tier on another provider keeps its configured value (#1440).
    for key in ("google_thinking_level", "openai_reasoning_effort", "anthropic_effort"):
        if selections.get(key) is not None:
            config[key] = selections[key]
    config["analysis_horizon"] = selections["analysis_horizon"]
    config["output_language"] = selections.get("output_language", "English")
    # --checkpoint/--no-checkpoint overrides only when explicitly given; omitting
    # the flag preserves FINBOTAGENTS_CHECKPOINT_ENABLED / the default (#976).
    if checkpoint is not None:
        config["checkpoint_enabled"] = checkpoint
    return config


def run_analysis(checkpoint: bool | None = None, flags=None):
    flags = flags or {}
    # With no terminal nothing can answer a prompt: name every question still
    # open before any model is called, rather than stopping at the first one.
    if not (sys.stdin and sys.stdin.isatty()):
        gaps = unattended_gaps(flags)
        if gaps:
            console.print("[red]No terminal to answer the setup questions. Set:[/red]")
            for gap in gaps:
                console.print(f"  {gap}")
            raise typer.Exit(code=1)

    selections = get_user_selections(flags)

    from datetime import UTC, date, datetime

    from finbotagents.market_clock import market_clock

    started = datetime.now(UTC)
    requested = date.fromisoformat(str(selections["analysis_date"]))
    with market_clock(selections["asset_type"], started, requested=requested):
        return _run_selected(selections, checkpoint, flags, started, requested)


def _update_progress(message_buffer, messages, chunk, tracker):
    """Apply one stream event to this invocation's live view."""
    for message in messages:
        msg_id = getattr(message, "id", None)
        if msg_id is not None:
            if msg_id in message_buffer._processed_message_ids:
                continue
            message_buffer._processed_message_ids.add(msg_id)

        msg_type, content = classify_message_type(message)
        if content and content.strip():
            message_buffer.add_message(msg_type, content)

        if hasattr(message, "tool_calls") and message.tool_calls:
            for tool_call in message.tool_calls:
                if isinstance(tool_call, dict):
                    message_buffer.add_tool_call(tool_call["name"], tool_call["args"])
                else:
                    message_buffer.add_tool_call(tool_call.name, tool_call.args)

    if chunk is None:  # a step inside an analyst's graph: messages only
        return

    update_analyst_statuses(
        message_buffer,
        chunk,
        wall_time_tracker=tracker,
    )

    # Research Team - Handle Investment Debate State
    if chunk.get("investment_debate_state"):
        debate_state = chunk["investment_debate_state"]
        bull_hist = debate_state.get("bull_history", "").strip()
        bear_hist = debate_state.get("bear_history", "").strip()
        judge = (chunk.get("investment_plan") or "").strip()

        # Only update status when there's actual content
        if bull_hist or bear_hist:
            update_research_team_status(message_buffer, "in_progress")
        if bull_hist:
            message_buffer.update_report_section(
                "investment_plan", f"### Bull Researcher Analysis\n{bull_hist}"
            )
        if bear_hist:
            message_buffer.update_report_section(
                "investment_plan", f"### Bear Researcher Analysis\n{bear_hist}"
            )
        if judge:
            message_buffer.update_report_section(
                "investment_plan", f"### Research Manager Decision\n{judge}"
            )
            update_research_team_status(message_buffer, "completed")
            message_buffer.update_agent_status("Trader", "in_progress")

    # Trading Team
    if chunk.get("trader_investment_plan"):
        message_buffer.update_report_section(
            "trader_investment_plan", chunk["trader_investment_plan"]
        )
        if message_buffer.agent_status.get("Trader") != "completed":
            message_buffer.update_agent_status("Trader", "completed")

    if chunk.get("final_trade_decision"):
        message_buffer.update_report_section(
            "final_trade_decision", f"### Final Decision\n{chunk['final_trade_decision']}"
        )


def _run_selected(selections, checkpoint, flags, started, requested):
    from finbotagents.market_clock import analysis_market_day, application_day
    from finbotagents.memory.device import DeviceMemory

    config = _build_run_config(selections, checkpoint)
    trade_date = analysis_market_day(requested, started, selections["asset_type"]).isoformat()
    config["market_date"] = trade_date
    device = None
    config["cli_memory_scope"] = "isolated"
    config["memory_log_path"] = None
    if not flags.get("no_memory") and requested == application_day(started):
        device = DeviceMemory(started=started)
        config["cli_memory_scope"] = device.scope

    stats_handler = StatsCallbackHandler()

    # Normalize analyst selection to predefined order (selection is a 'set', order is fixed)
    selected_set = {analyst.value for analyst in selections["analysts"]}
    selected_analyst_keys = [a for a in ANALYST_ORDER if a in selected_set]
    analyst_execution_plan = build_analyst_execution_plan(selected_analyst_keys)
    analyst_wall_time_tracker = AnalystWallTimeTracker(analyst_execution_plan)

    graph = FinBotAgentsGraph(
        selected_analyst_keys,
        config=config,
        debug=True,
        callbacks=[stats_handler],
    )

    graph.device_memory = device
    directory = _run_directory(config, selections["ticker"], selections["analysis_date"])
    message_buffer = MessageBuffer(writer=RunWriter(directory))
    message_buffer.init_for_analysis(selected_analyst_keys)

    # Track start time for elapsed display
    start_time = time.time()

    layout = create_layout()

    def refresh(spinner_text=None):
        update_display(
            layout, message_buffer, spinner_text, stats_handler=stats_handler, start_time=start_time
        )

    # The alternate screen keeps a layout taller than the window from redrawing
    # by scrolling; the final report prints after this block, on the normal screen.
    with Live(layout, refresh_per_second=4, screen=True):
        # Initial display
        refresh()

        message_buffer.add_message("System", f"Selected ticker: {selections['ticker']}")
        if selections["asset_type"] != "stock":
            message_buffer.add_message("System", f"Detected asset type: {selections['asset_type']}")
        message_buffer.add_message("System", f"Analysis date: {selections['analysis_date']}")
        message_buffer.add_message(
            "System",
            f"Selected analysts: {', '.join(analyst.value for analyst in selections['analysts'])}",
        )
        refresh()

        # The analysts start together.
        for spec in analyst_execution_plan.specs:
            message_buffer.update_agent_status(spec.agent_node, "in_progress")
            analyst_wall_time_tracker.mark_started(spec.key)
        refresh()

        spinner_text = f"Analyzing {selections['ticker']} on {selections['analysis_date']}..."
        refresh(spinner_text)

        final_state = _stream_analysis(
            graph,
            selections,
            trade_date,
            stats_handler,
            message_buffer,
            analyst_wall_time_tracker,
            refresh,
        )

        for agent in message_buffer.agent_status:
            message_buffer.update_agent_status(agent, "completed")

        message_buffer.add_message(
            "System", f"Completed analysis for {selections['analysis_date']}"
        )
        message_buffer.add_message("System", analyst_wall_time_tracker.format_summary())

        for section in message_buffer.report_sections:
            if section in final_state:
                content = final_state[section]
                message_buffer.update_report_section(section, content)

        refresh()

    # Post-analysis prompts (outside Live context for clean interaction)
    console.print("\n[bold cyan]Analysis Complete![/bold cyan]\n")

    # A decision nobody can read is not a position. Say so here rather than
    # leaving the run to look like a normal result.
    if is_review(run_rating(final_state)):
        console.print(
            "[yellow]No rating could be read from the final decision, so this run "
            "is recorded for review rather than as a position. Re-run, or read the "
            "decision text below and judge it yourself.[/yellow]\n"
        )
    console.print(f"[dim]{analyst_wall_time_tracker.format_summary()}[/dim]")

    if device and device.note:
        console.print(device.note)
    offer_reports(
        final_state,
        graph,
        selections["ticker"],
        save=flags.get("save"),
        show=flags.get("show"),
        html=flags.get("html"),
    )


def _stream_analysis(
    graph, selections, trade_date, stats_handler, message_buffer, tracker, refresh
):
    """Keep interrupted checkpoints and record each successful decision once."""
    init_agent_state = graph.create_run_state(
        selections["ticker"], trade_date, selections["asset_type"]
    )
    args = graph.propagator.get_graph_args(callbacks=[stats_handler])
    # The public request date identifies the checkpoint even across market time zones.
    final_state = {}
    try:
        checkpoint_tid = graph.begin_checkpoint(
            selections["ticker"], selections["analysis_date"], selections["asset_type"]
        )
        if checkpoint_tid is not None:
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = (
                checkpoint_tid
            )
            _announce_checkpoint_state(
                graph, message_buffer, selections["ticker"], selections["analysis_date"]
            )

        for messages, chunk in stream_into(
            graph, graph.checkpoint_input(init_agent_state), final_state, **args
        ):
            _update_progress(message_buffer, messages, chunk, tracker)
            refresh()

        final_state["analysis_horizon"] = selections["analysis_horizon"]
        final_state["agent_stats"] = graph.agent_stats.snapshot()
        final_state["statistics_metadata"] = getattr(graph, "statistics_metadata", lambda: {})()

        if graph.device_memory and getattr(graph, "_resuming", False):
            final_state["statistics_metadata"]["resumed"] = True

        # Clean run: log the decision, then drop this run's checkpoint so a
        # later run starts fresh. A mid-stream failure skips both, keeping
        # the checkpoint for resume.
        graph.record_decision(selections["ticker"], trade_date, final_state)
        final_state["analysis_date"] = str(selections["analysis_date"])
        graph.clear_checkpoint_on_success(
            selections["ticker"], selections["analysis_date"], selections["asset_type"]
        )
    finally:
        # Always restore the plain uncheckpointed graph, even on failure.
        graph.end_checkpoint()
    return final_state
