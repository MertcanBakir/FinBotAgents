"""Reusable report-tree writer shared by the CLI and the programmatic API.

Writes a run's per-section markdown plus a consolidated ``complete_report.md``
under ``save_path``. The
CLI and ``FinBotAgentsGraph.save_reports`` both call this, so a headless / API
run produces the same on-disk report tree a CLI run does.
"""

import json
from datetime import datetime
from pathlib import Path

from finbotagents.agents.rating import run_rating
from finbotagents.dataflows.symbols import safe_ticker_component
from finbotagents.horizons import HORIZON_CONFIG
from finbotagents.statistics_report import render_markdown


def default_report_path(results_dir: Path, ticker: str, created_at: datetime) -> Path:
    """Build the default export location for CLI and programmatic callers."""
    stamp = created_at.strftime("%Y%m%d_%H%M%S")
    return results_dir / "reports" / f"{safe_ticker_component(ticker)}_{stamp}"


def analyst_names(keys) -> list[str]:
    """Public names of the selected analysts."""
    return list(keys or [])


def report_vendors(state, settings):
    vendors = {**(settings.get("data_vendors") or {}), **(settings.get("tool_vendors") or {})}
    if state.get("market_data_vendor"):
        vendors.pop("core_stock_apis", None)
        vendors["market"] = state["market_data_vendor"]
    return vendors


def report_models(settings):
    return {
        tier: (settings.get(f"{tier}_think_provider") or settings.get("llm_provider", "?"),
               settings.get(f"{tier}_think_llm", "?"))
        for tier in ("deep", "quick")
    }


