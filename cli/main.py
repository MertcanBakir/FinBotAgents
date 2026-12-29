import sys
from enum import StrEnum
from typing import Annotated

import typer
from rich.markup import escape

from cli.display import console
from cli.models import AnalystType, AssetType
from cli.prompts import filter_analysts_for_asset_type, parse_analysts
from cli.run import run_analysis
from finbotagents.backtest import BacktestError, iter_grid, run_backtest, summarize
from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.horizons import parse_analysis_horizon
from finbotagents.llm_clients.api_key_env import MissingProviderKey
from finbotagents.llm_clients.openai_client import SIGNED_IN_PROVIDERS
from finbotagents.market_clock import application_day, market_clock, today
from finbotagents.service.errors import classify_error

# prompt_toolkit's win32 output module is importable only on Windows (it asserts
# the platform at import time), so gate on the platform rather than catching the
# failure — that way a genuinely broken prompt_toolkit on Windows still surfaces
# instead of silently disabling the handler below. Off Windows this stays an
# empty tuple, which `except` accepts and never matches (#1138).
if sys.platform == "win32":  # pragma: no cover - platform dependent
    from prompt_toolkit.output.win32 import NoConsoleScreenBufferError

    _NO_CONSOLE_ERRORS: tuple[type[BaseException], ...] = (NoConsoleScreenBufferError,)
else:
    _NO_CONSOLE_ERRORS = ()

app = typer.Typer(
    name="FinBotAgents",
    help="FinBotAgents CLI for financial analysis",
    add_completion=True,  # Enable shell completion
)


memory_app = typer.Typer(help="Manage single-device central memory.")
app.add_typer(memory_app, name="memory")


@memory_app.command("generate-key")
def generate_memory_key():
    """Generate a private device key. Only configure its digest on the server."""
    from finbotagents.memory.device import fingerprint, generate_key

    key = generate_key()
    typer.echo(f"FINBOTAGENTS_MEMORY_API_KEY={key}")
    typer.echo(f"cli_memory_key_hash={fingerprint(key)}")


def _memory_status(sync=False):
    from finbotagents.memory.device import DeviceMemory, MemoryAPIError

    device = DeviceMemory()
    if not device.enabled:
        typer.echo("Set FINBOTAGENTS_MEMORY_API_URL (HTTPS) and FINBOTAGENTS_MEMORY_API_KEY.")
        raise typer.Exit(1)
    try:
        owner, _ = device.fetch()
        if sync:
            typer.echo(f"Synced {device.sync(owner)} report(s).")
            for reason, count in device.failures.items():
                typer.echo(f"{reason} ({count})")
        status = device.status(owner)
    except MemoryAPIError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    except Exception:
        typer.echo("Memory connection, owner verification or local queue check failed.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Connected. Pending local reports: {status.pending}")
    if status.invalid:
        typer.echo(f"Unreadable or invalid queued reports: {status.invalid}")
    if status.unrelated:
        typer.echo(f"Other endpoints, accounts or credentials: {status.unrelated}")
    if sync and (status.pending or status.invalid or device.failures):
        raise typer.Exit(1)


@memory_app.command("status")
def memory_status():
    """Verify connectivity and show the number of pending local reports."""
    _memory_status()


@memory_app.command("sync")
def memory_sync():
    """Resend pending reports for the verified account."""
    _memory_status(sync=True)


