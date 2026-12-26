# Personal EC2 continuous delivery

CD publishes the exact Linux ARM64 production image that CI smoke-tested. It
never rebuilds an image after the CI gate. Production delivery requires
`PRODUCTION_DEPLOY_ENABLED=true`; the image checks the actual database schema.

## Flow and trust boundaries

1. A `push` to `main` runs CI, including the full Python matrix and worker tests.
2. After the production smoke test, CI saves the image and a manifest containing
   its portable config digest, source commit, CI run ID/attempt and archive SHA-256. The image
   artifact is retained for **one day**; test XML artifacts remain available for
   14 days. PR runs never export deployment images or receive AWS credentials.
3. `CD` is triggered by completed `CI` runs on main, or manually with a CI run ID.
   Before requesting AWS credentials it verifies the source repository, trusted
   workflow ID, `push` event, main branch, successful aggregate gate, exact run
   attempt, artifact and the current main commit. Obsolete runs are skipped.
4. The image-publish job verifies the archive config digest, loaded ARM64 rootfs
   layers, execution configuration and source label, then obtains temporary AWS credentials with GitHub OIDC. It publishes
   to the dedicated immutable ECR repository under a commit/run/attempt tag.
5. When production delivery is enabled, the production job checks
   main again and invokes the restricted `FinBotDeployTradingAgents` SSM document.
   It waits for this exact instance's command invocation and verifies the helper's
   confirmation, including whether the worker received the current AWS data
   provider settings.

The private local `.env` is not available to GitHub. Upload supported provider
settings to the encrypted AWS Parameter Store explicitly when they change; CD
reads that parameter during deployment. The periodic host provider timer must
remain disabled so parameter updates take effect only during deployment.

CD runs are serialized separately from CI and are not cancelled by a later push.
A server-side lock also prevents overlap if a GitHub runner stops while SSM is
still executing. The pipeline does not start stopped EC2 instances automatically.

## AWS and GitHub configuration

The workflow uses separate publish and deployment roles through GitHub OIDC.
The publish role is scoped to its image repository; the deployment role invokes
the restricted host deployment document. GitHub environments restrict the
allowed branch. Repository variables supply the approved account, instance and
role ARNs and the deployment enablement flag. Target values are independently checked against restrictions in the
workflow and deployment policy; changing a variable alone does not authorize a
new target.

Keep environment-specific account identifiers, host addresses and role ARNs in
private operational configuration. Before changing a target, review the workflow,
trust policy, role permissions and host deployment document together. Do not
weaken a trust policy to work around an authentication failure.

## Local Docker image retention

After a new image passes deployment readiness checks, the host helper keeps the
running image and up to two previous CI images. It prefers the just
replaced image. Images referenced by any container, including stopped containers,
are protected. Locally tagged images, known ECR release tags, and unrelated images
are excluded. The helper removes only eligible digest references with no force.
ECR retention is managed independently.

Run the helper with `--retention-preview` through an administrator SSM
session before merging a helper update. The preview takes the deployment lock and
lists candidates without deleting them. Deploy results include `image_retention`.
Inventory and removal failures are reported there after deployment readiness,
so a cleanup warning does not roll back the application.

## Host installation and deployment behavior

The helper is root-owned at
`/usr/local/libexec/finbot-tradingagents/deploy.py`, with configuration at
`/etc/finbot-tradingagents/cd-config.json`. On Amazon Linux 2023, install
Python 3.13 alongside the system Python with `sudo dnf install -y python3.13`.
Keep `/usr/bin/python3` unchanged. Both the SSM document and the provider
service use `/usr/bin/python3.13` directly and require only the standard library.
Before switching the default SSM document version, run the helper
with `/usr/bin/python3.13` and `--retention-preview`. Reload systemd after
updating the provider unit and keep its timer disabled.

SSM runs only `/usr/local/libexec/finbot-tradingagents/deploy.py`. It rejects
a missing file, a symbolic link or a SHA-256 mismatch with the workflow's
`deploy/personal/deploy_host.py`. When changing that script, wait for active
deployments to finish, stage the reviewed file as root on the same filesystem,
verify its checksum, then atomically rename it to `deploy.py` before merging.
Keep `sync_data_providers.py` beside it. To rerun an older release with a
different helper, restore its matching file from Git first.

