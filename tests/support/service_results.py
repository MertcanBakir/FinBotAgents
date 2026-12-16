"""Service result factory for worker tests."""

from datetime import UTC, datetime

from finbotagents.service.models import AnalysisRequest, ServiceSettings
from finbotagents.service.normalize import normalize_result
from tests.support.service_state import state


def worker_result(job_id):

    now = datetime.now(UTC)
    return normalize_result(
        state=state.__wrapped__(),
        request=AnalysisRequest(ticker="NVDA", analysis_date="2026-10-17", analysis_horizon="medium_3m"),
        settings=ServiceSettings(
            quick={"provider": "openai", "model": "gpt-5.6-sol"},
            deep={"provider": "openai", "model": "gpt-5.6-sol"},
        ),
        analysis_id=job_id,
        started_at=now,
        finished_at=now,
        duration_seconds=1,
    )