@app.callback(invoke_without_command=True)
def analyze(
    ctx: typer.Context,
    no_memory: bool = typer.Option(False, '--no-memory', help='Skip all central memory operations.'),
    checkpoint: bool | None = typer.Option(
        None,
        "--checkpoint/--no-checkpoint",
        help="Enable/disable checkpoint-resume (save state after each node so a "
        "crashed run can resume). Omit to honor FINBOTAGENTS_CHECKPOINT_ENABLED.",
    ),
    clear_checkpoints: bool = typer.Option(
        False,
        "--clear-checkpoints",
        help="Delete all saved checkpoints before running (force fresh start).",
    ),
    ticker: str = typer.Option(None, "--ticker", help="Ticker to analyze, e.g. NVDA or 0700.HK; skips the prompt"),
    date: str = typer.Option(None, "--date", help="Analysis date, YYYY-MM-DD; skips the prompt"),
    horizon: str = typer.Option(None, "--horizon", help="Analysis horizon: short_1m, medium_3m, or long_12m"),
    analysts: str = typer.Option(
        None, "--analysts", help="Comma-separated analysts, e.g. market,news; skips the prompt"
    ),
    save: bool | None = typer.Option(
        None, "--save/--no-save", help="Save the final report without prompting. --no-save still allows working logs."
    ),
    show: bool | None = typer.Option(
        None, "--show/--no-show", help="Show the full report at the end without asking"
    ),
    html: bool | None = typer.Option(
        None, "--html/--no-html",
        help="Save the report as one HTML page too, complete_report.html, without asking (default: yes)",
    ),
):
    """Run an analysis. This is what a bare `finbotagents` does.

    Flags answer their questions; with provider, models, depth and language also
    set through FINBOTAGENTS_* variables, the run asks nothing.
    """
    if ctx.invoked_subcommand is not None:
        return
    if clear_checkpoints:
        from finbotagents.graph.checkpointer import clear_all_checkpoints
        n = clear_all_checkpoints(DEFAULT_CONFIG["data_cache_dir"])
        console.print(f"[yellow]Cleared {n} checkpoint(s).[/yellow]")
    try:
        flags = {"ticker": ticker, "date": date, "horizon": horizon, "analysts": analysts, "save": save, "show": show, "html": html}
        if no_memory:
            flags["no_memory"] = True
        run_analysis(checkpoint=checkpoint, flags=flags)
    except (typer.Exit, typer.Abort, typer.BadParameter):
        raise
    except _NO_CONSOLE_ERRORS:
        # A terminal with no console buffer cannot host the interactive prompts.
        # Emit one actionable line on stderr instead of a prompt_toolkit
        # traceback; plain text, since rich may not render here either (#1138).
        typer.echo(
            "Error: no Windows console available. The interactive CLI needs a real "
            "console buffer — run it from Windows Terminal, PowerShell, or cmd.exe "
            "rather than a piped or embedded terminal.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    except Exception as exc:
        _analysis_failure(exc)


def _analysis_failure(exc):
    if isinstance(exc, BacktestError):
        message = str(exc)
    elif isinstance(exc, MissingProviderKey):
        message = "Missing provider API key. Check your configuration."
    else:
        message = classify_error(exc).code
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1) from None


