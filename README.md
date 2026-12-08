# FinBotAgents — v0.10.0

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
4. The **portfolio manager** weighs the research and trading plans, available
   prior-decision context, risks and uncertainties to produce the final decision.

An analysis specifies a date and a horizon: `short_1m`, `medium_3m` or
`long_12m`. Research depth is configurable from one to five rounds. The final
rating is `Buy`, `Overweight`, `Hold`, `Underweight`, `Sell` or `REVIEW` when a
reliable rating cannot be determined. The trader's action is a separate field.

Market analysis calculates technical indicators and price zones from verified
price rows. Other analysts use financial statements, news and macroeconomic
sources. Defaults include Yahoo Finance, SEC EDGAR and FRED; source availability,
coverage and freshness vary. Quick and deep LLM tiers can be configured
separately. Optional portfolio context, decision memory, checkpoint recovery and
backtesting are available for local workflows.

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
options. The CLI can accept a local portfolio JSON file and can save reports as
Markdown and HTML. Local data defaults to `~/.finbotagents`; application
settings use the `FINBOTAGENTS_` prefix. Running an analysis contacts providers
and may incur charges.

For local ChatGPT plan access, use `finbotagents login chatgpt` and
`finbotagents logout`. Other providers use their configured credentials. Never
commit credentials, private settings, generated reports or user data.

## API and reports

The authenticated API validates requests, reserves jobs in PostgreSQL and
provides owner-scoped status and report retrieval. Workers run analyses and store
reports in private object storage; a maintenance service handles expired jobs and
eligible decision evaluations. The current hosted admission path accepts active
NASDAQ-100 stocks in the configured instrument catalog and permits one globally
active analysis at a time. The local CLI has broader symbol support.

The service result contains the rating, trader action, quality, warnings,
effective configuration and ordered report sections. The reserved `risk` section
has no separate analyst content; the portfolio manager considers risk in its
final assessment. Missing content remains nullable.

| Documentation | Coverage |
| --- | --- |
| [Local analysis service](docs/local-analysis-service.md) | Headless validation, execution, memory and result contract |
| [Hosted backend](docs/hosted-backend.md) | API, job lifecycle, workers, storage and operational boundaries |
| [Provider connections API](docs/provider-connections-api.md) | Authentication modes, model bindings and connection lifecycle |
| [Personal backend](docs/personal-backend.md) | Self-hosted configuration, ChatGPT session and deployment |
| [Health API](docs/health-api.md) | Liveness and owner-authorized host metrics |
| [Analyst architecture](docs/analyst-architecture.md) | Analyst and support-module responsibilities |
| [News and macro](docs/news-and-macro.md), [macro evidence](docs/macro-evidence.md) | Source collection and evidence handling |

## Repository map

| Path | Responsibility |
| --- | --- |
| `cli/` | Interactive commands, prompts, display and reports |
| `finbotagents/agents/` | Analysts, researchers, managers, trader and output schemas |
| `finbotagents/graph/` | Graph construction, execution state and checkpoints |
| `finbotagents/dataflows/` | Data providers, routing, dates, symbols and caching |
| `finbotagents/technical_analysis/` | Indicators and price-zone calculations |
| `finbotagents/llm_clients/` | Model providers and credentials |
| `finbotagents/memory/` | Local decision log, settlement and reflection |
| `finbotagents/service/` | Headless engine, contracts and hosted backend |
| `finbotagents/backtest.py`, `finbotagents/portfolio.py` | Backtesting and portfolio context |
| `tests/`, `examples/`, `docs/` | Verification, examples and reference guides |
| `deploy/` | Database migrations and deployment tooling |

## Development and operations

```sh
python -m pytest
ruff check .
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
