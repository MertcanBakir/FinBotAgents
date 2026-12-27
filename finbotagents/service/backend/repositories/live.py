"""One transaction per report. The authenticated caller supplies its scope."""

import hashlib
import json
from datetime import datetime
from uuid import UUID

from psycopg import sql
from psycopg.types.json import Jsonb

from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.memory.central import Context, LiveReport
from finbotagents.memory.limits import MAX_CENTRAL_CONTEXT_CHARS
from finbotagents.memory.settlement import resolve_benchmark
from finbotagents.service.errors import AnalysisServiceError, redact_text


def _insert(conn, table, fields):
    # Keys come only from explicit maps or validated model field names.
    query = sql.SQL(
        "INSERT INTO analysis_backend.{} ({}) VALUES ({}) ON CONFLICT (analysis_id) DO NOTHING RETURNING analysis_id"
    ).format(
        sql.Identifier(table),
        sql.SQL(",").join(map(sql.Identifier, fields)),
        sql.SQL(",").join(sql.Placeholder() for _ in fields),
    )
    return conn.execute(query, tuple(fields.values())).fetchone()


def save_report(conn, user_id: UUID, report: LiveReport, *, mobile=False):
    common = {
        "analysis_id": report.analysis_id,
        "user_id": user_id,
        "created_at": report.created_at,
    }
    plan = report.trader_proposal
    decision = report.model_dump(mode="json", exclude={"statistics", "trader_proposal"})
    payload = json.dumps(report.model_dump(mode="json"), sort_keys=True, allow_nan=False).encode()
    decision["submission_hash"] = hashlib.sha256(payload).hexdigest()
    source = "mobile" if mobile else "cli"
    inserted = _insert(
        conn,
        "memory",
        dict(
            **common,
            job_id=report.analysis_id if mobile else None,
            ticker=report.ticker,
            analysis_date=report.analysis_date,
            analysis_horizon=report.analysis_horizon,
            target_trading_days=report.target_days,
            sector=report.sector,
            asset_type=report.asset_type,
            finbotagents_version=report.finbotagents_version,
            source=source,
            status=report.status,
            report_quality=report.report_quality,
            research_rating=report.research_rating,
            reference_price=plan.reference_price if plan else None,
            reference_date=plan.reference_date if plan else None,
            currency=report.currency,
            benchmark=resolve_benchmark(report.ticker, DEFAULT_CONFIG)
            if report.asset_type == "stock"
            else None,
            decision=Jsonb(decision),
            excluded_reason=report.exclusion,
        ),
    )
    if not inserted:
        old = conn.execute(
            "SELECT decision FROM analysis_backend.memory WHERE analysis_id=%s AND user_id=%s AND source=%s",
            (report.analysis_id, user_id, source),
        ).fetchone()
        if not old or old["decision"] != decision:
            raise AnalysisServiceError("IDEMPOTENCY_CONFLICT")
        return False
    if plan:
        _insert(conn, "trader_evaluations", common | plan.model_dump(mode="json"))
    stats = report.statistics.columns()
    for k in ("agent_stats", "provider_stats"):
        stats[k] = Jsonb(stats[k])
    _insert(conn, "analysis_stats", common | stats)
    return True


def read_context(
    repository, *, user_id, ticker, horizon, asset_type, sector, as_of: datetime, max_chars=MAX_CENTRAL_CONTEXT_CHARS
):
    """Deduplicate each ticker/day before applying independent 5/2/1 limits."""
    with repository.transaction() as conn:
        rows = conn.execute(
            """
            WITH candidates AS (
                SELECT m.analysis_id,m.ticker,m.analysis_date,m.analysis_horizon,m.research_rating,
                    m.decision->'research_plan'->>'decisive_evidence' AS evidence,
                    m.stock_return_pct,m.alpha_pct,m.evaluation_summary,m.resolved_at,
                    m.directional_result,m.relative_result,t.action,t.evaluation_result,
                    CASE WHEN m.ticker<>%(symbol)s THEN 3
                         WHEN m.analysis_horizon=%(horizon)s THEN 1 ELSE 2 END AS priority
                FROM analysis_backend.memory m
                LEFT JOIN analysis_backend.trader_evaluations t USING(user_id,analysis_id)
                WHERE m.user_id=%(owner)s AND m.status='EVALUATED' AND m.report_quality='complete'
                  AND m.asset_type=%(asset)s AND m.created_at<=%(cutoff)s AND m.resolved_at<=%(cutoff)s
                  AND (m.ticker=%(symbol)s OR (m.sector=%(sector)s AND m.analysis_horizon=%(horizon)s))
            ), daily AS (
                SELECT DISTINCT ON (ticker,analysis_date) * FROM candidates
                ORDER BY ticker,analysis_date,priority,resolved_at DESC,analysis_id
            ), ranked AS (
                SELECT *,row_number() OVER(PARTITION BY priority ORDER BY resolved_at DESC,analysis_id) AS rank
                FROM daily
            )
            SELECT * FROM ranked WHERE rank<=CASE priority WHEN 1 THEN 5 WHEN 2 THEN 2 ELSE 1 END
            ORDER BY priority,rank
            """,
            {
                "owner": user_id,
                "symbol": ticker,
                "horizon": horizon,
                "asset": asset_type,
                "sector": sector or None,
                "cutoff": as_of,
            },
        ).fetchall()
    blocks = []
    for row in rows:

        def field(key, r=row):
            return str(r[key]) if r[key] is not None else "n/a"

        text = (
            f"{row['ticker']} | {row['analysis_date']} | {row['analysis_horizon']} | {row['research_rating']}\n"
            f"Return (%) {field('stock_return_pct')}, alpha (pp) {field('alpha_pct')}, direction {field('directional_result')}, relative {field('relative_result')}\n"
            f"Trader {field('action')}, plan outcome {field('evaluation_result')}\n"
            f"Prior evidence: {field('evidence')[:340]}\nObservation: {field('evaluation_summary')[:350]}"
        )
        blocks.append(redact_text(text)[:980])
    budget = min(max_chars, MAX_CENTRAL_CONTEXT_CHARS)
    text = "\n\n".join(blocks)[:budget]
    return Context(
        text=text,
        count=sum(
            len("\n\n".join(blocks[:i])) + (2 if i else 0) < budget for i in range(len(blocks))
        ),
    )