def _collect_key_findings(ticker, date, horizon, analysts):
    from datetime import date as calendar_date

    from cli.prompts import detect_asset_type
    from finbotagents.agents.analyst_support.collection import fetch_evidence
    from finbotagents.agents.analyst_support.fundamentals.evidence import (
        collect_fundamentals_evidence,
    )
    from finbotagents.agents.analyst_support.fundamentals.findings import (
        build_fundamentals_findings,
    )
    from finbotagents.agents.analyst_support.macro.findings import (
        build_macro_findings,
        calculate_macro,
        collect_macro_evidence,
    )
    from finbotagents.agents.analyst_support.market.findings import run_market_findings
    from finbotagents.agents.analyst_support.news.findings import (
        build_news_findings,
        collect_news_evidence,
    )
    from finbotagents.agents.context import build_instrument_context, resolve_instrument_identity
    from finbotagents.agents.tools import get_global_news, get_insider_transactions, get_news
    from finbotagents.dataflows.symbols import normalize_symbol
    from finbotagents.dataflows.vendors.stocktwits import fetch_stocktwits_messages
    from finbotagents.horizons import HORIZON_CONFIG

    try:
        if calendar_date.fromisoformat(date).isoformat() != date:
            raise ValueError("Date must use YYYY-MM-DD")
        symbol = normalize_symbol(ticker)
        if not symbol:
            raise ValueError("Ticker is required")
        selected = [item.strip().lower() for item in analysts.split(",")]
        if not selected or any(item not in {"market", "fundamentals", "macro", "news"} for item in selected) or len(set(selected)) != len(selected):
            raise ValueError("Available analysts: market, fundamentals, macro, news")
        horizons = list(HORIZON_CONFIG) if horizon == "all" else [parse_analysis_horizon(horizon)]
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    with market_clock(detect_asset_type(symbol).value, requested=calendar_date.fromisoformat(date)):
        if date > application_day().isoformat():
            typer.echo("Analysis date is in the future", err=True)
            raise typer.Exit(code=2)
        if date == application_day().isoformat():
            date = today().isoformat()
        results = {}
        preview_state = {"company_of_interest": symbol, "trade_date": date, "asset_type": detect_asset_type(symbol).value}
        for name in selected:
            base = {"company_of_interest": symbol, "trade_date": date}
            if name == "market":
                results[name] = {period: run_market_findings({**base, "analysis_horizon": period}) for period in horizons}
            elif name == "macro":
                evidence = collect_macro_evidence(base, horizons)
                results[name] = {period: build_macro_findings(
                    {**base, "analysis_horizon": period}, calculate_macro(evidence, date, period)
                ) for period in horizons}
            elif name == "news":
                identity = resolve_instrument_identity(symbol)
                asset_type = preview_state["asset_type"]
                preview_state["instrument_identity"] = identity
                base.update(asset_type=asset_type, instrument_identity=identity,
                            instrument_context=build_instrument_context(symbol, asset_type, identity, date))
                evidence = collect_news_evidence(base, fetch_evidence, get_news, get_global_news,
                                                 get_insider_transactions, fetch_stocktwits_messages,
                                                 include_social=any(HORIZON_CONFIG[p]['news_social'] for p in horizons),
                                                 horizons=horizons)
                results[name] = {period: build_news_findings({**base, 'analysis_horizon': period}, evidence)
                                 for period in horizons}
            else:
                evidence = collect_fundamentals_evidence(base)
                results[name] = {period: build_fundamentals_findings({**base, "analysis_horizon": period}, evidence)
                                 for period in horizons}
        return symbol, horizons, selected, results, preview_state


@app.command("key-findings")
def key_findings_command(
    ticker: str = typer.Option(..., "--ticker"),
    date: str = typer.Option(..., "--date"),
    horizon: str = typer.Option(..., "--horizon"),
    analysts: str = typer.Option("market", "--analysts"),
):
    """Generate analyst key findings locally without an LLM."""
    import json
    _, _, _, results, _ = _collect_key_findings(ticker, date, horizon, analysts)
    typer.echo(json.dumps(results, ensure_ascii=False, indent=2, allow_nan=False))
    if any(result["status"] == "unavailable" for periods in results.values() for result in periods.values()):
        raise typer.Exit(code=1)


@app.command("research-context")
def research_context_command(
    ticker: str = typer.Option(..., "--ticker"),
    date: str = typer.Option(..., "--date"),
    horizon: str = typer.Option(..., "--horizon"),
    analysts: str = typer.Option("market,fundamentals,macro,news", "--analysts"),
):
    """Preview the analyst context without running researchers or an LLM."""
    from finbotagents.agents.managers.research_context import build_research_context
    from finbotagents.horizons import HORIZON_CONFIG
    symbol, horizons, selected, results, preview_state = _collect_key_findings(ticker, date, horizon, analysts)
    for period in horizons:
        state = {**preview_state, "selected_analysts": selected, "analysis_horizon": period, **{f"{name}_key_findings": results[name][period] for name in selected}}
        context, sections = build_research_context(state)
        typer.echo(f"Ticker: {symbol} | Date: {date} | Horizon: {period} ({HORIZON_CONFIG[period]['target_days']} trading days) | Analysts: {', '.join(selected)}")
        typer.echo("Preview excludes debate and memory.\n" + context)
        typer.echo("Characters: " + ", ".join(f"{name}={len(text)}" for name, text in sections.items()) + f", total={len(context)}\n")


