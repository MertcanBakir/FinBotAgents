# FinBotAgents CI

`.github/workflows/ci.yml` runs for pull requests, pushes to `main` and version
branches, and manual dispatches. It does not publish images or deploy to AWS.
CI requires no repository secrets, AWS credentials, Supabase project or ChatGPT session.
Successful main pushes additionally export the tested runtime image for the
separate [opt-in CD pipeline](CD.md); CI itself never requests AWS credentials.

## Checks

- **tests**: the non-integration suite with `dev,backend` dependencies on Python
  3.13 and 3.14 in UTC, plus a Python 3.13 run in the America/New_York time zone.
- **imports**: two pytest-xdist workers run fresh-process imports separately. Python 3.13 also exercises the real loopback callback.
- **clean-install smoke**: builds the wheel, installs it in a fresh environment
  without extras, then checks dependencies, imports, and `finbotagents --help`
  from outside the checkout.
- **ruff**: checks the entire repository.
- **production image (ARM64)**: builds the `Dockerfile.worker` test runner, then
  runs the non-integration suite in a container with no external network using
  the worker's constrained Python 3.13 dependencies. Separately builds the final runtime image and runs
  `container_smoke.py` as its non-root user with a read-only filesystem and no
  external network. Checks API startup, `/healthz`, unauthenticated route denial,
  and session initialization using fabricated configuration.
- **database migration acceptance (PostgreSQL 17)**: validates the image migration
  manifest and exercises real transactional delivery against disposable loopback
  databases. Also runs hosted backend integration tests against the versioned
  FinBotAgents migrations and a minimal platform fixture. See [MIGRATIONS.md](MIGRATIONS.md).
- **coverage report**: combines line and branch coverage from the Python 3.13 UTC
  and PostgreSQL jobs. The workflow summary shows combined totals and changed-line
  coverage on PRs, counting partially covered branches as uncovered. The `coverage-reports` artifact contains HTML, XML and Markdown.
  The combined report must meet at least 90% line coverage and 90% branch coverage
  independently. PR diff coverage must also reach 90%. Both are checked using unrounded counts; missing data fails the check.
- **CI passed**: succeeds only when every required job succeeds. This is the
  stable check name to require in the GitHub `main` branch rules.

The workflow alone does not enforce merge protection. After a successful GitHub
run, configure `main` to require a pull request and the **CI passed** status check.

## Downloadable reports and Action versions

Every Python matrix run uploads a uniquely named JUnit XML artifact, and the
ARM64 worker run uploads `pytest-worker-arm64-py3.13`. Open a workflow run's
**Artifacts** section to download them. Reports are retained for 14 days and
upload steps run even after a test failure. A setup failure or a terminated
runner may prevent a report from being generated; in that case use the job log.
Reports contain test names, durations and failure diagnostics. Tests run with
fabricated credentials and no production secrets are supplied to CI.

The ARM64 test container is kept until its XML report is copied, including when
pytest returns a failure, then removed. The Docker `test` target still runs
the suite during a local build for compatibility with existing commands.

All external Actions in the CI and release workflows use full commit SHAs,
with their version labels in comments. Update these SHAs deliberately after
reviewing the upstream releases; moving a version tag cannot change the code
used by these workflows.

## Local verification

```sh
python -m pip install -e '.[dev,backend]'
python -m pip check
python -m pytest -q --junitxml=test-results/junit.xml
ruff check .

docker build --platform linux/arm64 -f Dockerfile.worker --target test -t finbotagents-worker-tests:ci .
docker build --platform linux/arm64 -f Dockerfile.worker -t finbotagents-worker:ci .
docker run --rm --platform linux/arm64 \
  --read-only --network none --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 256 \
  --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777 \
  --mount "type=bind,source=$(pwd)/deploy/personal/container_smoke.py,target=/tmp/container_smoke.py,readonly" \
  --entrypoint python finbotagents-worker:ci /tmp/container_smoke.py
```

Docker must be running. An ARM64 host or ARM64 emulation is required locally;
GitHub uses the native `ubuntu-24.04-arm` runner.

## Database integration tests

The default Python matrix excludes integration tests. The PostgreSQL 17 CI job
runs the migration, provider connection and hosted backend suites. Tests load
[the backend fixture](../../tests/support/backend_schema.sql) into a fresh
database with synthetic Auth, Storage and instrument tables. The migration
tests seed historical metadata separately to exercise the production runner.
Update the fixture when FinBot changes the backend contract. CI supplies a disposable
PostgreSQL service; a local run starts a loopback server using PostgreSQL binaries
from `TEST_PG_BIN` or the local installation.

## Focused checks

Run `python -m pytest -m smoke` for a graph and pricing sanity check.
For a fast offline run use `python -m pytest -m "unit and not slow"`.
Install `pytest-xdist==3.8.0` for `python -m pytest -n 2 -m import_check`.
Run `python -m tests.support.mutation` for the isolated pricing mutation panel.
A failing baseline, runner error or surviving mutant fails that command.

The scripted Trader evaluation is offline. For eight potentially billable scenarios
(four cases repeated twice, with possible structured retries), export DEEPSEEK_API_KEY
in the shell and run
`python -m pytest tests/evaluation/test_trader_eval.py -m live_api --live-api -s`.
The report contains action counts, timing, repeat agreement and price checks.
It measures behavior on synthetic evidence and makes no profitability claims.
