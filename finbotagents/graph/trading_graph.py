import logging
import os
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import finbotagents
from finbotagents.agent_stats import AgentStatsHandler
from finbotagents.agents.context import (
    InstrumentContext,
    build_instrument_context,
    resolve_instrument_identity,
)
from finbotagents.agents.rating import run_rating
from finbotagents.dataflows.config import run_config, run_config_context, set_config
from finbotagents.dataflows.date_window import get_current_date
from finbotagents.dataflows.symbols import safe_ticker_component
from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.horizons import parse_analysis_horizon
from finbotagents.llm_clients import create_tier_client, tier_provider
from finbotagents.market_clock import market_clock
from finbotagents.reporting import default_report_path, write_report_tree

from .checkpointer import (
    clear_checkpoint,
    get_checkpointer,
    run_signature,
    settings_digest as settings_digest,
    thread_id,
)
from .propagation import Propagator
from .runner import debug_printer, execute_analysis
from .setup import GraphSetup
from .state_log import write_state_log

logger = logging.getLogger(__name__)


def _validate_trade_date(trade_date) -> str:
    """The run date as a canonical ``YYYY-MM-DD`` string no later than today."""
    value = str(trade_date)
    try:
        canonical = datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d") == value
    except ValueError:
        canonical = False
    if not canonical:
        raise ValueError(f"trade_date must be a date in YYYY-MM-DD format, got {trade_date!r}")
    if value > get_current_date():
        raise ValueError(f"trade_date cannot be in the future: {value}")
    return value


