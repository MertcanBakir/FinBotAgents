# Personal self-hosted backend (single owner)

This mode is **not** a hosted ChatGPT login product for other users. It runs
FinBotAgents in the owner's remote environment using that owner's ChatGPT
registration. API-key hosted mode is also supported.

## Configuration and identity

Use `examples/personal-backend-settings.example.json` as a template, not as a
working configuration. All `REPLACE_...` values must be supplied privately.
Replace the example `personal_user_id` with your own Supabase Auth user UUID.
The example UUID is fabricated; it is not an enrolled account or compiled default.
Changing it requires restarting both API and worker services,
after stopping/draining active work. It never reassigns previous jobs or memory.
Do not auto-enroll new anonymous users. Auth verifies the bearer at Supabase's
`/auth/v1/user`; only the configured owner may use an anonymous authenticated
session. Other signed-in users can use their own API-key connections but cannot
access the owner's personal ChatGPT session or data.

Store settings in a 0600 file owned by runtime UID 1000, with its parent directory
0700. Set `LUCRARI_BACKEND_SETTINGS_FILE` to its absolute path. Remote PostgreSQL
requires `sslmode=verify-full` and a valid trust chain. Never put service keys,
database passwords, encryption keys or OAuth tokens in Git, image layers or logs.
Personal ChatGPT model availability is discovered by the worker at runtime.
The `allowed_models.chatgpt` entry is retained for configuration compatibility;
it does not restrict the dynamic personal catalog. API-key providers still use
their operator-configured model allowlists.

## Database

See [database prerequisites and migrations](../deploy/migrations/README.md).
Apply the following migrations in filename order after preparing the documented
FinBot instrument catalog and Supabase prerequisites:

1. `20261019000000_analysis_backend.sql`
2. `20261022000000_personal_analysis_auth.sql`
3. `20261024000000_dynamic_chatgpt_model_catalog.sql`

The backend uses private job, connection and model-catalog data. The catalog
contains model IDs, display names and a refresh timestamp, not session credentials.

The API commits a reservation and returns 202. The independent
`serve-worker` process discovers committed reservations and
claims them atomically. One active reservation/running job is allowed globally
in personal mode; a different concurrent request gets `CAPACITY_FULL` (429),
not an implicit queue. An identical idempotency key replays the original result.
The request must be sent again with a **new** key to explicitly retry a terminal
failure. Owner changes never allow reading a previous owner's history.

## ChatGPT session administration

Official procedure: https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms

The `chatgpt_auth` module implements OAuth/PKCE, validated identity,
rotation, atomic 0600 writes and cross-process refresh locking. The backend
selects a dedicated absolute `personal_chatgpt_auth_file`; it does not patch
the OAuth implementation or mix this registration with another local account.

1. Prepare a dedicated 0700 ChatGPT directory owned by runtime UID 1000 on an
   encrypted, persistent host disk (not the container layer).
2. Run the admin command `session --action init` on that host. This saves only a
   stable host ID; no network or login occurs. Only the worker/admin container
   mounts this directory, never the API container.
3. Complete OAuth **locally** with the same FinBotAgents version/client and the
   same selected account/workspace. Transfer the protected credential file over
   SSH to a separate private import directory on the server. Stop using this
   transferred refresh session on the laptop: the server owns later refreshes.
4. Run `session --action import --source /run/import/chatgpt-auth.json`, using a
   one-off worker/admin container with the source directory mounted read-only
   (0700 parent, 0600 file, same UID). It preserves the destination host ID and
   refuses to overwrite a live session. Do not mount the import source into
   normal services. Securely retire the transferred copy after verifying.
5. `session --action status` checks local record structure without network and
   returns booleans only. It is **not** proof of current account permission.
   `session --action models` explicitly contacts OpenAI to discover available
   models for an operator check. The persistent worker publishes the same
   live model list automatically; adding a new personal model requires no
   configuration edit or service restart.

Admin commands use `python -m finbotagents.service.backend.runtime session ...`
with the settings file configured. `session --action login` also supports the
remote terminal/pasted-redirect flow, but must be interactive and must
not be captured in shared logs. Prefer the documented local OAuth/secure import
procedure. `session --action logout` explicitly revokes using the provider session;
it is never called automatically by cleanup/restarts.

Never paste credential file contents into chat, mobile requests or dashboard SQL.
No HTTP endpoint imports, signs in, signs out or returns ChatGPT credentials.
Session expiry/revocation results in `CHATGPT_LOGIN_REQUIRED`; temporary refresh
outages result in `CHATGPT_TEMPORARILY_UNAVAILABLE`. No API-key billing fallback.

## API contract

Authenticate with the owner's Supabase bearer session and a UUID Idempotency-Key:

```json
{
  "auth_type": "personal_chatgpt",
  "request": {"ticker": "NVDA", "analysis_date": "2026-10-20", "analysis_horizon": "medium_3m", "language": "tr"},
  "quick_model": "REPLACE_WITH_AVAILABLE_CHATGPT_MODEL",
  "deep_model": "REPLACE_WITH_AVAILABLE_CHATGPT_MODEL"
}
```

