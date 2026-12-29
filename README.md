# FinBotAgents — v1.3.6

![FinBotAgents](assets/finbotagents.png)

FinBotAgents is the financial analysis backend for Lucrari. It combines market,
fundamental, news and macroeconomic evidence in a multi-agent workflow and
produces a structured research report. The same analysis graph supports a local
CLI, a headless service and an authenticated API with an asynchronous worker.

## How analysis works

1. Selected **market, macro, news and fundamentals analysts** gather and
   interpret evidence. Independent analyst work runs in parallel.
2. **Bull and bear researchers** form independent theses, respond to opposing
   claims and update their views. A research manager synthesizes the discussion.
3. The **trader** turns the research plan into a transaction proposal.
4. A deterministic renderer combines the research view and trader proposal into the final decision.

An analysis specifies a date and a horizon: `short_1m`, `medium_3m` or
`long_12m`. Research depth is configurable from one to five rounds. The final
rating is `Buy`, `Hold` or `Sell`. The rating is `REVIEW`
when a reliable rating cannot be determined. The trader's action is a separate
field: `Buy`, `Hold`, `Sell` or `None` when no action is available.

Market analysis calculates technical indicators and price zones from verified
price rows. Other analysts use financial statements, news and macroeconomic
sources. Defaults include Yahoo Finance, SEC EDGAR and FRED; source availability,
coverage and freshness vary. Quick and deep LLM tiers can be configured
separately. Live CLI runs can share [central memory](docs/central-memory.md)
with the hosted worker. Use `--no-memory` to skip it. Historical runs and
backtests stay isolated. Standalone `finbotagents-analyze` runs without memory.
Backtests keep resumable scores in `backtest/<horizon>/<run_id>/scores.json`
under the results directory. Scoring uses 21, 63 or 252 trading sessions for the
selected horizon. Only evaluated central records can supply research context.

Use `--run-id` with the original horizon, asset type, analysts, models and
benchmark to extend a backtest with more tickers or dates. The adjacent
`run.json` stores the selection and a settings digest. Keep it with
`scores.json`. Older scores can still be summarized with
`finbotagents.backtest.summarize(path)`. Start a fresh sweep if the settings
cannot be verified. Invalid scores and incompatible runs are left untouched.

CLI, hosted analysis, exports and backtests use the same research rating.
Conflicting structured and labelled research decisions require `REVIEW`.
The Trader can independently choose a different action. Failed backtest cells
show stable error codes so provider response bodies stay out of the terminal.

## Get started locally

Requirements: Python 3.11 or newer and access to a supported model provider.

```sh
git clone https://github.com/MertcanBakir/FinBotAgents.git
cd FinBotAgents
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,backend]'
cp .env.example .env
```

Supported providers are OpenAI, ChatGPT (personal sign-in), Anthropic, Google,
xAI, DeepSeek and OpenRouter. When switching providers, update the provider,
model IDs and endpoint overrides for both tiers. Remove unsupported entries
from hosted `allowed_models` before deploying.

Configure your provider and any required data-source credentials privately using
[`.env.example`](.env.example), then start an interactive analysis:

```sh
finbotagents
```

Flags can supply analysis inputs while remaining settings are selected
interactively:

```sh
finbotagents --ticker NVDA --date 2026-01-09 --horizon medium_3m \
  --analysts market,macro,news,fundamentals --save --no-show
```

Use `finbotagents --help` and `finbotagents backtest --help` for the available
options. The CLI can save reports as
Markdown and HTML. Local data defaults to `~/.finbotagents`; application
settings use the `FINBOTAGENTS_` prefix. Running an analysis contacts providers
and may incur charges.

Each CLI invocation gets a private working directory under
`<results_dir>/<ticker>/<date>/<horizon>/run-*/` for its message log and
intermediate Markdown sections. These files can contain financial text.
`--no-save` skips the final export only. Use `--no-memory` and `--no-checkpoint`
to control those features independently. A requested export that fails exits
with a nonzero status even if the analysis completed.

For local ChatGPT plan access, use `finbotagents login chatgpt` and
`finbotagents logout`. Other providers use their configured credentials. Never
commit credentials, private settings, generated reports or user data.

## Test key findings locally

Generate Market, Fundamentals, Macro or News Analyst key findings without running the analysis graph or an LLM:

```sh
finbotagents key-findings --ticker NVDA --date 2026-11-03 --horizon medium_3m --analysts market
finbotagents key-findings --ticker NVDA --date 2026-11-03 --horizon all --analysts market
finbotagents key-findings --ticker NVDA --date 2026-11-03 --horizon all --analysts market,fundamentals,macro
finbotagents key-findings --ticker NVDA --date 2026-11-03 --horizon all --analysts news
```

The command prints JSON grouped by analyst and horizon. Redirect stdout to save it,
for example append `> findings.json`. `all` calculates each horizon separately;
fundamentals and macro reuse collected data for all horizons. Macro findings use point-in-time FRED observations without fetching global news. Providers are contacted and the
normal Yahoo/Tiingo configuration applies. A completely unavailable result returns
exit code 1 and remains visible in the JSON; partial results return exit code 0.
Market, fundamentals and macro numeric findings retain calculation precision.
News feeds are limited samples; observed dates do not establish complete coverage.
Social findings describe retrieved labeled messages and appear only for the short horizon.
Historical insider trades are withheld when their public disclosure dates cannot be verified.
Zone status is `available` when the
requested price and ATR window is complete, `partial` when usable observations
remain but the window is incomplete, and `unavailable` when no reliable calculation
is possible. An unavailable zone list is empty; an available or partial list may
also be empty when no candidate zones are found.