Host configuration supplies the deployment directory, private backup directory,
HTTPS health URL and timeout. Store the actual host-specific values in the
protected operator configuration rather than in public documentation.

The helper:

- Validates the incoming digest and source commit, existing immutable image,
  private `.env` permissions, Compose configuration and database access.
- Requires the running API and worker images to agree with `.env`; it
  refuses to silently overwrite an inconsistent host configuration.
- Pulls the new image using the instance role and temporary Docker login storage.
  Verifies ARM64 architecture and the baked source revision before changing `.env`.
- Checks the image-packaged migration manifest/history read-only, then creates a
  private `.env` backup and applies the compatible migration batch transactionally.
  A migration failure stops before any container restart or image change.
- Reads the current data provider settings from AWS Parameter Store using the
  EC2 role and checks that Compose routes them only to the worker.
- Requires the existing containers and the backend Compose entrypoints to
  use the FinBotAgents package. It aborts before mutation on an unexpected layout.
- Preserves ownership/permissions and atomically updates `LUCRARI_IMAGE` and
  the configured data provider settings in the private host `.env`.
- Recreates only `api` and `worker` with `--no-deps --no-build`.
  It does not replace other Compose settings, the Caddyfile, Caddy container or
  volumes, CA mount, settings or ChatGPT session.
- Requires two consecutive checks with correct running images, verified HTTPS
  `/healthz` and a nonempty fresh catalog refreshed after the database preflight
  timestamp. This checks worker model discovery, not only API liveness.
- Verifies the worker environment against the settings read for that deploy.
  For an already-current image, it recreates only the worker if the settings
  changed.
- On failed rollout, restores Compose and `.env` and verifies the previous
  services. The deployment remains failed even if recovery succeeds.
- For a manual breaking database change, disable normal CD and keep traffic
  paused. From an administrator session run the reviewed helper with
  `--digest <digest> --commit <sha> --no-rollback` for the first new image.
  The ordinary SSM document does not pass this flag. On failure the helper
  retains the recovery journal and backups. Recover forward before resuming CD.

During the first upgrade from the three-service backend, the helper removes
the old `maintenance` service and `LUCRARI_DISPATCHER` setting from Compose.
It checks the rendered configuration for unrelated changes. The existing
maintenance container stays running until the new API and worker pass readiness
checks. Only then does the helper remove that container by ID. Automatic
rollback restores the original Compose file and its services. To manually
return to a pre-upgrade release, restore its Compose file and helper together.

The helper saves private backups of both files and records a pending deployment
before modifying either. If the process is interrupted or rollback fails, a
later deployment refuses to proceed while `deployment-pending.json` exists.
Inspect the recorded backups, running services and database schema before any
manual recovery; migrations that committed are not automatically reversed. Do
not simply remove the marker or restore an image without checking schema compatibility.

An active analysis may be interrupted by a deployment, as explicitly accepted.
The preflight records its count but does not wait for it to finish. A single EC2
deployment can briefly interrupt API availability; this is not zero downtime.

## Setup and recovery

Provision and review the infrastructure, restricted deployment document and
root-owned helper before enabling delivery. Publication and deployment are
separate jobs. A candidate must come from a successful eligible main-push CI run
for the current main commit; stale or expired candidates need a new eligible CI
attempt. Confirm the intended target, schema and deployment gates
before starting delivery.

Inspect the CD result and the specific remote command before retrying a timeout:
the server-side command may still be running. Recovery must account for both
image compatibility and the database schema. The pending-deployment marker and
private backups support operator review; they are not a substitute for a schema
recovery plan.

Database delivery is described in [MIGRATIONS.md](MIGRATIONS.md). Only reviewed
additive SQL in the tested image is applied, before service recreation. Historical
migrations are verified and never replayed. Successful schema changes remain
applied if the image rolls back; there is no automatic schema downgrade.
Registry retention, private-backup retention, snapshots and disaster recovery
are separate operational tasks. Local image retention follows the policy above.
