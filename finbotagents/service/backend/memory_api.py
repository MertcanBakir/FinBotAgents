"""The device credential is accepted only by these two endpoints."""

import hashlib
import hmac
from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Header, Query
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import AwareDatetime

from finbotagents.horizons import AnalysisHorizon
from finbotagents.memory.central import Asset, LiveReport, clean, market_day

from ..errors import AnalysisServiceError
from ..models import validate_ticker
from .repositories.live import read_context, save_report


def register(app, repository, bearer):
    def device(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        settings = repository.settings
        expected = settings.cli_memory_key_hash
        owner = settings.personal_user_id
        if (
            not expected
            or not owner
            or not credentials
            or not hmac.compare_digest(
                hashlib.sha256(credentials.credentials.encode()).hexdigest(), expected
            )
        ):
            raise AnalysisServiceError("AUTHENTICATION_REQUIRED")
        repository.throttle(owner, "cli_memory")
        return owner

    Owner = Annotated[UUID, Depends(device)]

    @app.get("/v1/memory/context")
    def context(
        owner: Owner,
        ticker: str,
        horizon: AnalysisHorizon,
        analysis_date: date,
        asset_type: Asset = "stock",
        as_of: AwareDatetime | None = None,
        sector: Annotated[str | None, Query(max_length=256)] = None,
    ):
        now = datetime.now(UTC)
        cutoff = min(as_of, now) if as_of else now
        if analysis_date != market_day(now, asset_type) or analysis_date != market_day(
            cutoff, asset_type
        ):
            raise AnalysisServiceError("INVALID_REQUEST")
        try:
            symbol = validate_ticker(ticker)
        except ValueError:
            raise AnalysisServiceError("INVALID_REQUEST") from None
        data = read_context(
            repository,
            user_id=owner,
            ticker=symbol,
            horizon=horizon,
            asset_type=asset_type,
            sector=sector,
            as_of=cutoff,
        )
        return {"owner_id": owner, "context": data}

    @app.post("/v1/memory/analyses")
    def submit(
        owner: Owner,
        report: LiveReport,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
        expected_owner: Annotated[UUID, Header(alias="X-Memory-Owner")],
    ):
        if expected_owner != owner:
            raise AnalysisServiceError("ACCESS_DENIED")
        if report.analysis_id != key:
            raise AnalysisServiceError("IDEMPOTENCY_CONFLICT")
        safe = LiveReport.model_validate(clean(report.model_dump(mode="json")))
        with repository.transaction() as conn:
            created = save_report(conn, owner, safe)
        return {"analysis_id": key, "replayed": not created}
