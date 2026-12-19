"""Supabase PostgreSQL adapter. Every connection uses an explicit transaction.

The private role is a trusted service role, not a mobile identity. All public
repository operations are owner-scoped. Admission and reaping share one short
advisory transaction lock; no network/provider call runs while holding it.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..errors import AnalysisServiceError, redact_text
from .contracts import BackendSettings, StartAnalysis
from .repositories import catalog, connections
from .repositories.memory import SupabaseMemoryRepository as SupabaseMemoryRepository

PUBLIC_JOB_COLUMNS = (
    "id",
    "status",
    "stage",
    "created_at",
    "started_at",
    "finished_at",
    "error_code",
)

MODEL_CATALOG_MAX_AGE_SECONDS = catalog.MODEL_CATALOG_MAX_AGE_SECONDS


class Repository:
    def __init__(self, settings: BackendSettings):
        self.settings = settings

    @contextmanager
    def transaction(self):
        # autocommit=True makes this an actual top-level transaction, not a
        # savepoint inside an implicit transaction subsequently rolled back.
        with (
            psycopg.connect(
                self.settings.database_url.get_secret_value(),
                autocommit=True,
                row_factory=dict_row,
                connect_timeout=10,
            ) as conn,
            conn.transaction(),
        ):
            conn.execute("SET LOCAL ROLE lucrari_analysis_backend")
            conn.execute("SET LOCAL statement_timeout = '15s'")
            conn.execute("SET LOCAL lock_timeout = '5s'")
            yield conn

    def throttle(self, user_id: UUID, action="api", limit=120, seconds=60):
        with self.transaction() as conn:
            row = conn.execute(
                """INSERT INTO analysis_backend.rate_limits AS r
                (user_id,action,window_start,hits) VALUES (%s,%s,clock_timestamp(),1)
                ON CONFLICT(user_id,action) DO UPDATE SET
                hits=CASE WHEN r.window_start <= clock_timestamp()-make_interval(secs => %s)
                          THEN 1 ELSE r.hits+1 END,
                window_start=CASE WHEN r.window_start <= clock_timestamp()-make_interval(secs => %s)
                                  THEN clock_timestamp() ELSE r.window_start END RETURNING hits""",
                (user_id, action, seconds, seconds),
            ).fetchone()
        if row["hits"] > limit:
            raise AnalysisServiceError("RATE_LIMITED")

    def add_connection(self, user_id, connection_id, provider, ciphertext, *, name=""):
        return connections.add_connection(self, user_id, connection_id, provider, ciphertext, name=name)

    def connections(self, user_id):
        return connections.connections(self, user_id)

    def connection(self, user_id, connection_id):
        return connections.connection(self, user_id, connection_id)

    def revoke_connection(self, user_id, connection_id):
        return connections.revoke_connection(self, user_id, connection_id)

    def mark_verified(self, user_id, connection_id):
        return connections.mark_verified(self, user_id, connection_id)

    @staticmethod
    def _catalog_models(conn, provider):
        return catalog._catalog_models(conn, provider)

    def provider_models(self, provider):
        return catalog.provider_models(self, provider)

    def replace_provider_models(self, provider, models):
        return catalog.replace_provider_models(self, provider, models)

    @staticmethod
    def _reap(conn):
        return conn.execute("""UPDATE analysis_backend.jobs SET status='timed_out',stage='finished',
            finished_at=clock_timestamp(),error_code='WORKER_LEASE_EXPIRED'
            WHERE status IN ('reserved','running') AND
                  (lease_until <= clock_timestamp() OR hard_deadline <= clock_timestamp()) RETURNING id""").fetchall()

    def reap(self):
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(710191)")
            return self._reap(conn)

    def reserve(self, user_id: UUID, key: UUID, payload: StartAnalysis):
        digest = hashlib.sha256(
            json.dumps(payload.model_dump(mode="json"), sort_keys=True).encode()
        ).hexdigest()
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(710191)")
            self._reap(conn)
            old = conn.execute(
                "SELECT * FROM analysis_backend.jobs WHERE user_id=%s AND request_key=%s",
                (user_id, key),
            ).fetchone()
            if old:
                if old["request_hash"] != digest:
                    raise AnalysisServiceError("IDEMPOTENCY_CONFLICT")
                return old, False
            bindings = []
            if payload.auth_type == "personal_chatgpt":
                self.settings.require_personal_owner(user_id)
                allowed = {item["id"] for item in self._catalog_models(conn, "chatgpt")}
                if payload.quick_model not in allowed or payload.deep_model not in allowed:
                    raise AnalysisServiceError("MODEL_NOT_ALLOWED")
                model_settings = {
                    "quick": {"provider": "chatgpt", "model": payload.quick_model},
                    "deep": {"provider": "chatgpt", "model": payload.deep_model},
                }
            else:
                model_settings = {}
                for tier in ("quick", "deep"):
                    selection = getattr(payload.models, tier)
                    connection = conn.execute(
                        "SELECT provider FROM analysis_backend.connections WHERE user_id=%s AND id=%s AND status='active' FOR SHARE",
                        (user_id, selection.connection_id),
                    ).fetchone()
                    if not connection:
                        raise AnalysisServiceError("CONNECTION_NOT_FOUND")
                    provider = connection["provider"]
                    if provider == "chatgpt" or selection.model not in self.settings.allowed_models.get(provider, ()):
                        raise AnalysisServiceError("MODEL_NOT_ALLOWED")
                    model_settings[tier] = {"provider": provider, "model": selection.model}
                    bindings.append((tier, selection.connection_id))
            # Initial feature is US stocks, with SPY as the explicit benchmark.
            # No ticker/catalog mutations and no arbitrary asset assumptions.
            instrument = conn.execute(
                "SELECT id FROM public.instruments WHERE market='NASDAQ100' AND asset_type='stock' AND is_active AND symbol=%s",
                (payload.request.ticker,),
            ).fetchone()
            if not instrument:
                raise AnalysisServiceError("INSTRUMENT_NOT_SUPPORTED")
            n = conn.execute(
                "SELECT count(*) AS n FROM analysis_backend.jobs WHERE user_id=%s AND created_at >= date_trunc('day',clock_timestamp() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'",
                (user_id,),
            ).fetchone()["n"]
            if n >= self.settings.daily_analysis_limit:
                raise AnalysisServiceError("DAILY_ANALYSIS_LIMIT")
            active = conn.execute(
                "SELECT count(*) AS n FROM analysis_backend.jobs WHERE status IN ('reserved','running')"
            ).fetchone()["n"]
            if active >= self.settings.max_active_analyses:
                raise AnalysisServiceError("CAPACITY_FULL", retryable=True)
            row = conn.execute(
                """INSERT INTO analysis_backend.jobs
                (id,user_id,request_key,request_hash,request,model_settings,auth_type,status,lease_until,hard_deadline)
                VALUES(%s,%s,%s,%s,%s,%s,%s,'reserved',clock_timestamp()+make_interval(secs => %s),
                       clock_timestamp()+make_interval(secs => %s)) RETURNING *""",
                (
                    uuid4(),
                    user_id,
                    key,
                    digest,
                    Jsonb(payload.request.model_dump(mode="json")),
                    Jsonb(model_settings),
                    payload.auth_type,
                    self.settings.lease_seconds,
                    self.settings.hard_timeout_seconds,
                ),
            ).fetchone()
            for tier, connection_id in bindings:
                conn.execute(
                    "INSERT INTO analysis_backend.job_model_bindings(user_id,job_id,tier,connection_id) VALUES (%s,%s,%s,%s)",
                    (user_id, row["id"], tier, connection_id),
                )
            return row, True

    def execution_bindings(self, user_id, job_id):
        with self.transaction() as conn:
            return conn.execute(
                """SELECT b.tier,c.* FROM analysis_backend.job_model_bindings b
                JOIN analysis_backend.connections c ON c.user_id=b.user_id AND c.id=b.connection_id
                WHERE b.user_id=%s AND b.job_id=%s AND c.status='active' ORDER BY b.tier""",
                (user_id, job_id),
            ).fetchall()

    def next_reserved(self):
        """Discovery only; claim() is the atomic, exactly-one ownership gate.

        A committed reservation is discoverable after an API restart. Expired
        reservations are not restarted with the same idempotency key.
        """
        with self.transaction() as conn:
            row = conn.execute(
                """SELECT id FROM analysis_backend.jobs WHERE status='reserved'
                AND lease_until>clock_timestamp() AND hard_deadline>clock_timestamp()
                AND (auth_type='api_key' OR (%s AND user_id=%s::uuid))
                ORDER BY created_at,id LIMIT 1""",
                (self.settings.personal_chatgpt_enabled, self.settings.personal_user_id),
            ).fetchone()
        return row["id"] if row else None

    def dispatch_failed(self, user_id, job_id):
        with self.transaction() as conn:
            conn.execute(
                "UPDATE analysis_backend.jobs SET status='failed',stage='finished',finished_at=clock_timestamp(),error_code='DISPATCH_FAILED' WHERE user_id=%s AND id=%s AND status='reserved'",
                (user_id, job_id),
            )

    def job(self, user_id, job_id):
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM analysis_backend.jobs WHERE user_id=%s AND id=%s", (user_id, job_id)
            ).fetchone()
        if not row:
            raise AnalysisServiceError("ANALYSIS_NOT_FOUND")
        return row

    def history(self, user_id, limit, offset):
        with self.transaction() as conn:
            count = conn.execute(
                "SELECT count(*) AS n FROM analysis_backend.jobs WHERE user_id=%s", (user_id,)
            ).fetchone()["n"]
            rows = conn.execute(
                "SELECT * FROM analysis_backend.jobs WHERE user_id=%s ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s",
                (user_id, limit, offset),
            ).fetchall()
        return rows, count

    def report_is_referenced(self, user_id, job_id, path):
        # Wait for any uncertain finalization transaction to end before deciding
        # whether its upload is unreferenced. DB failure means "do not delete".
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT report_path FROM analysis_backend.jobs WHERE user_id=%s AND id=%s FOR UPDATE",
                (user_id, job_id),
            ).fetchone()
            return bool(row and row["report_path"] == path)

    def orphan_reports(self, cutoff):
        with self.transaction() as conn:
            return conn.execute(
                """SELECT o.name FROM storage.objects o
                WHERE o.bucket_id='analysis-reports' AND o.created_at<%s
                AND NOT EXISTS(SELECT 1 FROM analysis_backend.jobs j WHERE j.report_path=o.name)
                ORDER BY o.created_at,o.id LIMIT 500""",
                (cutoff,),
            ).fetchall()

    def claim(self, job_id):
        token = uuid4()
        with self.transaction() as conn:
            row = conn.execute(
                """UPDATE analysis_backend.jobs SET status='running',stage='analysis',
                started_at=clock_timestamp(),lease_token=%s,
                lease_until=least(hard_deadline,clock_timestamp()+make_interval(secs => %s))
                WHERE id=%s
                AND (auth_type='api_key' OR (%s AND user_id=%s::uuid))
                AND status='reserved' AND lease_until>clock_timestamp()
                AND hard_deadline>clock_timestamp() RETURNING *""",
                (
                    token,
                    self.settings.lease_seconds,
                    job_id,
                    self.settings.personal_chatgpt_enabled,
                    self.settings.personal_user_id,
                ),
            ).fetchone()
        if not row:
            raise AnalysisServiceError("WORKER_CLAIM_REJECTED")
        return row

    def heartbeat(self, user_id, job_id, token, stage="analysis"):
        if stage not in ("analysis", "persisting"):
            raise ValueError("INVALID_STAGE")
        with self.transaction() as conn:
            return bool(
                conn.execute(
                    """UPDATE analysis_backend.jobs SET
                lease_until=least(hard_deadline,clock_timestamp()+make_interval(secs => %s)),stage=%s
                WHERE user_id=%s AND id=%s AND lease_token=%s AND status='running'
                AND lease_until>clock_timestamp() AND hard_deadline>clock_timestamp() RETURNING id""",
                    (self.settings.lease_seconds, stage, user_id, job_id, token),
                ).fetchone()
            )

    def lease_alive(self, user_id, job_id, token):
        with self.transaction() as conn:
            return bool(
                conn.execute(
                    "SELECT id FROM analysis_backend.jobs WHERE user_id=%s AND id=%s AND lease_token=%s AND status='running' AND lease_until>clock_timestamp() AND hard_deadline>clock_timestamp()",
                    (user_id, job_id, token),
                ).fetchone()
            )

    def finish(
        self,
        user_id,
        job_id,
        token,
        *,
        report_path=None,
        digest=None,
        decision=None,
        report=None,
        status="failed",
        code=None,
    ):
        if status not in ("success", "partial", "failed", "timed_out"):
            raise ValueError("INVALID_STATUS")
        with self.transaction() as conn:
            row = conn.execute(
                """UPDATE analysis_backend.jobs SET status=%s,stage='finished',
                finished_at=clock_timestamp(),report_path=%s,report_sha256=%s,error_code=%s
                WHERE user_id=%s AND id=%s AND lease_token=%s AND status='running'
                AND lease_until>clock_timestamp() AND hard_deadline>clock_timestamp() RETURNING id""",
                (status, report_path, digest, code, user_id, job_id, token),
            ).fetchone()
            if not row:
                raise AnalysisServiceError("WORKER_LEASE_LOST")
            if report is not None:
                from .repositories.live import save_report

                if (
                    report.analysis_id != job_id
                    or status not in {"partial", "success"}
                    or decision is not None
                ):
                    raise AnalysisServiceError("MEMORY_SCOPE_MISMATCH")
                save_report(conn, user_id, report, mobile=True)
            if decision is not None:
                if (
                    decision.user_id != user_id
                    or decision.analysis_id != job_id
                    or status != "success"
                ):
                    raise AnalysisServiceError("MEMORY_SCOPE_MISMATCH")
                self._save_memory(conn, decision)

    @staticmethod
    def _save_memory(conn, decision):
        safe = decision.model_copy(update={"decision": redact_text(decision.decision)})
        row = conn.execute(
            """INSERT INTO analysis_backend.memory
            (analysis_id,user_id,ticker,analysis_date,created_at,decision,next_evaluation_at)
            VALUES(%s,%s,%s,%s,%s,%s,greatest(clock_timestamp(),%s::date::timestamptz)+interval '5 days')
            ON CONFLICT(analysis_id) DO NOTHING RETURNING analysis_id""",
            (
                safe.analysis_id,
                safe.user_id,
                safe.ticker,
                safe.analysis_date,
                safe.created_at,
                Jsonb(safe.model_dump(mode="json")),
                safe.analysis_date,
            ),
        ).fetchone()
        if row:
            return True
        old = conn.execute(
            "SELECT decision FROM analysis_backend.memory WHERE user_id=%s AND analysis_id=%s",
            (safe.user_id, safe.analysis_id),
        ).fetchone()
        if not old or old["decision"] != safe.model_dump(mode="json"):
            raise AnalysisServiceError("MEMORY_IDEMPOTENCY_CONFLICT")
        return False