@app.command()
def backtest(
    tickers: str = typer.Argument(..., help="Comma-separated tickers, e.g. NVDA,AAPL"),
    start: str = typer.Option(..., "--start", help="First analysis date, YYYY-MM-DD"),
    end: str = typer.Option(..., "--end", help="Last analysis date, YYYY-MM-DD"),
    horizon: str = typer.Option(..., "--horizon", help="Analysis horizon: short_1m, medium_3m, or long_12m"),
    every: int = typer.Option(7, "--every", help="Days between analysis dates"),
    analysts: str = typer.Option(
        None, "--analysts", help="Comma-separated analysts to run: market, macro, news, fundamentals; omit for all the asset type allows"
    ),
    asset_type: str = typer.Option("stock", "--asset-type", help="stock or crypto"),
    run_id: str = typer.Option(
        None, "--run-id", help="Continue an earlier sweep: reuse scores and retry pending outcomes"
    ),
):
    """Score past decisions over a grid of tickers and dates."""

    try:
        analysis_horizon = parse_analysis_horizon(horizon)
        kind = AssetType(asset_type.strip().lower())
        with market_clock(kind.value):
            dates = iter_grid(start, end, every)
        # The analysts are named and checked as for an analysis; without a
        # choice, every analyst the asset type allows runs.
        chosen = (parse_analysts(analysts, kind) if analysts
                  else filter_analysts_for_asset_type(list(AnalystType), kind))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    names = [t.strip() for t in tickers.split(",") if t.strip()]
    if not names:
        console.print("[red]No ticker to analyze; pass them comma-separated, e.g. NVDA,AAPL[/red]")
        raise typer.Exit(code=1)

    def show_progress(done, total, ticker, date):
        console.print(f"[dim][{done}/{total}] {ticker} {date}[/dim]")

    kwargs = {"asset_type": kind.value, "run_id": run_id, "progress": show_progress,
              "selected_analysts": [a.value for a in chosen]}

    try:
        result = run_backtest(names, dates, {**DEFAULT_CONFIG, "analysis_horizon": analysis_horizon}, **kwargs)
        summary = summarize(result)
    except Exception as exc:
        _analysis_failure(exc)
    console.print(summary.render())
    console.print(f"\nRan {result.cells_run} cells, skipped {result.skipped}. Scores: {result.log_path}")
    console.print(f"Continue or settle this sweep: --horizon {analysis_horizon} --run-id {result.run_id}")
    for ticker, date, reason in result.failures:
        console.print(f"[yellow]failed:[/yellow] {ticker} {date}: {reason}")
    for ticker, reason in result.settlement_failures:
        console.print(f"[yellow]unsettled:[/yellow] {ticker}: {reason}")


# The plans `login` and `logout` take: the providers signed in to, not keyed.
Plan = StrEnum("Plan", {name: name for name in SIGNED_IN_PROVIDERS})


@app.command()
def login(plan: Annotated[Plan, typer.Argument(help="The plan to sign in with")]):
    """Sign in with your ChatGPT Plus or Pro plan, for the chatgpt provider."""
    from finbotagents.llm_clients import chatgpt_auth

    try:
        # One unwrapped line, so the sign-in address can be copied whole.
        email = chatgpt_auth.sign_in(
            say=lambda line: console.print(line, soft_wrap=True, markup=False, highlight=False))
    except chatgpt_auth.ChatGPTAuthError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"[green]Signed in to ChatGPT as {escape(email)}.[/green]")


@app.command()
def logout(plan: Annotated[Plan, typer.Argument(help="The plan to sign out of")]):
    """Sign out of your ChatGPT plan: revoke this machine's access and forget it."""
    from finbotagents.llm_clients import chatgpt_auth

    outcome = chatgpt_auth.sign_out()
    if outcome == "revoked":
        console.print("Signed out of ChatGPT.")
    elif outcome == "forgotten":
        console.print("[yellow]Signed out here, but OpenAI could not be reached to revoke the sign-in; "
                      "it stays valid at OpenAI until it expires.[/yellow]")
    else:
        console.print("Not signed in to ChatGPT.")


if __name__ == "__main__":
    app()
