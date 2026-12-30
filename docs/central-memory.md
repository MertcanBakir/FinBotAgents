# Central decision memory

The hosted worker and the optional CLI client share the private
`analysis_backend` schema. A run is live when its requested date matches the
Europe/Istanbul day at execution start. The internal memory report and context
endpoint keep analysis_date in America/New_York for stocks and UTC for crypto
so settlement and existing records share the same market calendar. Historical CLI and mobile
analyses skip both memory operations. Mobile jobs and private reports still work.
Standalone analysis and backtests neither read nor write central memory.
Backtest scores never become research context.

## Database prerequisites

Use the FinBot repository's Supabase migration chain to provision provider
bindings and central memory. The hosted deployment [checks the required
columns](../deploy/personal/MIGRATIONS.md#backend-compatibility) before
restarting services. The `20261227210206_require_central_memory_contract` migration
requires an explicit status, a matching source and job, a horizon and its
session count, and a research rating of `Buy`, `Hold`, `Sell` or `REVIEW`.
Verify that historical jobs return `memory_saved=false` and live jobs have a
matching stats row.

## One computer

Run `finbotagents memory generate-key` once in a private terminal. It prints
a random credential and its SHA-256 digest and saves neither. Keep the raw
`FINBOTAGENTS_MEMORY_API_KEY` in the local secret environment and set
`FINBOTAGENTS_MEMORY_API_URL` to the HTTPS backend base URL without `/v1`.
Store only the digest as `cli_memory_key_hash` in the protected backend JSON
alongside `personal_user_id`, the existing owner's UUID. Restart the API.
No CLI login, Supabase key or new account is required. To revoke access remove
the digest and restart. Sync pending reports before rotating credentials.

- `finbotagents memory status` verifies access and shows the local backlog.
- `finbotagents memory sync` retries pending reports and returns a nonzero
  exit status on failure or if eligible or unreadable files remain.
- `finbotagents --no-memory` skips reads, writes and retries for that run.
  `--no-save` only controls local report export.

Without configuration, CLI analysis still runs and creates no central record.
The device credential works only for `GET /v1/memory/context` and
`POST /v1/memory/analyses`. Each new report has a UUID. A replay must match
the original owner, source and payload. The API derives the owner from settings
and verifies the expected owner and idempotency headers.

Configured clients first write the sanitized report to a private JSON file
under `~/.finbotagents/memory/outbox/`. These files contain financial text in
plain text. Restrict access to the OS account. Files remain until acknowledged.
A successful live submission retries up to two eligible queued files, oldest
first. Incompatible and malformed files do not consume that limit. Rejected
submissions move behind untried files. Both commands count pending reports for the
verified owner separately from unreadable files and other endpoints, owners
or credentials. Unrelated files alone do not cause sync to fail. Invalid
files remain on disk and cause a nonzero sync exit.

A rejected payload (400 or 422) or conflict (409) leaves that file queued
and allows the next submission. Authentication and permission errors (401 or
403), rate limiting (429), transport failures and server errors stop the
batch. Correct credentials or wait before retrying. A missing or mismatched
acknowledgement keeps the original file and idempotency key for the next
attempt. The CLI prints local diagnostics without server response bodies. A report without
a verified owner can only be retried with its original endpoint and key.
A report with a known owner requires the same endpoint and verified owner.
The original run date is retained across retries. The trusted single-device
client classifies live runs before submission. The server verifies date consistency
but cannot independently prove when an offline report was generated.

## Record and evaluation contract

The backend saves the following rows in one transaction, together with the
job completion for mobile. Failed runs create no records.

| Table | Contents |
| --- | --- |
| `memory` | Owner and analysis UUID, nullable mobile job UUID, source, ticker, asset type, sector when known, date, horizon, target sessions, producing FinBotAgents version, decision, evidence, reference price and date, quality, exclusion reason and evaluation fields |
| `trader_evaluations` | Structured proposal when present, execution and pricing status, trigger, entry, stop, sell intent, price sources and future simulation results |
| `analysis_stats` | Models, analysts, duration, context usage, data accesses, errors, calls, reported input/output tokens, generated total, missing usage and per-agent counters |

A complete Buy, Hold or Sell thesis requires matching structured research,
selected analyst evidence and a dated reference close. The research rating and
Trader action are independent. A conflict between a research rating and its
labelled decision text excludes the report from evaluation. A Hold without entry levels or an insufficient
execution plan with a reference close can still have a scoreable thesis.
Other records are `EXCLUDED` and retain statistics. Missing token usage is
unknown. Reported totals can be lower bounds for interrupted or resumed runs.

The backend has no local `evaluate` command. Do not schedule it.
Eligible rows start as `PENDING`. The separate evaluation project owns the
market calendar, due date and `next_evaluation_at` (initially null), claims,
retries and scoring. Evaluate once after 21, 63 or 252 sessions for short,
medium or long horizons. Until the external evaluator is active, new eligible records remain pending.

The external writer should claim due rows as `EVALUATING`, use `RETRY` or
`FAILED` for failures and atomically set `EVALUATED`, `outcome` JSON,
`resolved_at`, period metrics, directional and relative results and applicable
Trader results on success. Preserve the original decision, version and stats.
Price returns are percentages and alpha is in percentage points. A missing
benchmark leaves relative metrics unknown.

Only complete, evaluated rows for the same owner and asset type, known at run
start, can reach the Research Manager. Deduplicate by ticker and analysis date.
Prefer up to five same-ticker same-horizon reports, two same-ticker other-horizon
reports and one other ticker in the same sector and horizon. Hosted analyses accept 500 to 8,000
context characters and default to 8,000. No matching rows yields empty context.