Do not send `connection_id` for this auth type. API-key requests still require
it and default to `auth_type: api_key`. `/v1/providers` advertises the worker's
dynamic catalog with `auth_type: personal_chatgpt`. It preserves the `models`
array of IDs and adds `model_options` containing `{id, name}` objects for display.
Clients must use the returned IDs rather than hardcoding model lists.
API-key connection CRUD never accepts ChatGPT tokens.
Status/history/report endpoints remain ownership-scoped and private.

The worker refreshes the catalog at startup and every five minutes between
analyses. A long-running analysis may delay that refresh until it finishes.
Refresh failures retry after one minute; an existing catalog expires after
15 minutes. Missing or stale catalogs omit ChatGPT from `providers` and report
`unavailable.chatgpt: MODEL_CATALOG_UNAVAILABLE`. Admission checks the catalog;
the analysis child checks the live session again before execution. A listed
model can still fail upstream due to quotas or a later access change.
Only the worker mounts the session directory; the API reads non-secret catalog
metadata from PostgreSQL.

## Deployment packaging (not executed automatically)

The [CD pipeline](../deploy/personal/CD.md) documents image handoff, GitHub
OIDC, restricted deployment and rollback.

`compose.personal.yml` runs API, worker and Caddy HTTPS on one EC2.
Set `LUCRARI_IMAGE` to a versioned ECR image/tag (prefer a digest),
`LUCRARI_PRIVATE_DIR` to your protected host directory and `LUCRARI_DOMAIN` to
your DNS hostname. Supply valid DNS and restrict inbound traffic to HTTPS/ACME
requirements; never expose port 8000 publicly. ECR credentials stay on the host.
Before production pin the Caddy image to a reviewed immutable digest as well.

The runtime image remains `Dockerfile.worker`, with entrypoints overridden by
Compose. API and worker run non-root with read-only root filesystems,
temporary scratch space and bounded Docker logs. ChatGPT storage is mounted only
into worker. `/tmp/market-cache` is ephemeral; business state stays in Supabase.
Docker health or restart alone does not guarantee job health: monitor leases and
safe job error codes. EC2 is a single point of failure; no HA claim is made.

The worker receives `FRED_API_KEY` for macro series, `FMP_API_KEY` for the
industry P/E benchmark, `TIINGO_API_KEY` for the Market Analyst's Yahoo price
fallback, and `SEC_EDGAR_USER_AGENT` for SEC requests. FRED is
optional, FMP can fall back to Yahoo Finance, and SEC uses the application
identity when no custom value is configured.

The market-price fallback requests Tiingo split- and dividend-adjusted daily OHLCV for supported US equity symbols. Without
verified exchange-session timestamps, it only uses bars at least 48 hours old
from their UTC date, so the most recent completed session may be unavailable.
The Tiingo plan must permit the endpoint and requested history for the symbol.

Deployments can store the data-provider settings in a protected AWS Systems
Manager parameter. The operator configures the parameter and access for the
instance role. Production CD synchronizes the private worker environment
when the application is deployed. A deployment may interrupt an active analysis.
Keep parameter values out of Git, CI logs and container images.
The local `.env` is not automatically sent to EC2. To include the optional
`TIINGO_API_KEY`, add it to the private 0600 dotenv file and upload the provider
settings with `deploy/personal/upload_data_providers.py`. The host must first
have the updated sync helper and Compose configuration installed; the next
eligible production deployment then applies the encrypted settings. Uploading
the local file is an explicit operation; CI cannot read the Mac's private file.

On a replacement EC2 host, install the updated `compose.personal.yml`, the
root-owned `sync_data_providers.py` beside the existing `deploy.py` helper, and
the `finbot-data-providers.service` unit for explicit operator use. Do not
enable the old periodic `finbot-data-providers.timer`; disable it on existing
hosts. Give the instance role `ssm:GetParameter` for that specific parameter.
The GitHub deployment role requires no access to
the parameter. The sync helper owns its API health probe, so its package name
does not depend on the installed deploy helper. Verify the installed helper is
the reviewed revision whenever it is replaced.

`serve-worker` polls every 3 seconds, keeps a host-level daemon lock, and runs
one supervisor/child at a time. A child also retains an execution lock if its
parent dies. A second child fails safely instead of overlapping it. The child
watchdog stops after lease loss; the supervisor enforces the 35-minute deadline.
The API starts a background lease check immediately and waits 30 seconds
between sweeps. A database error is logged without credentials and retried
on the next sweep. Worker startup and new reservations also check expired jobs.
If the API is down, an expired job can still appear active until one of these
checks runs. Expired workers cannot renew a lease or publish a result.
Memory evaluation runs separately. Orphan report cleanup remains explicit
(`cleanup` for a dry run, `cleanup --apply` only with operator authorization).

If the API restarts before delivery, a still-valid reservation is rediscovered.
If the worker is unavailable longer than the 120-second admission lease, the job
times out rather than running unexpectedly much later. Running analyses are
not resumed mid-graph or automatically rerun after crashes. DB/storage persistence
uses lease fencing and compensating cleanup; it is not a distributed transaction.

## Tests and operational checks

Run the repository test suite and the focused backend and deployment tests in an
isolated environment. Integration tests require separately configured services.
Before deployment, verify the current migration manifest, image, host Compose
configuration, credentials, permissions and health checks using the reviewed
[CI](../deploy/personal/CI.md), [CD](../deploy/personal/CD.md) and
[migration](../deploy/personal/MIGRATIONS.md) procedures. Test results in a
local environment do not establish the state of a remote deployment.