def _header(ticker: str, final_state: dict, settings: dict | None) -> str:
    """The report's title, analysis date, models, analysts and vendors."""
    lines = [f"# Trading Analysis Report: {ticker}", ""]
    if final_state.get("trade_date"):
        day = final_state.get("analysis_date") or final_state["trade_date"]
        lines.append(f"- Analysis date: {day}")
        if day != final_state["trade_date"]:
            lines.append(f"- Market date: {final_state['trade_date']}")
    if final_state.get("final_trade_decision"):
        lines.append(f"- Rating: {run_rating(final_state)}")
    lines.append(f"- Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    if settings:
        s = settings.get
        tiers = report_models(settings)
        deep_provider, deep_model = tiers["deep"]
        quick_provider, quick_model = tiers["quick"]
        if deep_provider == quick_provider:
            models = f"{deep_provider}, deep {deep_model}, quick {quick_model}"
        else:   # each tier on its own provider (#1440)
            models = (f"deep {deep_provider} {deep_model}, "
                      f"quick {quick_provider} {quick_model}")
        lines.append(f"- Models: {models}")
        lines.append(f"- Analysts: {', '.join(analyst_names(s('analysts')))}; "
                     f"research debate rounds {s('max_debate_rounds', '?')}")
        vendors = report_vendors(final_state, settings)
        if vendors:
            lines.append("- Data vendors: " + ", ".join(f"{k} {v}" for k, v in vendors.items()))
    if final_state.get("memory_note"):
        lines.append(f"- Central memory: {final_state['memory_note']}")
    return "\n".join(lines) + "\n\n"


# The report's sections in order: (heading, folder, [(agent, file, state path)]).
_SECTIONS = (
    ("I. Analyst Team Reports", "1_analysts", (
        ("Market Analyst", "market.md", ("market_report",)),
        ("Macro Analyst", "macro.md", ("macro_report",)),
        ("News Analyst", "news.md", ("news_report",)),
        ("Fundamentals Analyst", "fundamentals.md", ("fundamentals_report",)),
    )),
    ("II. Research Team Decision", "2_research", (
        ("Bull Researcher", "bull.md", ("investment_debate_state", "bull_history")),
        ("Bear Researcher", "bear.md", ("investment_debate_state", "bear_history")),
        ("Research Manager", "manager.md", ("investment_plan",)),
    )),
    ("III. Trading Team Plan", "3_trading", (
        ("Trader", "trader.md", ("trader_investment_plan",)),
    )),
    ("IV. Final Decision", "4_decision", (
        ("Final Decision", "decision.md", ("final_trade_decision",)),
    )),
)


def _report_parts(final_state: dict, language="en") -> list[tuple[str, str, list[tuple[str, str, str]]]]:
    """The sections with something to say: (heading, folder, [(agent, file, text)])."""
    parts = []
    for heading, folder, agents in _SECTIONS:
        written = []
        for agent, filename, path in agents:
            value = final_state
            for key in path:
                value = (value or {}).get(key)
            if value:
                written.append((agent, filename, value))
        if written:
            parts.append((heading, folder, written))
    if rows := final_state.get("agent_stats"):
        title = "Agent Çalışma İstatistikleri" if language == "tr" else "Agent Execution Statistics"
        parts.append((f"V. {title}", "5_statistics", [(title, "statistics.md", render_markdown(rows, final_state.get("statistics_metadata") or {}, language))]))
    return parts


def write_report_tree(final_state: dict, ticker: str, save_path, settings: dict | None = None,
                      html: bool = True) -> Path:
    """Save a completed run's reports to ``save_path``; return the complete-report path.

    ``settings`` (``FinBotAgentsGraph.run_settings()``) adds what produced the run
    to the report's header. ``html`` also writes ``complete_report.html``, one
    self-contained page of the same report (#1419).
    Reusing a directory replaces the generated report files, removing sections
    absent from this run and disabled HTML. Other files and directories are kept.
    """
    save_path = Path(save_path)
    save_path.mkdir(parents=True, exist_ok=True)
    day = final_state.get("trade_date")
    horizon = final_state.get("analysis_horizon")
    # Preserve the public report root while keeping manager artifacts distinct.
    # Unknown legacy states use the old location and never create path components
    # from unvalidated date/horizon input.
    from datetime import date
    try:
        valid_day = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
    except ValueError:
        valid_day = False
    manager_dir = (save_path / safe_ticker_component(ticker) / day / horizon / "research_manager"
                   if valid_day and horizon in HORIZON_CONFIG else save_path / "research_manager")
    manager_context = final_state.get("research_manager_context") or {}
    plan = final_state.get("research_plan")
    owned = ("analyst_context.md", "debate_context.md", "research_plan.json", "context_stats.json")
    for filename in owned:
        (manager_dir / filename).unlink(missing_ok=True)
    if manager_context and plan:
        from finbotagents.agents.schemas import ResearchPlan
        validated_plan = ResearchPlan.model_validate(plan).model_dump(mode="json")
        stats = {"ticker": ticker, "date": final_state.get("trade_date"), "horizon": final_state.get("analysis_horizon"),
                 "selected_analysts": final_state.get("selected_analysts"),
                 "statuses": manager_context.get("statuses") or {
                     name: next((line.removeprefix("Status: ") for line in manager_context["analyst_context"].split("### " + name.title(), 1)[-1].splitlines() if line.startswith("Status: ")), "unknown")
                     for name in ("market", "fundamentals", "macro", "news")},
                 "section_chars": manager_context["section_chars"], "analyst_chars": len(manager_context["analyst_context"]),
                 "debate_chars": len(manager_context["debate_context"]), "memory_chars": manager_context["memory_chars"],
                 "context_content_chars": manager_context.get("context_content_chars", manager_context["context_chars"]),
                 "context_chars": manager_context["context_chars"], "prompt_chars": manager_context.get("prompt_chars")}
        contents = {
            "analyst_context.md": manager_context["analyst_context"],
            "debate_context.md": manager_context["debate_context"],
            "research_plan.json": json.dumps(validated_plan, ensure_ascii=False, indent=2, allow_nan=False),
            "context_stats.json": json.dumps(stats, ensure_ascii=False, indent=2, allow_nan=False),
        }
        manager_dir.mkdir(parents=True, exist_ok=True)
        try:
            for filename, content in contents.items():
                (manager_dir / filename).write_text(content, encoding="utf-8")
        except OSError:
            for filename in owned:
                (manager_dir / filename).unlink(missing_ok=True)
            raise
    language = "tr" if (settings or {}).get("output_language") == "Turkish" else "en"
    trader_path = save_path / "3_trading" / "trader_proposal.json"
    trader_path.unlink(missing_ok=True)
    if proposal := final_state.get("trader_proposal"):
        from finbotagents.agents.schemas import TradePlan
        payload = TradePlan.model_validate(proposal).model_dump_json(indent=2)
        trader_path.parent.mkdir(exist_ok=True)
        trader_path.write_text(payload, encoding="utf-8")
    parts = _report_parts(final_state, language)
    stats_path = save_path / "5_statistics" / "agent_stats.json"
    if final_state.get("agent_stats"):
        stats_path.parent.mkdir(exist_ok=True)
        metadata = {key: value for key, value in (final_state.get("statistics_metadata") or {}).items()
                    if key != "portfolio_seconds"}
        stats_path.write_text(json.dumps({"agents": final_state["agent_stats"], "pre_analysis": metadata}, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    else:
        stats_path.unlink(missing_ok=True)
    sections = []
    for heading, folder, written in parts:
        (save_path / folder).mkdir(exist_ok=True)
        for _agent, filename, text in written:
            (save_path / folder / filename).write_text(text, encoding="utf-8")
        content = "\n\n".join(text if folder == "5_statistics" else f"### {agent}\n{text}" for agent, _filename, text in written)
        sections.append(f"## {heading}\n\n{content}")

    (save_path / "complete_report.md").write_text(
        _header(ticker, final_state, settings) + "\n\n".join(sections), encoding="utf-8"
    )
    if html:
        from finbotagents.report_html import render_report

        (save_path / "complete_report.html").write_text(
            render_report(ticker, final_state, settings, parts), encoding="utf-8"
        )
    else:
        (save_path / "complete_report.html").unlink(missing_ok=True)

    # Reconcile only the filenames owned by this writer; never clear the tree,
    # since callers may keep notes or other artifacts alongside the reports.
    current_files = {
        (folder, filename)
        for _heading, folder, written in parts
        for _agent, filename, _text in written
    }
    for _heading, folder, agents in _SECTIONS:
        for _agent, filename, _path in agents:
            if (folder, filename) not in current_files:
                (save_path / folder / filename).unlink(missing_ok=True)
    if not final_state.get("agent_stats"):
        (save_path / "5_statistics" / "statistics.md").unlink(missing_ok=True)
    return save_path / "complete_report.md"
