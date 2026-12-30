# Local analysis service

The local headless adapter validates an analysis request and can run the shared
FinBotAgents graph without interactive prompts. It takes a trusted local user ID and runs without memory. For the authenticated API and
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
`execution_started: false`. It does not instantiate the graph or call model
providers. Request and settings files must each be
at most 256 KiB; unexpected properties are rejected.

## Run an analysis

Configure the chosen model provider credentials privately, then run:

```sh
mkdir -p local-data
finbotagents-analyze \
  --request examples/service-request.json \
  --settings examples/service-settings.json \
  --user-id 11111111-1111-4111-8111-111111111111 \
  --output local-data/report.json \
  --execute
```

Execution contacts data and model providers and may incur charges. Output goes to stdout unless `--output` names a
new file; an existing file is never overwritten. A supplied `--analysis-id` can
identify a report. A repeated analysis ID is not a substitute for API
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
the research manager and trader then run in sequence. The
service uses the configured research-round count, bounded to 1–5. The research manager assesses evidence and invalidation conditions.

The local adapter disables graph checkpoints, filesystem memory and global
configuration mutation for its run. Provider retries use the trusted retry
setting; the adapter does not automatically retry the entire graph or promise a
hard execution deadline.

## Result contract

The version-1 result contains the analysis identity, date and horizon, final
rating, trader action, quality, sections, effective settings, timestamps,
duration, warning codes and memory-save status. Ratings are `Buy`, `Hold`, `Sell` or `REVIEW`; an unparseable trader action is null.
Quality is `complete`, `partial` or `needs_review`.

The ordered section codes are `executive_summary`, `technical`, `fundamentals`,
`news`, `macro`, `bull`, `bear`, `trade_plan`, `risk`, `final_assessment`,
`provenance` and `disclaimer`. Section content is nullable. The ninth slot, `risk`, is deprecated. Version 1 keeps it with null content
and empty parts for older clients. Hide this slot and use `final_assessment`
for the research manager’s discussion of risk. The trade-plan parts can include the research
manager's plan. Provenance identifies configured sources and does not certify
that their freshness was independently verified. Treat generated Markdown as
untrusted input.

The standalone command always returns `memory_saved=false`. To use evaluated
lessons for live runs, use the [CLI or hosted worker](central-memory.md).

## Testing and containers

```sh
python -m pytest -q tests/service/test_analysis_service.py
```

Tests use isolated temporary storage and fake graph/provider boundaries. The
repository's `Dockerfile.worker` supplies the worker image; its entry point and
runtime command must be configured for the intended service. See
[personal-backend.md](personal-backend.md) for Compose deployment and
[the project README](../README.md) for development setup.
