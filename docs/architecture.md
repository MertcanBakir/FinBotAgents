# Architecture and execution

FinBotAgents runs the same analysis graph through the interactive CLI and the headless service. The hosted backend accepts authenticated requests, reserves jobs and delegates execution to workers. The worker persists report references and job state through the backend repository; see [hosted backend](hosted-backend.md) for operational details.

```mermaid
flowchart TD
    A[CLI] --> C[Analysis graph]
    B[API and analysis service] --> C
    C --> D[Analysts and evidence]
    D --> E[Research debate and manager]
    E --> F[Trader and final decision]
    F --> G[Reports and memory]
```

The graph coordinates analysts, researchers, the research manager and the trader. Analysts collect evidence through dataflow routing and produce findings; the research manager receives the analyst context and debate. Final decision rendering combines the research rating and trader proposal deterministically. The rating and trader action are distinct fields.

CLI selection and validation live in `cli/model_selection.py`, `cli/provider_selection.py` and `cli/validation.py`. Analyst support is grouped into fundamentals, market, macro and news packages; see [analyst architecture](analyst-architecture.md). SEC release tables are parsed in `dataflows/vendors/sec_tables.py`.

Dataflow routing selects configured providers and applies the existing fallback rules. Provider code remains separate from CLI presentation. LLM clients construct provider-specific models and resolve credentials. Reports are rendered for local and service consumers. Live CLI and hosted reports share [central memory](central-memory.md).

For analyst responsibilities see [analyst architecture](analyst-architecture.md); for service contracts see [local analysis service](local-analysis-service.md).

## Evidence and reporting

Collectors call Python functions directly. Fundamentals schedules independent source groups under one deadline. Statements share a per-group SEC cache. Only completed results and eligible cached profiles enter the report. Valuation comparisons read the captured trailing P/E, and social sample counts are kept separate from full-pool statistics.

The CLI reads live totals from the graph's agent statistics handler. Report quality uses the research plan's decisive evidence for the executive summary. Older runs without a structured plan can still supply a summary through the formatted decision. Debate history parsing is limited to incomplete structured debates.

## Analysis lifecycle

The CLI, headless service and programmatic graph use `graph/runner.py` for
execution, statistics and decision recording. Each analysis starts with fresh
state. The request date identifies the analysis and the market date scopes
the evidence.
The CLI stores the full state log in its private run directory alongside
the working files. Default CLI exports append the run directory name to the
timestamp so same-second exports stay separate. Programmatic runs retain
their existing paths.

The CLI constructs a `FinBotAgentsGraph` directly. Each invocation owns its
`MessageBuffer` and a `RunWriter` for intermediate files. The writer filters
tool arguments and redacts log text before writing. The terminal keeps the
original in-memory values. After streaming ends, `cli/reports.py` handles
export prompts and browser previews. The CLI and programmatic graph share the
default export path and report writer in `finbotagents/reporting.py`.

The service validates a request and invokes the graph through its adapter. The graph resolves the instrument and analysis date, prepares state and an execution plan, and runs the selected analyst subgraphs. Each selected analyst publishes its report and structured key findings. An optional memory node runs alongside the analysts. The research debate starts after those initial nodes finish.

`AgentState` in `finbotagents/agents/state.py` defines the graph's shared fields, including the instrument, date, reports, findings, debate state and decision outputs. Each analyst subgraph publishes only its report and findings to the parent graph; its internal messages remain private.

Bull and bear researchers write initial theses in parallel, then each round runs response and update pairs with merge nodes between stages. The configured debate depth controls the number of rounds. The research manager receives rendered analyst findings, debate and memory context. The renderer filters allowed evidence fields, checks metadata, and handles absent or mismatched evidence before constructing the context. These boundaries matter because the text is sent to the model.

The research manager produces a research plan; the trader produces a proposal. The final decision renderer combines those structured outputs deterministically. The research rating (Buy, Hold or Sell) and the trader's buy/hold/sell action are separate, and missing or unreliable decisions can be marked for review.

## Providers and data sources

The dataflow router uses category defaults and any tool-specific vendor configuration. A configured chain is tried in order; it does not silently add vendors outside that chain. Date filtering and source-specific availability rules remain in the dataflow layer. LLM clients resolve provider-specific settings and credentials separately for the quick and deep tiers.

Live runs load only evaluated lessons available at the start of the run. The memory query ranks and selects records. The memory module formats the selected records, redacts sensitive text and applies the character budget. Backtests keep only per-cell scoring data in `scores.json`. The standalone headless command runs without memory.

## Hosted jobs

The API authenticates and validates requests before reservation. The repository checks capacity and reserves the job in one locked transaction. Reservation and worker execution share model permission checks. For personal ChatGPT, reservation uses the cached catalog and the worker checks the current model list before execution. Workers claim jobs with leases, send heartbeats, execute analysis and finish the job with report references. Lease ownership and expiry protect against a stale worker completing another worker's claim. The API expires abandoned jobs independently of the worker. A separate evaluator scores decisions. See [hosted backend](hosted-backend.md) and [personal backend](personal-backend.md) for configuration and operational limits.

Analyst-to-manager field contracts live in each analyst support package's `presentation.py`. They classify allowed and excluded fields, dynamic metric names and unavailable paths; shared formatting is in `analyst_support/research_formatting.py`. Unknown fields remain filtered at runtime. See [analyst architecture](analyst-architecture.md) for the process for adding metrics and contract coverage tests.

### Trader price levels

The CLI writes `3_trading/trader_proposal.json` and the service exposes the same
plan as `trader_proposal`. The reference is the last completed close available to
the market analyst. Its date stays in JSON because it can precede the analysis
date. The report displays the reference price once per plan.

An immediate proposal without an entry uses the reference close. A conditional
proposal can use an explicit close threshold as its planned entry. Neither
represents a fill. For Buy and short positions a missing or wrong-side stop uses
the opposite edge of a matching breakout zone, then a one-ATR offset if available.
An exit closes a long position and requires no new stop. Each level records its
source. The plan status distinguishes ready, no_trade (Hold), price_unavailable
and insufficient_data. A ready conditional plan still requires trigger checks,
including any qualitative conditions. Memory settlement remains separate.


The API and CLI interpret analysis_date in Europe/Istanbul. A future day
returns HTTP 422 with FUTURE_ANALYSIS_DATE. At worker or CLI start, a request
for today uses the New York calendar date for stocks and UTC for crypto.
The market date is a calendar bound, including weekends and holidays.
The public result keeps the requested date. Timestamps stay in UTC.
A job queued across Istanbul midnight retains the explicit historical date
and skips central memory. Running jobs keep their starting calendars.
An unavailable selected analyst makes a report partial even when the report
contains a human-readable explanation. An unreadable decision takes precedence
and requires review.
