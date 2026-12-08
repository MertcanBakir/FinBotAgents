# Local analysis service

The local headless adapter validates an analysis request and can run the shared
FinBotAgents graph without interactive prompts. It uses a trusted local user ID
and an optional SQLite memory database. It is a command-line adapter, not an
HTTP server or an authentication mechanism. For the authenticated API and
hosted worker, see [hosted-backend.md](hosted-backend.md).

## Validate a request

```sh
finbotagents-analyze \
  --request examples/service-request.json \
  --settings examples/service-settings.json \
  --user-id 11111111-1111-4111-8111-111111111111
```

The UUID is a placeholder for trusted local context. Without `--execute`, the
command validates the files and prints the effective configuration with
`execution_started: false`. It does not instantiate the graph, call model
providers or create a memory database. Request and settings files must each be
at most 256 KiB; unexpected properties are rejected.

## Run an analysis

Configure the chosen model provider credentials privately, then run:

```sh
mkdir -p local-data
finbotagents-analyze \
  --request examples/service-request.json \
  --settings examples/service-settings.json \
  --user-id 11111111-1111-4111-8111-111111111111 \
  --memory-db local-data/memory.sqlite3 \
  --output local-data/report.json \
  --execute
```

Execution contacts data and model providers and may incur charges. The SQLite
file is required when executing. Output goes to stdout unless `--output` names a
new file; an existing file is never overwritten. A supplied `--analysis-id` can
identify a memory decision. A repeated analysis ID is not a substitute for API
job admission or a guarantee that the graph will not run twice.

Requests include a ticker, analysis date, horizon, profile, language and
selected analysts. Horizons are `short_1m`, `medium_3m` and `long_12m`;
languages are `tr` and `en`. The supported profile is `standard`. The trusted
settings choose quick and deep providers/models, research rounds and execution
limits. See [service models](../finbotagents/service/models.py) and
[example inputs](../examples/) for the precise fields.

## Execution and isolation

Every invocation builds its own graph configuration and temporary result/cache
directories. The selected analysts feed the parallel bull/bear research stages;
the research manager, trader and portfolio manager then run in sequence. The
service uses the configured research-round count, bounded to 1–5. The portfolio
manager evaluates risk within the final decision.

The local adapter disables graph checkpoints, filesystem memory and global
configuration mutation for its run. Provider retries use the trusted retry
setting; the adapter does not automatically retry the entire graph or promise a
hard execution deadline. A local SQLite write and a local report-file write are
not a distributed transaction.

## Result contract

The version-1 result contains the analysis identity, date and horizon, final
rating, trader action, quality, sections, effective settings, timestamps,
duration, warning codes and memory-save status. Ratings are `Buy`, `Overweight`,
`Hold`, `Underweight`, `Sell` or `REVIEW`; an unparseable trader action is null.
Quality is `complete`, `partial` or `needs_review`.

The ordered section codes are `executive_summary`, `technical`, `fundamentals`,
`news`, `macro`, `bull`, `bear`, `trade_plan`, `risk`, `final_assessment`,
`provenance` and `disclaimer`. Section content is nullable. The `risk` section
is reserved and has no separate analyst content; the portfolio manager weighs
risk in the final assessment. The trade-plan parts can include the research
manager's plan. Provenance identifies configured sources and does not certify
that their freshness was independently verified. Treat generated Markdown as
untrusted input.

Only complete decisions are eligible for pending memory. Memory context is
scoped to the local user, ticker and cutoff; a failed memory operation is
reported through warnings. SQLite files can contain sensitive decisions, so keep
them private. The hosted backend has its own PostgreSQL memory and evaluator.

## Testing and containers

```sh
python -m pytest -q tests/test_analysis_service.py
```

Tests use isolated temporary storage and fake graph/provider boundaries. The
repository's `Dockerfile.worker` supplies the worker image; its entry point and
runtime command must be configured for the intended service. See
[personal-backend.md](personal-backend.md) for Compose deployment and
[the project README](../README.md) for development setup.
