# Hosted analysis backend

The hosted backend provides an authenticated API and an asynchronous analysis
worker. It uses PostgreSQL for admission, job state, provider connections and
memory, and private Supabase Storage for reports. The graph, analyst logic and
service result contract are shared with the local analysis adapter. Deployment
configuration and credentials are supplied by the operator; this document does
not assert the state of any particular live environment.

## Components and lifecycle

1. The API validates a Supabase access token and derives the user identity.
2. A validated analysis request and UUID idempotency key enter the repository's
   transactional admission path. Model bindings, instrument support, user
   limits and global capacity are checked before a job is reserved.
3. A dispatcher starts the work or makes the reservation available to the
   persistent database worker. The worker claims a lease and supervises an
   isolated child process. Heartbeats, deadlines and lease fencing prevent a
   stale worker from publishing a result.
4. A finished report is stored privately with integrity metadata and linked to
   the user's job. The API exposes owner-scoped status and report retrieval.
5. Maintenance reaps expired jobs and evaluates eligible memory decisions using
   available market evidence. Orphan-report cleanup is an explicit operation.

The current settings allow one globally active analysis. Capacity exhaustion is
reported rather than silently creating an unbounded queue. The hosted admission
path currently accepts active NASDAQ-100 stocks in the configured instrument
catalog. Local CLI symbol coverage is a separate concern.

## HTTP API

All `/v1` routes require `Authorization: Bearer <Supabase access token>`. The
public `GET /healthz` endpoint supplies liveness; the configured owner may also
request resource details as described in [health-api.md](health-api.md).

| Method and route | Purpose |
| --- | --- |
| `GET /v1/providers` | List enabled provider/model choices and unavailable reasons |
| `GET /v1/connections` | List the caller's active provider connections |
| `POST /v1/connections` | Verify and store a provider connection |
| `POST /v1/connections/{id}/verify` | Recheck a connection |
| `DELETE /v1/connections/{id}` | Revoke a connection |
| `POST /v1/analyses` | Reserve an analysis using an `Idempotency-Key` UUID |
| `GET /v1/analyses` | List the caller's jobs |
| `GET /v1/analyses/{id}` | Read owned job metadata and status |
| `GET /v1/analyses/{id}/report` | Retrieve an owned, integrity-checked report |

Identical parsed payloads submitted by the same user with the same idempotency
key return the existing job. A changed payload with the same key is a conflict.
Jobs expose coarse status/stage and safe errors rather than provider secrets or
internal paths. A successful admission returns 202; it does not guarantee a
successful analysis. An analysis uses a date, horizon, language and selected
analysts from the [service contract](../finbotagents/service/models.py).

## Provider modes

API-key mode binds each quick/deep model tier to an active user-owned connection
and an operator-allowed model. A single connection may serve both tiers, or the
tiers may use different connections/providers. Keys are verified with a
provider model-list request where supported, encrypted for storage and never
returned. Verification does not guarantee paid-model access or available quota.

Personal ChatGPT mode is available only to the explicitly configured owner. The
worker discovers the owner's available models and publishes non-secret catalog
metadata for API use. Session administration happens on the trusted host; the
API does not expose session credentials. The two modes have different request
shapes and cannot be mixed within one analysis. See
[provider-connections-api.md](provider-connections-api.md) and
[personal-backend.md](personal-backend.md).

## Data, reports and memory

The standard analysis runs selected analysts, the bull/bear research stages,
the research manager, trader and portfolio manager. The final manager evaluates
risk as part of its decision. The service returns a versioned 12-section result;
section content may be null when unavailable, and its reserved `risk` section
contains no separate risk-agent output. A rating requiring review and missing
mandatory evidence affect result quality and warnings.

Reports are private and linked to the owner. The backend's private database
schema stores connections, jobs, bindings, model catalog and decision memory;
the trusted backend role and database policies enforce its access boundary.
Successful eligible decisions can be evaluated after completed US market
sessions using adjusted instrument and benchmark closes. Missing sessions or
prices defer evaluation. These short-window observations are context, not proof
of a long-term thesis or a causal explanation.

## Configuration and operations

Use protected server settings for database access, Supabase access, encryption
keys, allowed models and runtime limits. `LUCRARI_BACKEND_SETTINGS_FILE` can
point to a private absolute settings file; environment configuration is also
supported by the runtime. The dispatcher must be configured. The personal Compose
setup runs API, worker, maintenance and an HTTPS edge as separate services.

Keep secrets out of source control, image layers, public logs and client payloads.
Use verified TLS and the least access required for production. Deployments and
database changes must follow the reviewed [deployment](../deploy/personal/CD.md)
and [migration](../deploy/personal/MIGRATIONS.md) procedures. A passing unit
suite is not evidence that a live instance, its model credentials, or its
database schema are healthy.
