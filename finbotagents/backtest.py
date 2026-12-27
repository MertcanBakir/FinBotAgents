"""Score independent ticker/date cells without reading or publishing live memory."""

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from finbotagents.agents.rating import RATING_REVIEW
from finbotagents.dataflows.config import run_config
from finbotagents.dataflows.date_window import get_current_date
from finbotagents.dataflows.files import locked
from finbotagents.dataflows.symbols import safe_ticker_component
from finbotagents.graph.trading_graph import FinBotAgentsGraph
from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon
from finbotagents.returns import fetch_returns, resolve_benchmark


def iter_grid(start_date: str, end_date: str, every_n_days: int = 1) -> list[str]:
    """Analysis dates from ``start_date``, never past today.

    A future date has no outcome to settle against, and the graph rejects one, so
    the grid stops at the present rather than producing cells that cannot score.
    """
    start, end = _canonical(start_date), _canonical(end_date)
    if every_n_days < 1:
        raise ValueError("every_n_days must be at least 1")
    if end < start:
        raise ValueError(f"the grid ends before it starts: {end_date} is before {start_date}")

    last = min(end, datetime.strptime(get_current_date(), "%Y-%m-%d"))
    dates, cursor = [], start
    while cursor <= last:
        dates.append(cursor.strftime("%Y-%m-%d"))
        cursor += timedelta(days=every_n_days)
    return dates