class FinBotAgentsGraph:
    """Main class that orchestrates the trading agents framework."""

    run_directory: Path | None = None

    def __init__(
        self,
        selected_analysts=("market", "macro", "news", "fundamentals"),
        debug=False,
        config: dict[str, Any] = None,
        callbacks: list | None = None,
        *,
        update_global_config: bool = True,
    ):
        """Initialize the trading agents graph and components.

        Args:
            selected_analysts: List of analyst types to include
            debug: Whether to run in debug mode
            config: Configuration dictionary. If None, uses default config
            callbacks: Optional list of callback handlers (e.g., for tracking LLM/tool stats)
            update_global_config: Keep legacy process-wide configuration for CLI callers.
                Headless service callers disable it and use run-scoped configuration.
        """
        from time import monotonic
        initialization_started = monotonic()
        self.debug = debug
        self.config = config or DEFAULT_CONFIG
        parse_analysis_horizon(self.config.get("analysis_horizon"))
        self.callbacks = callbacks or []
        self.agent_stats = AgentStatsHandler()

        # CLI compatibility remains the default. Headless workers bind their
        # own run_config and must not mutate another caller's global defaults.
        if update_global_config:
            set_config(self.config)

        os.makedirs(self.config["data_cache_dir"], exist_ok=True)
        os.makedirs(self.config["results_dir"], exist_ok=True)

        extra = {"callbacks": self.callbacks} if self.callbacks else {}
        self.deep_thinking_llm = create_tier_client(self.config, "deep", **extra).get_llm()
        self.quick_thinking_llm = create_tier_client(self.config, "quick", **extra).get_llm()

        self.device_memory = None

        self.graph_setup = GraphSetup(
            self.quick_thinking_llm,
            self.deep_thinking_llm,
            max_debate_rounds=self.config["max_debate_rounds"],
        )

        self.propagator = Propagator(
            max_recur_limit=self.config["max_recur_limit"],
        )

        # Graph-shape-affecting run choices, kept for the checkpoint signature.
        self.selected_analysts = tuple(selected_analysts)

        # Set up the graph: keep the workflow for recompilation with a checkpointer.
        self.workflow = self.graph_setup.setup_graph(selected_analysts, memory_node=self._memory_step)
        self.graph = self.workflow.compile()
        self._checkpointer_ctx = None
        self._resuming = False
        self._initialization_seconds = monotonic() - initialization_started
        self._initialization_started = initialization_started
        self._initialization_unused = True

    def resolve_instrument_context(self, ticker: str, asset_type: str = "stock",
                                   trade_date: str | None = None) -> str:
        """Resolve ticker identity once and return the full instrument context.

        Deterministic yfinance lookup (cached, fail-open) injected into a
        context string so every agent anchors to the real company instead of
        hallucinating one from the price chart (#814). Both the propagate()
        path and the CLI call this so the resolved identity reaches the whole
        graph regardless of entry point.
        """
        identity = resolve_instrument_identity(ticker)
        return InstrumentContext(build_instrument_context(ticker, asset_type, identity, trade_date), identity)

    def _run_signature(self, asset_type: str) -> str:
        return run_signature(self.config, self.selected_analysts, asset_type)

    def propagate(self, company_name, trade_date, asset_type: str = "stock"):
        """Run the trading agents graph for a company on a specific date.

        ``asset_type`` selects between the stock pipeline (default) and the
        crypto pipeline (``"crypto"``) shipped in #567 — the CLI auto-detects
        from the ticker; programmatic callers pass it explicitly. When
        ``checkpoint_enabled`` is set in config, the graph is recompiled with
        a per-ticker SqliteSaver so a crashed run can resume from the last
        successful node on a subsequent invocation with the same ticker+date.

        Returns ``(final_state, signal)`` where current ratings are Buy, Hold or Sell.
        Use ``is_review`` for an unreadable or conflicting decision.
        """
        with market_clock(asset_type):
            trade_date = _validate_trade_date(trade_date)

            with run_config(self.config):
                return self._run_graph(company_name, trade_date, asset_type)

    def begin_checkpoint(self, company_name, trade_date, asset_type: str = "stock") -> str | None:
        """Install a temporary graph only after all checkpoint setup succeeds."""
        self._resuming = False
        if not self.config.get("checkpoint_enabled"):
            return None
        tid = thread_id(company_name, str(trade_date), self._run_signature(asset_type))
        with ExitStack() as stack:
            saver = stack.enter_context(get_checkpointer(self.config["data_cache_dir"], company_name))
            previous = saver.get_tuple({"configurable": {"thread_id": tid}})
            compiled = self.workflow.compile(checkpointer=saver)
            stack.callback(setattr, self, "graph", self.graph)
            self._checkpointer_ctx = stack.pop_all()
            self.graph = compiled
            self._resuming = previous is not None
        logger.info("%s %s on %s", "Resuming" if self._resuming else "Starting", company_name, trade_date)
        return tid

    def checkpoint_input(self, init_state):
        """The value to stream/invoke: ``None`` to resume an existing checkpoint,
        else the initial state for a fresh run.

        LangGraph resumes an interrupted thread when invoked with ``None``;
        re-passing the initial state instead appends it through the message
        reducer, duplicating messages in the resumed state (#1249).
        """
        return None if self._resuming else init_state

    def end_checkpoint(self):
        """Restore the plain uncheckpointed graph after a checkpointed run."""
        stack, self._checkpointer_ctx = self._checkpointer_ctx, None
        self._resuming = False
        if stack is not None:
            stack.close()

    @contextmanager
    def checkpoint_scope(self, company_name, trade_date, asset_type: str = "stock"):
        """Context-manager form of begin/end_checkpoint for the propagate path."""
        try:
            yield self.begin_checkpoint(company_name, trade_date, asset_type)
        finally:
            self.end_checkpoint()

    def clear_checkpoint_on_success(self, company_name, trade_date, asset_type: str = "stock"):
        """Drop a completed run's checkpoint so a later run starts fresh (#1249)."""
        if self.config.get("checkpoint_enabled"):
            clear_checkpoint(
                self.config["data_cache_dir"], company_name, str(trade_date),
                self._run_signature(asset_type),
            )

    def run_settings(self) -> dict:
        """What produces this graph's runs, for the saved report and state log.

        An allowlist: endpoints (a backend_url can carry credentials), keys and
        local paths are never recorded.
        """
        cfg = self.config
        return {
            "version": finbotagents.__version__,
            "llm_provider": cfg.get("llm_provider"),
            "deep_think_provider": tier_provider(cfg, "deep") if cfg.get("llm_provider") else None,
            "deep_think_llm": cfg.get("deep_think_llm"),
            "quick_think_provider": tier_provider(cfg, "quick") if cfg.get("llm_provider") else None,
            "quick_think_llm": cfg.get("quick_think_llm"),
            "analysts": list(self.selected_analysts),
            "max_debate_rounds": cfg.get("max_debate_rounds"),
            "output_language": cfg.get("output_language"),
            "data_vendors": dict(cfg.get("data_vendors") or {}),
            "tool_vendors": dict(cfg.get("tool_vendors") or {}),
        }

    def save_reports(self, final_state, ticker, save_path=None, html=True) -> Path:
        """Write the report tree for a completed run, like the CLI does.

        Programmatic callers get the same on-disk reports the CLI produces. Pass
        an explicit ``save_path`` or let it default under ``results_dir``; the
        report is also written as one HTML page unless ``html`` is False.
        """
        if save_path is None:
            save_path = self.default_report_path(ticker)
        return write_report_tree(final_state, ticker, save_path, settings=self.run_settings(), html=html)

    def default_report_path(self, ticker) -> Path:
        """Where a run's reports go unless told otherwise: under results_dir, stamped now."""
        path = default_report_path(Path(self.config["results_dir"]), ticker, datetime.now())
        if self.run_directory is not None:
            # Two CLI runs can finish in the same second.
            return path.with_name(f"{path.name}_{self.run_directory.name}")
        return path

    def create_run_state(self, company_name, trade_date, asset_type: str = "stock"):
        """Build a run's initial state; propagate() and the CLI both start here.

        The central memory step runs alongside the analysts.
        """
        from time import monotonic

        from finbotagents.analyst_metrics import measure_source, standalone_measurements
        started = monotonic()
        source_report = {"sources": {}}
        with market_clock(asset_type), standalone_measurements(source_report):
            trade_date = _validate_trade_date(trade_date)
            instrument_context = measure_source("identity", self.resolve_instrument_context, company_name, asset_type, trade_date)
        identity_measurement = source_report["sources"].get("identity", {})
        identity_measurement["provider"] = "yahoo"
        identity_measurement["status"] = "success" if getattr(instrument_context, "identity", {}) else "empty"
        if not identity_measurement.get("http_durations"):
            identity_measurement.pop("http_requests", None)
            if not identity_measurement.get("cache_hit") and not identity_measurement.get("cache_miss"):
                identity_measurement.pop("cache_hit", None)
                identity_measurement.pop("cache_miss", None)
        identity_seconds = monotonic() - started
        state_started = monotonic()
        initial_state = self.propagator.create_initial_state(
            company_name,
            trade_date,
            asset_type=asset_type,
            instrument_context=str(instrument_context),
            instrument_identity=getattr(instrument_context, 'identity', {}),
            analysis_horizon=parse_analysis_horizon(self.config.get("analysis_horizon")),
        )
        if hasattr(self, "selected_analysts"):
            initial_state["selected_analysts"] = list(self.selected_analysts)
        origin = getattr(self, "_initialization_started", started) if getattr(self, "_initialization_unused", False) else started
        initialization = getattr(self, "_initialization_seconds", None) if getattr(self, "_initialization_unused", False) else None
        self._initialization_unused = False
        self._pre_statistics = {"started": origin, "initialization_seconds": initialization, "identity_seconds": identity_seconds,
                                "state_seconds": monotonic() - state_started,
                                "sources": source_report["sources"]}
        if getattr(self, "device_memory", None):
            initial_state.update(self.device_memory.initial())
        return initial_state

    def statistics_metadata(self):
        from time import monotonic
        pre = dict(getattr(self, "_pre_statistics", {}))
        started = pre.pop("started", None)
        origin = started
        pre["pre_analysis_seconds"] = (self.agent_stats.started - origin) if origin is not None else None
        pre["graph_seconds"] = monotonic() - self.agent_stats.started
        pre["total_seconds"] = (monotonic() - origin) if origin is not None else None
        return pre

    def _memory_step(self, state):
        """Only a configured live CLI client may read evaluated lessons."""
        if self.device_memory is not None:
            return self.device_memory.context(state)
        return {"past_context": "", "memory_records_used": 0, "memory_note": ""}

    def record_decision(self, company_name, trade_date, final_state):
        """Keep the run state and publish only when live memory is enabled."""
        if self.config.get("backtest_run"):
            return
        self._log_state(trade_date, final_state)
        if self.device_memory is not None and final_state.get("final_trade_decision"):
            self.device_memory.publish(final_state, self.config)

    def _run_graph(self, company_name, trade_date, asset_type="stock"):
        state = execute_analysis(
            self, company_name, trade_date, asset_type,
            on_event=debug_printer() if self.debug else None,
        )
        return state, run_rating(state)

    def stream_run(self, graph_input, **args):
        """Stream a run as ``(messages, state)`` pairs.

        ``messages`` are the agents' messages, the analysts' included. ``state``
        is the run's state after a top-level step; for a step inside an analyst's
        graph it is that analyst's report once filed, else None.

        Each analyst works in a graph of its own, and the run's state takes the
        analysts' reports only when the slowest has finished, so their messages
        and reports come from their own finished steps ("tasks") as they happen.
        """
        self.agent_stats.reset()
        from langchain_core.runnables.config import merge_configs

        config = merge_configs(args.get("config"), {"callbacks": [self.agent_stats]})
        args = {**args, "config": config, "stream_mode": ["values", "tasks"]}
        # The graph's own config serves every tool call, as in propagate(), even
        # when the process-wide config has changed since. Each step runs in the
        # run's context, so the caller keeps its own between steps.
        context = run_config_context(self.config)
        stream = context.run(self.graph.stream, graph_input, subgraphs=True, **args)
        try:
            while (step := context.run(next, stream, None)) is not None:
                namespace, mode, chunk = step
                if namespace:
                    result = chunk.get("result") if mode == "tasks" else None
                    if isinstance(result, dict):
                        report = {k: v for k, v in result.items() if k != "messages" and v}
                        if result.get("messages") or report:
                            yield result.get("messages", []), report or None
                elif mode == "values":
                    yield chunk.get("messages", []), chunk
        finally:
            context.run(stream.close)

    def _log_state(self, trade_date, final_state):
        directory = self.run_directory
        if directory is None:
            ticker = safe_ticker_component(final_state["company_of_interest"])
            directory = Path(self.config["results_dir"]) / ticker / "FinBotAgentsStrategy_logs"
        write_state_log(directory, trade_date, final_state, self.run_settings())
