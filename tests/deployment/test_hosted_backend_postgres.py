"""Real PostgreSQL acceptance. Ephemeral loopback cluster, never a remote DSN.

Run explicitly with -m integration. Uses the versioned TradingAgents migrations
and a minimal platform fixture.
Auth/Storage HTTP behavior is tested separately with httpx's real client boundary.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row

from deploy.personal import migrate
from finbotagents.service.backend.contracts import StartAnalysis
from finbotagents.service.backend.repository import Repository
from finbotagents.service.errors import AnalysisServiceError
from tests.support import postgres_fixtures as postgres
from tests.support.backend_settings import settings
from tests.support.live_report import example

pytestmark = [pytest.mark.integration, pytest.mark.postgres]


def test_personal_chatgpt_real_reservation_has_no_connection_or_secret(db, tmp_path):
    from tests.support.backend_settings import personal_settings

    repo = Repository(personal_settings(tmp_path, database_url=db.dsn, personal_user_id=db.a))
    repo.replace_provider_models("chatgpt", [("GPT 5.6 Sol", "gpt-5.6-sol")])
    payload = StartAnalysis(
        request={"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"},
        auth_type="personal_chatgpt",
        quick_model="gpt-5.6-sol",
        deep_model="gpt-5.6-sol",
    )
    key = uuid4()
    row, created = repo.reserve(db.a, key, payload)
    assert created and row["auth_type"] == "personal_chatgpt" and repo.execution_bindings(db.a, row["id"]) == []
    assert repo.next_reserved() == row["id"]
    assert repo.reserve(db.a, key, payload)[1] is False
    with pytest.raises(AnalysisServiceError, match="ACCESS_DENIED"):
        repo.reserve(db.b, uuid4(), payload)
    # Separate fresh repository simulates API exit/restart before worker pickup.
    fresh = Repository(repo.settings)
    assert fresh.next_reserved() == row["id"]
    claimed = fresh.claim(row["id"])
    assert claimed["status"] == "running"
    assert repo.next_reserved() is None
    with pytest.raises(AnalysisServiceError, match="WORKER_CLAIM_REJECTED"):
        repo.claim(row["id"])


def test_personal_real_parallel_admission_never_exceeds_one(db, tmp_path):
    from tests.support.backend_settings import personal_settings

    repo = Repository(personal_settings(tmp_path, database_url=db.dsn, personal_user_id=db.a))
    repo.replace_provider_models("chatgpt", [("GPT 5.6 Sol", "gpt-5.6-sol")])
    payload = StartAnalysis(
        request={"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"},
        auth_type="personal_chatgpt",
        quick_model="gpt-5.6-sol",
        deep_model="gpt-5.6-sol",
    )
    barrier = Barrier(6)

    def attempt(_):
        barrier.wait()
        try:
            return repo.reserve(db.a, uuid4(), payload)[1]
        except AnalysisServiceError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))
    assert results.count(True) == 1
    assert results.count("CAPACITY_FULL") == 5


def test_personal_uid_change_never_migrates_old_records_or_claims_them(db, tmp_path):
    from tests.support.backend_settings import personal_settings

    original = Repository(personal_settings(tmp_path, database_url=db.dsn, personal_user_id=db.a))
    original.replace_provider_models("chatgpt", [("Session model", "gpt-5.6-sol")])
    row, _ = original.reserve(
        db.a,
        uuid4(),
        StartAnalysis(
            request={"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"},
            auth_type="personal_chatgpt",
            quick_model="gpt-5.6-sol",
            deep_model="gpt-5.6-sol",
        ),
    )
    repo = Repository(personal_settings(tmp_path, database_url=db.dsn, personal_user_id=db.b))
    assert repo.history(db.b, 20, 0) == ([], 0)
    assert repo.next_reserved() is None
    with pytest.raises(AnalysisServiceError, match="WORKER_CLAIM_REJECTED"):
        repo.claim(row["id"])
    assert db.repo.job(db.a, row["id"])["status"] == "reserved"


def test_personal_database_contract_rejects_missing_or_mixed_credentials(db):
    row = db.reserve()
    with pytest.raises(psycopg.errors.CheckViolation):
        db.sql("UPDATE analysis_backend.jobs SET auth_type='personal_chatgpt' WHERE id=%s", (row["id"],))
    assert db.repo.job(db.a, row["id"])["auth_type"] == "api_key"


postgres_service = postgres.cluster


@pytest.fixture(scope="module")
def cluster(postgres_service):
    with postgres.disposable_database(postgres_service) as dsn:
        with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as conn:
            postgres.bootstrap_platform(conn)
            conn.execute("""CREATE TABLE public.instruments (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(), market text NOT NULL,
                symbol text NOT NULL, company_name text NOT NULL, is_active boolean NOT NULL,
                asset_type text NOT NULL, currency text NOT NULL, UNIQUE (market, symbol)
            );
            ALTER TABLE public.instruments ENABLE ROW LEVEL SECURITY;""", prepare=False)
            postgres.install_backend_schema(conn)
        yield dsn


@dataclass
class Fixture:
    dsn: str
    repo: Repository
    a: object
    b: object
    connection: object

    def sql(self, query, params=None):
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row) as conn:
            cursor = conn.execute(query, params)
            return cursor.fetchall() if cursor.description else []

    def request(self, **changes):
        # Legacy *test helper* arguments map to the new public API contract.
        connection = changes.pop("connection_id", self.connection)
        quick = changes.pop("quick_model", "gpt-5.6-sol")
        deep = changes.pop("deep_model", "gpt-5.6-sol")
        return StartAnalysis(**{
            "request": {"ticker": "NVDA", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"},
            "models": {"quick": {"connection_id": connection, "model": quick},
                       "deep": {"connection_id": connection, "model": deep}},
            **changes,
        })

    def reserve(self, **changes):
        return self.repo.reserve(self.a, uuid4(), self.request(**changes))[0]


@pytest.fixture
def db(cluster):
    a, b, c = uuid4(), uuid4(), uuid4()
    repo = Repository(settings(database_url=cluster))
    f = Fixture(cluster, repo, a, b, c)
    f.sql("INSERT INTO auth.users(id) VALUES(%s),(%s)", (a, b))
    f.sql(
        "INSERT INTO public.instruments(market,symbol,company_name,is_active,asset_type,currency) VALUES('NASDAQ100','NVDA','Nvidia',true,'stock','USD') ON CONFLICT(market,symbol) DO NOTHING"
    )
    repo.add_connection(a, c, "openai", "v1.ENCRYPTED_FIXTURE")
    try:
        yield f
    finally:
        f.sql("DELETE FROM auth.users WHERE id IN (%s,%s)", (a, b))


def test_backend_private_grants_hold(db):
    assert (
        db.sql("SELECT public FROM storage.buckets WHERE id='analysis-reports'")[0]["public"]
        is False
    )
    for role in ("anon", "authenticated"):
        for table in ("connections", "jobs", "memory", "rate_limits"):
            assert not db.sql(
                "SELECT has_table_privilege(%s,%s,'SELECT,INSERT,UPDATE,DELETE') AS allowed",
                (role, "analysis_backend." + table),
            )[0]["allowed"]
        with psycopg.connect(db.dsn, autocommit=True) as conn:
            conn.execute("SET ROLE " + role)
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT * FROM analysis_backend.connections")


def test_reservation_is_committed_and_owner_isolation(db):
    row = db.reserve()
    assert db.repo.job(db.a, row["id"])["status"] == "reserved"
    assert db.repo.history(db.b, 20, 0) == ([], 0)
    assert db.repo.connections(db.b) == []
    with pytest.raises(AnalysisServiceError, match="ANALYSIS_NOT_FOUND"):
        db.repo.job(db.b, row["id"])
    with pytest.raises(AnalysisServiceError, match="CONNECTION_NOT_FOUND"):
        db.repo.connection(db.b, db.connection)
    db.repo.revoke_connection(db.b, db.connection)
    assert db.repo.connection(db.a, db.connection)["status"] == "active"


def test_real_parallel_capacity_never_exceeds_one(db):
    barrier = Barrier(6)

    def attempt(_):
        barrier.wait()
        try:
            return db.repo.reserve(db.a, uuid4(), db.request())[1]
        except AnalysisServiceError as e:
            return e.code

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))
    assert results.count(True) == 1
    assert results.count("CAPACITY_FULL") == 5
    assert (
        db.sql(
            "SELECT count(*) AS n FROM analysis_backend.jobs WHERE user_id=%s AND status='reserved'",
            (db.a,),
        )[0]["n"]
        == 1
    )


def test_real_parallel_idempotency_and_payload_conflict(db):
    key = uuid4()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: db.repo.reserve(db.a, key, db.request()), range(6)))
    assert sum(created for row, created in results) == 1
    assert len({row["id"] for row, created in results}) == 1
    with pytest.raises(AnalysisServiceError, match="IDEMPOTENCY_CONFLICT"):
        db.repo.reserve(
            db.a, key, db.request(request={"ticker": "MSFT", "analysis_date": "2026-01-01", "analysis_horizon": "medium_3m"})
        )


def test_claim_is_once_and_lease_fences_late_worker(db):
    job = db.reserve()
    claim = db.repo.claim(job["id"])
    with pytest.raises(AnalysisServiceError, match="WORKER_CLAIM_REJECTED"):
        db.repo.claim(job["id"])
    db.sql(
        "UPDATE analysis_backend.jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",
        (job["id"],),
    )
    assert not db.repo.heartbeat(db.a, job["id"], claim["lease_token"])
    assert len(db.repo.reap()) == 1
    with pytest.raises(AnalysisServiceError, match="WORKER_LEASE_LOST"):
        db.repo.finish(
            db.a,
            job["id"],
            claim["lease_token"],
            status="success",
            report_path="fixture",
            digest="fixture",
        )
    assert db.repo.job(db.a, job["id"])["status"] == "timed_out"


def test_failed_job_releases_slot_but_replay_does_not_restart(db):
    key = uuid4()
    row, _ = db.repo.reserve(db.a, key, db.request())
    claim = db.repo.claim(row["id"])
    db.repo.finish(db.a, row["id"], claim["lease_token"], status="failed", code="ANALYSIS_EXECUTION_FAILED")
    replay, created = db.repo.reserve(db.a, key, db.request())
    assert not created and replay["status"] == "failed"
    assert db.repo.next_reserved() is None
    assert db.repo.reserve(db.a, uuid4(), db.request())[1] is True


def test_memory_and_result_commit_atomically(db, monkeypatch):
    from finbotagents.service.backend.repositories import live

    job = db.reserve()
    claim = db.repo.claim(job["id"])
    def complete(report):
        db.repo.finish(
            db.a, job["id"], claim["lease_token"], status="success",
            report_path="fixture", digest="fixture", report=report,
        )

    report = example("medium_3m")
    with pytest.raises(AnalysisServiceError, match="MEMORY_SCOPE_MISMATCH"):
        complete(report)
    assert db.repo.job(db.a, job["id"])["status"] == "running"
    assert not db.sql("SELECT 1 FROM analysis_backend.memory WHERE user_id=%s", (db.a,))

    report = report.model_copy(update={"analysis_id": job["id"]})
    save = live.save_report

    def fail_after_insert(*args, **kwargs):
        assert save(*args, **kwargs)
        raise RuntimeError("interrupt transaction")

    with monkeypatch.context() as patch:
        patch.setattr(live, "save_report", fail_after_insert)
        with pytest.raises(RuntimeError, match="interrupt transaction"):
            complete(report)
    assert db.repo.job(db.a, job["id"])["status"] == "running"
    assert not db.sql("SELECT 1 FROM analysis_backend.memory WHERE user_id=%s", (db.a,))

    complete(report)
    assert db.repo.job(db.a, job["id"])["status"] == "success"
    rows = db.sql(
        """SELECT m.status, m.source FROM analysis_backend.memory m
           JOIN analysis_backend.analysis_stats USING (analysis_id, user_id)
           JOIN analysis_backend.trader_evaluations USING (analysis_id, user_id)
           WHERE m.user_id=%s AND m.job_id=%s""", (db.a, job["id"]),
    )
    assert rows == [{"status": "PENDING", "source": "mobile"}]
    with pytest.raises(psycopg.errors.CheckViolation):
        db.sql(
            "UPDATE analysis_backend.memory SET research_rating='Invalid' WHERE job_id=%s",
            (job["id"],),
        )


def test_revocation_scrubs_ciphertext_but_preserves_history(db):
    job = db.reserve()
    db.repo.revoke_connection(db.a, db.connection)
    assert (
        db.sql(
            "SELECT secret_ciphertext FROM analysis_backend.connections WHERE id=%s",
            (db.connection,),
        )[0]["secret_ciphertext"]
        is None
    )
    assert db.repo.job(db.a, job["id"])["id"] == job["id"]
    with pytest.raises(AnalysisServiceError, match="CONNECTION_NOT_FOUND"):
        db.reserve()


def test_rate_limit_atomic_and_terminal_job_rejects_heartbeat(db):
    db.repo.throttle(db.a, "test", 2, 60)
    db.repo.throttle(db.a, "test", 2, 60)
    with pytest.raises(AnalysisServiceError, match="RATE_LIMITED"):
        db.repo.throttle(db.a, "test", 2, 60)
    job = db.reserve()
    claim = db.repo.claim(job["id"])
    db.repo.finish(db.a, job["id"], claim["lease_token"], code="PROVIDER_ACCESS_ERROR")
    assert not db.repo.heartbeat(db.a, job["id"], claim["lease_token"])


@pytest.mark.parametrize("personal", [False, True])
def test_api_engine_worker_storage_roundtrip_and_user_b_denial(db, personal, tmp_path):
    import json
    from unittest.mock import MagicMock

    import httpx
    from fastapi.testclient import TestClient

    from finbotagents.service.backend.api import create_app
    from finbotagents.service.backend.security import SecretVault, SupabaseAuthenticator
    from finbotagents.service.backend.storage import ReportStorage
    from finbotagents.service.backend.worker import DeferredMemory, Worker
    from finbotagents.service.engine import AnalysisEngine
    from finbotagents.service.models import AnalysisRequest, ServiceSettings
    from tests.support.backend_settings import personal_settings
    from tests.support.service_state import state

    if personal:
        db.repo = Repository(
            personal_settings(tmp_path, database_url=db.dsn, personal_user_id=db.a)
        )

    objects = {}

    def transport(request):
        if request.url.path == "/auth/v1/user":
            user = db.a if request.headers["authorization"] == "Bearer A" else db.b
            return httpx.Response(
                200, json={"id": str(user), "role": "authenticated", "is_anonymous": personal}
            )
        if request.method == "POST":
            objects[request.url.path] = request.content
            return httpx.Response(200, json={})
        assert "/object/authenticated/analysis-reports/" in request.url.path
        path = request.url.path.replace("/object/authenticated/", "/object/", 1)
        return httpx.Response(200, content=objects[path])

    class Graph:
        def __init__(self, **kwargs):
            self.memory = kwargs["memory"]

        def propagate(self, ticker, day):
            assert self.memory is None
            result = state.__wrapped__()
            result["trade_date"] = day
            return result, result["final_rating"]

    def popen(args, **kwargs):
        job_id = __import__("uuid").UUID(args[-3])
        row = db.repo.job(db.a, job_id)
        memory = DeferredMemory(db.repo)
        result = AnalysisEngine(
            settings=ServiceSettings.model_validate(row["model_settings"]),
            memory=memory,
            graph_factory=Graph,
        ).run(AnalysisRequest.model_validate(row["request"]), user_id=db.a, analysis_id=job_id)
        Path(args[-1]).write_text(
            json.dumps(
                {
                    "result": result.model_dump(mode="json"),
                    "live_report": None,
                }
            )
        )
        return type("Process", (), {"returncode": 0, "poll": lambda self: 0})()

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        storage = ReportStorage(db.repo.settings, http)
        app = create_app(
            repository=db.repo,
            authenticator=SupabaseAuthenticator(db.repo.settings, http),
            vault=SecretVault(db.repo.settings),
            probe=MagicMock(),
            storage=storage,
        )
        with TestClient(app) as api:
            body = db.request().model_dump(mode="json")
            if personal:
                body.pop("models", None)
                body.update(auth_type="personal_chatgpt", quick_model="gpt-5.6-sol", deep_model="gpt-5.6-sol")
            response = api.post(
                "/v1/analyses",
                headers={"Authorization": "Bearer A", "Idempotency-Key": str(uuid4())},
                json=body,
            )
            assert response.status_code == 202, response.text
            job_id = __import__("uuid").UUID(response.json()["id"])
            assert db.repo.next_reserved() == job_id
            Worker(db.repo, storage, popen=popen).run(job_id)
            assert (
                api.get(f"/v1/analyses/{job_id}", headers={"Authorization": "Bearer A"}).json()[
                    "status"
                ]
                == "success"
            )
            report = api.get(f"/v1/analyses/{job_id}/report", headers={"Authorization": "Bearer A"})
            assert report.status_code == 200 and len(report.json()["sections"]) == 12
            assert report.json()["memory_saved"] is False
            assert api.get(
                f"/v1/analyses/{job_id}/report", headers={"Authorization": "Bearer B"}
            ).status_code == (401 if personal else 404)
            assert (
                db.sql(
                    "SELECT count(*) AS n FROM analysis_backend.memory WHERE analysis_id=%s",
                    (job_id,),
                )[0]["n"]
                == 0
            )


def test_orphan_metadata_query_excludes_referenced_fresh_and_other_buckets(db):
    from datetime import timedelta

    job = db.reserve()
    claim = db.repo.claim(job["id"])
    db.repo.finish(db.a, job["id"], claim["lease_token"], status="success",
                   report_path="fixture", digest="fixture")
    old = datetime(2026, 1, 1, tzinfo=UTC)
    now = datetime.now(UTC)
    orphan = f"{db.a}/{uuid4()}/{uuid4()}.json"
    names = [
        ("fixture", "analysis-reports", old),
        (orphan, "analysis-reports", old),
        ("fresh", "analysis-reports", now),
        ("foreign", "other-bucket", old),
    ]
    ids = []
    try:
        for name, bucket, created in names:
            row = db.sql(
                "INSERT INTO storage.objects(bucket_id,name,created_at) VALUES(%s,%s,%s) RETURNING id",
                (bucket, name, created),
            )[0]
            ids.append(row["id"])
        assert db.repo.orphan_reports(now - timedelta(hours=24)) == [{"name": orphan}]
        # Even an unrelated existing PUBLIC storage policy cannot widen our role.
        db.sql("CREATE POLICY test_public_metadata ON storage.objects FOR SELECT USING (true)")
        with db.repo.transaction() as conn:
            assert (
                conn.execute(
                    "SELECT name FROM storage.objects WHERE bucket_id='other-bucket'"
                ).fetchall()
                == []
            )
    finally:
        db.sql("DROP POLICY IF EXISTS test_public_metadata ON storage.objects")
        db.sql("DELETE FROM storage.objects WHERE id=ANY(%s)", (ids,))


def test_central_memory_and_scoped_context(db):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from finbotagents.service.backend.repositories.live import read_context, save_report

    with psycopg.connect(db.dsn, row_factory=dict_row) as conn:
        try:
            migrate.validate_database_schema(conn)
            conn.execute("SET LOCAL ROLE lucrari_analysis_backend")
            report = example()
            assert save_report(conn, db.a, report)
            assert not save_report(conn, db.a, report)
            with pytest.raises(AnalysisServiceError, match="IDEMPOTENCY_CONFLICT"):
                save_report(conn, db.a, report.model_copy(update={"final_decision":"different"}))
            assert conn.execute(
                """SELECT status,job_id,total_tokens,action FROM analysis_backend.memory
                JOIN analysis_backend.analysis_stats USING(user_id,analysis_id)
                JOIN analysis_backend.trader_evaluations USING(user_id,analysis_id)
                WHERE analysis_id=%s""", (report.analysis_id,),
            ).fetchone() == {"status":"PENDING","job_id":None,"total_tokens":12,"action":"Hold"}
            repo = SimpleNamespace(transaction=lambda: nullcontext(conn))

            def lookup(user):
                return read_context(repo, user_id=user, ticker="NVDA", horizon="short_1m",
                                    asset_type="stock", sector=None, as_of=datetime.now(UTC))

            assert not lookup(db.a).count
            conn.execute("""UPDATE analysis_backend.memory SET status='EVALUATED',
                outcome='{}',resolved_at=created_at WHERE analysis_id=%s""", (report.analysis_id,))
            assert lookup(db.a).count == 1 and lookup(db.b).count == 0
        finally:
            conn.rollback()


@pytest.mark.parametrize("claimed", [False, True])
def test_api_expires_abandoned_reservation_or_running_job_without_worker(db, monkeypatch, claimed):
    import time

    from fastapi.testclient import TestClient

    from finbotagents.service.backend import runtime

    job = db.reserve()
    if claimed:
        db.repo.claim(job["id"])
    monkeypatch.setattr(runtime, "settings_from_env", lambda: db.repo.settings)
    monkeypatch.setattr(runtime, "REAP_INTERVAL_SECONDS", 0.05)
    with TestClient(runtime.application()):
        db.sql("UPDATE analysis_backend.jobs SET lease_until=clock_timestamp()-interval '1 second' WHERE id=%s",
               (job["id"],))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = db.repo.job(db.a, job["id"])
            if row["status"] == "timed_out":
                break
            time.sleep(0.05)
        assert row["status"] == "timed_out"
        assert row["error_code"] == "WORKER_LEASE_EXPIRED"
        assert db.reserve()["status"] == "reserved"