def _canonical(date: str) -> datetime:
    """Parse a grid bound, rejecting anything the run date would also reject."""
    try:
        parsed = datetime.strptime(str(date), "%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"grid dates must be in YYYY-MM-DD format, got {date!r}") from exc
    if parsed.strftime("%Y-%m-%d") != str(date):
        raise ValueError(f"grid dates must be in YYYY-MM-DD format, got {date!r}")
    return parsed


def _read_cells(path):
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def _write_cells(path, cells):
    with TemporaryDirectory(dir=path.parent) as directory:
        temp = Path(directory) / path.name
        temp.write_text(json.dumps(cells, allow_nan=False), encoding="utf-8")
        temp.replace(path)


@dataclass
class BacktestResult:
    run_id: str
    log_path: Path
    cells_run: int = 0
    skipped: int = 0
    failures: list[tuple[str, str, str]] = field(default_factory=list)
    settlement_failures: list[tuple[str, str]] = field(default_factory=list)


# What each rating claims will happen, so an outcome can be scored against it.
# Hold claims no direction, so nothing about alpha proves it right or wrong.
_DIRECTION = {"Buy": 1, "Hold": 0, "Sell": -1}


@dataclass
class RatingScore:
    count: int
    hit_rate: float | None
    mean_alpha: float


@dataclass
class BacktestSummary:
    resolved: int
    pending: int
    by_rating: dict[str, RatingScore]
    unscored: int = 0
    holding: str = ""

    def render(self) -> str:
        lines = [
            f"Resolved cells: {self.resolved} · pending: {self.pending}"
            + (f" · unscored: {self.unscored}" if self.unscored else "")
        ]
        for rating, score in self.by_rating.items():
            called = (
                f"called the direction {score.hit_rate:.0%}"
                if score.hit_rate is not None
                else "no direction claimed"
            )
            lines.append(
                f"- {rating}: n={score.count}, {called}, "
                f"mean alpha {score.mean_alpha:+.2%} vs the benchmark"
            )
        lines.append("")
        if self.pending:
            lines.append("Pending cells are not scored above; re-run to settle them.")
        lines.append(
            f"Alpha is measured over {self.holding} from the first close after each analysis date. "
            "One model sampling per cell, and text feeds are not archived, so "
            "these figures are indicative rather than repeatable."
        )
        return "\n".join(lines)


def _new_run(runs: Path) -> str:
    """A new run's id, stamped now, and its directory, claimed so no other sweep shares it."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    runs.mkdir(parents=True, exist_ok=True)
    for n in itertools.count(1):
        run_id = stamp if n == 1 else f"{stamp}_{n}"
        try:
            (runs / run_id).mkdir()
            return run_id
        except FileExistsError:
            continue


def run_backtest(
    tickers: list[str],
    dates: list[str],
    config: dict,
    asset_type: str = "stock",
    selected_analysts=("market", "macro", "news", "fundamentals"),
    run_id: str | None = None,
    progress: Callable[[int, int, str, str], None] | None = None,
) -> BacktestResult:
    """Persist only independent scores. Resume pending cells without another model call."""
    horizon = parse_analysis_horizon(config.get("analysis_horizon"))
    runs = Path(config["results_dir"]) / "backtest" / horizon
    if run_id:
        # run_id becomes a path segment, so it is validated like a ticker: an
        # absolute or dotted value would otherwise place the run outside results_dir.
        run_id = safe_ticker_component(run_id)
        (runs / run_id).mkdir(parents=True, exist_ok=True)
    else:
        run_id = _new_run(runs)
    run_dir = runs / run_id
    config = {**config, "backtest_run": run_id, "results_dir": str(run_dir)}
    result = BacktestResult(run_id=run_id, log_path=run_dir / "scores.json")
    with locked(result.log_path, wait=False) as acquired:
        if not acquired:
            raise RuntimeError("Backtest already running")
        entries = _read_cells(result.log_path)
        done = {(e["ticker"], e["date"]) for e in entries}
        cells = list(dict.fromkeys(itertools.product(tickers, dates)))
        todo = [cell for cell in cells if cell not in done]
        result.skipped = len(cells) - len(todo)
        if todo:
            graph = FinBotAgentsGraph(selected_analysts, config=config)
            for index, (ticker, day) in enumerate(todo, 1):
                if progress:
                    progress(index, len(todo), ticker, day)
                try:
                    _, rating = graph.propagate(ticker, day, asset_type)
                except Exception as exc:
                    result.failures.append((ticker, day, str(exc)))
                    continue
                entries.append(
                    {
                        "ticker": ticker,
                        "date": day,
                        "rating": rating,
                        "benchmark": resolve_benchmark(ticker, config),
                        "days": HORIZON_CONFIG[horizon]["target_days"],
                        "alpha": None,
                    }
                )
                _write_cells(result.log_path, entries)
                result.cells_run += 1

        with run_config(config):
            for entry in entries:
                if entry["alpha"] is not None or entry["rating"] == RATING_REVIEW:
                    continue
                try:
                    _, alpha, _, _ = fetch_returns(
                        entry["ticker"], entry["date"], entry["days"], entry["benchmark"]
                    )
                except Exception as exc:
                    result.settlement_failures.append((entry["ticker"], f"{entry['date']}: {exc}"))
                    continue
                if alpha is not None:
                    entry["alpha"] = alpha
                    _write_cells(result.log_path, entries)
    return result


def summarize(source: BacktestResult | str | Path) -> BacktestSummary:
    """Read backtest scores without loading report text or model context."""
    path = source.log_path if isinstance(source, BacktestResult) else Path(source)
    if not isinstance(source, BacktestResult) and not path.is_file():
        raise FileNotFoundError(path)
    entries = _read_cells(path)
    resolved = [
        (e, e["alpha"]) for e in entries if e["alpha"] is not None and e["rating"] in _DIRECTION
    ]
    by_rating: dict[str, RatingScore] = {}
    for rating in dict.fromkeys(e["rating"] for e, _ in resolved):
        alphas = [a for e, a in resolved if e["rating"] == rating]
        direction = _DIRECTION.get(rating, 0)
        by_rating[rating] = RatingScore(
            count=len(alphas),
            hit_rate=(sum(a * direction > 0 for a in alphas) / len(alphas)) if direction else None,
            mean_alpha=sum(alphas) / len(alphas),
        )
    unscored = sum(e["rating"] not in _DIRECTION for e in entries)
    windows = {f"{e['days']} trading days" for e, _ in resolved}
    return BacktestSummary(
        resolved=len(resolved),
        pending=len(entries) - len(resolved) - unscored,
        by_rating=by_rating,
        unscored=unscored,
        holding=", ".join(sorted(windows)) or "the configured window",
    )