## Preview the Research Manager context

```sh
finbotagents research-context --ticker NVDA --date 2026-06-10 --horizon short_1m
finbotagents research-context --ticker NVDA --date 2026-06-10 --horizon medium_3m
finbotagents research-context --ticker NVDA --date 2026-06-10 --horizon long_12m
finbotagents research-context --ticker NVDA --date 2026-06-10 --horizon all
finbotagents research-context --ticker NVDA --date 2026-06-10 --horizon medium_3m --analysts market,fundamentals
```

The preview uses the production context renderer and the same collectors as
`key-findings`. It can access configured data providers, but calls no LLM and
omits the debate and memory. Character counts are not token counts. By default
all four analysts are selected. When report saving is enabled, manager artifacts
are written under `<report directory>/<ticker>/<analysis date>/<horizon>/research_manager/`:
`analyst_context.md`, `debate_context.md`, `research_plan.json`, and
`context_stats.json`. These include the context actually sent and its sizes;
the memory text and full prompt are not saved. The `statuses` in the statistics
are the statuses actually rendered for the Manager. `context_content_chars` is
the sum of analyst, debate and memory content lengths; `context_chars` remains
as a compatibility alias. `prompt_chars` includes the full prompt text.

## API and reports

The authenticated API validates requests, reserves jobs in PostgreSQL and
provides owner-scoped status and report retrieval. Workers run analyses and store
reports in private object storage. The API marks expired jobs as timed out.
A separate evaluator scores eligible decisions. The current hosted admission path accepts active
NASDAQ-100 stocks in the configured instrument catalog and permits one globally
active analysis at a time. The local CLI has broader symbol support.

The service result contains the rating, trader action, quality, warnings,
effective configuration and ordered report sections. The reserved `risk` section
has no separate analyst content; the research view includes counterarguments and invalidation conditions. Missing content remains nullable.

| Documentation | Coverage |
| --- | --- |
| [Local analysis service](docs/local-analysis-service.md) | Headless validation, execution and result contract |
| [Hosted backend](docs/hosted-backend.md) | API, job lifecycle, workers, storage and operational boundaries |
| [Provider connections API](docs/provider-connections-api.md) | Authentication modes, model bindings and connection lifecycle |
| [Personal backend](docs/personal-backend.md) | Self-hosted configuration, ChatGPT session and deployment |
| [Health API](docs/health-api.md) | Liveness and owner-authorized host metrics |
| [Analyst architecture](docs/analyst-architecture.md) | Analyst and support-module responsibilities |
| [News and macro](docs/news-and-macro.md), [macro evidence](docs/macro-evidence.md) | Source collection and evidence handling |

See the [documentation index](docs/README.md) for guides and operational references, including [analyst presentation contracts](docs/analyst-architecture.md#research-manager-presentation-contracts).

## Repository map

| Path | Responsibility |
| --- | --- |
| `cli/` | Commands, model and provider selection, validation and display |
| `finbotagents/agents/analysts/` | Analyst graph nodes and model orchestration |
| `finbotagents/agents/analyst_support/` | Shared collection and fundamentals, market, macro and news support packages |
| `finbotagents/agents/analyst_support/{fundamentals,market,macro,news}/` | Domain evidence, calculations, findings and rendering |
| `finbotagents/agents/` | Researchers, managers, trader and output schemas |
| `finbotagents/graph/` | Graph construction, execution state and checkpoints |
| `finbotagents/dataflows/` | Data providers, routing, dates, symbols and caching |
| `finbotagents/technical_analysis/` | Indicators and price-zone calculations |
| `finbotagents/llm_clients/` | Model providers and credentials |
| `finbotagents/memory/` | Live report contracts, central context limits and CLI outbox |
| `finbotagents/service/` | Headless engine, contracts and hosted backend |
| `finbotagents/service/backend/repositories/` | Provider, catalog and decision-memory persistence |
| `finbotagents/backtest.py`, `finbotagents/portfolio.py` | Backtesting and portfolio context |
| `tests/`, `tests/support/` | Offline tests and shared fixtures |
| `examples/`, `docs/` | Examples and reference guides |
| `deploy/` | Database migrations and deployment tooling |

## Development and operations

Keep analyst orchestration in `finbotagents/agents/analysts/` and deterministic
evidence processing in `finbotagents/agents/analyst_support/`. Register new
analysts in the graph and CLI. Add data providers under
`finbotagents/dataflows/vendors/` and configure their routing and fallback rules.

Place offline tests in the matching directory under `tests/`. Check that changes
preserve public interfaces, financial calculations, point-in-time behavior,
prompts, serialized state and migration behavior. Mark tests requiring external
services with `integration` and run them in an isolated environment.

```sh
python -m pytest
ruff check .
python -m compileall -q finbotagents cli
python -m pytest --collect-only -q -m integration
```

The default test selection excludes integration tests that require external
services. CI also checks the package and supported Python versions. See
[CI](deploy/personal/CI.md), [CD](deploy/personal/CD.md) and
[database migrations](deploy/personal/MIGRATIONS.md) for operational procedures.
A passing local suite does not establish the state of a live deployment.

FinBotAgents generates research, not personalized investment advice. Model output
and source data can be incomplete or incorrect; independently verify material
facts and decisions. Treat generated Markdown as untrusted content when rendering
or sharing it.

## License and attribution

FinBotAgents builds on [TradingAgents by Tauric Research](https://github.com/TauricResearch/TradingAgents).
See the [Apache 2.0 license](LICENSE).
