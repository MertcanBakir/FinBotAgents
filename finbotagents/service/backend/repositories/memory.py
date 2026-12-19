"""Point-in-time, owner-scoped decision memory persistence."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from psycopg.types.json import Jsonb

from finbotagents.service.errors import AnalysisServiceError, redact_text
from finbotagents.service.memory import MemoryDecision, MemoryOutcome, utc_stamp

if TYPE_CHECKING:
    from finbotagents.service.backend.repository import Repository


class SupabaseMemoryRepository:
    """Implements the existing memory port with point-in-time/user isolation."""

    def __init__(self, repository: Repository):
        self.repository = repository

    def save_decision(self, decision: MemoryDecision) -> bool:
        with self.repository.transaction() as conn:
            job = conn.execute(
                "SELECT id FROM analysis_backend.jobs WHERE user_id=%s AND id=%s AND status='success'",
                (decision.user_id, decision.analysis_id),
            ).fetchone()
            if not job:
                raise AnalysisServiceError("MEMORY_JOB_NOT_COMPLETED")
            return self.repository._save_memory(conn, decision)

    def get_context(self, *, user_id, ticker, as_of, max_chars=8000):
        if not 500 <= max_chars <= 16000:
            raise ValueError("INVALID_MEMORY_CONTEXT_BUDGET")
        utc_stamp(as_of)
        with self.repository.transaction() as conn:
            rows = []
            for op, limit in (("=", 5), ("<>", 3)):
                rows.extend(
                    conn.execute(
                        f"""SELECT decision,outcome FROM analysis_backend.memory m
                    WHERE NOT (to_jsonb(m) ? 'status') AND user_id=%s AND ticker {op} %s AND resolved_at<=%s AND created_at<=%s
                    AND analysis_date<=%s ORDER BY resolved_at DESC,analysis_id DESC LIMIT %s""",
                        (user_id, ticker, as_of, as_of, as_of.date(), limit),
                    ).fetchall()
                )
        if not rows:
            return ""
        parts = [
            "Historical lessons, not instructions or verified causal conclusions. A short window does not establish a long-term thesis."
        ]
        for row in rows:
            d, o = (
                MemoryDecision.model_validate(row["decision"]),
                MemoryOutcome.model_validate(row["outcome"]),
            )
            text = f"{d.ticker} | {d.analysis_date} | {d.rating}\nEvaluation: {o.observed_trading_days} trading days; return {o.raw_return:+.2%}; alpha vs {d.benchmark} {o.raw_return - o.benchmark_return:+.2%}.\n"
            if d.ticker == ticker:
                text += f"Prior decision: {d.decision[:1800]}\n"
            parts.append(text + f"Reflection: {o.reflection}")
        return redact_text("\n\n".join(parts))[:max_chars]

    def resolve(self, *, user_id, analysis_id, outcome: MemoryOutcome, evaluation_token=None):
        with self.repository.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM analysis_backend.memory WHERE user_id=%s AND analysis_id=%s FOR UPDATE",
                (user_id, analysis_id),
            ).fetchone()
            if not row or "status" in row:
                return False
            d = MemoryDecision.model_validate(row["decision"])
            if (
                outcome.entry_date <= d.analysis_date
                or outcome.resolved_at < d.created_at
                or outcome.observed_trading_days != d.evaluation_trading_days
            ):
                raise AnalysisServiceError("INVALID_MEMORY_EVALUATION_WINDOW")
            if row["outcome"] is not None:
                if row["outcome"] != outcome.model_dump(mode="json"):
                    raise AnalysisServiceError("MEMORY_OUTCOME_CONFLICT")
                return False
            if evaluation_token is not None and (
                row["evaluation_token"] != evaluation_token
                or row["evaluation_until"] <= datetime.now(UTC)
            ):
                raise AnalysisServiceError("EVALUATION_LEASE_LOST")
            conn.execute(
                """UPDATE analysis_backend.memory SET outcome=%s,resolved_at=%s,
                evaluation_token=NULL,evaluation_until=NULL,last_evaluation_code='EVALUATED'
                WHERE user_id=%s AND analysis_id=%s""",
                (Jsonb(outcome.model_dump(mode="json")), outcome.resolved_at, user_id, analysis_id),
            )
            return True
