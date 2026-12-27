"""One-shot engine for standalone analysis and the hosted worker."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import UUID, uuid4

from finbotagents.market_clock import analysis_market_day, application_day, market_clock
from finbotagents.memory.central import build_report

from .config import build_graph_config
from .errors import AnalysisServiceError, classify_error
from .memory import BoundMemory, LiveMemory
from .models import AnalysisRequest, AnalysisResult, ServiceSettings
from .normalize import normalize_result

logger = logging.getLogger(__name__)


def _graph_factory(**kwargs):
    from .graph import HeadlessTradingGraph

    return HeadlessTradingGraph(**kwargs)


class AnalysisEngine:
    def __init__(
        self, *, settings: ServiceSettings, memory: LiveMemory | None = None, graph_factory=None
    ):
        self.settings = settings
        self.memory = memory
        self.graph_factory = graph_factory or _graph_factory

    def run(
        self, request: AnalysisRequest, *, user_id: UUID, analysis_id: UUID | None = None
    ) -> AnalysisResult:
        # Identity must come from a trusted caller; the local CLI is not an auth
        # server. A future HTTP adapter must verify JWTs before calling here.
        if not isinstance(user_id, UUID) or (
            analysis_id is not None and not isinstance(analysis_id, UUID)
        ):
            raise AnalysisServiceError("INVALID_TRUSTED_IDENTITY")
        analysis_id = analysis_id or uuid4()
        started_at = datetime.now(UTC)
        started_clock = monotonic()
        live = request.analysis_date == application_day(started_at)
        trade_date = analysis_market_day(request.analysis_date, started_at)
        bound = None
        if self.memory is not None:
            self.memory.report = None
            if live:
                bound = BoundMemory(
                    self.memory,
                    user_id,
                    request.ticker,
                    started_at,
                    self.settings.memory_context_chars,
                )
        try:
            with (
                market_clock("stock", started_at, requested=request.analysis_date),
                TemporaryDirectory(prefix=f"ta-analysis-{analysis_id}-") as directory,
            ):
                from pathlib import Path

                config = build_graph_config(request, self.settings, Path(directory))
                graph = self.graph_factory(config=config, analysts=request.analysts, memory=bound)
                state, _signal = graph.propagate(request.ticker, trade_date.isoformat())
                result = normalize_result(
                    state=state,
                    request=request,
                    settings=self.settings,
                    analysis_id=analysis_id,
                    started_at=started_at,
                    finished_at=datetime.now(UTC),
                    duration_seconds=monotonic() - started_clock,
                    data_sources={
                        **config.get("data_vendors", {}),
                        **config.get("tool_vendors", {}),
                    },
                )
                if getattr(graph, "memory_read_failed", False):
                    result = result.model_copy(
                        update={
                            "warning_codes": result.warning_codes + ("MEMORY_READ_UNAVAILABLE",)
                        }
                    )
            if bound is not None:
                self.memory.report = build_report(
                    state, config, analysis_id, started_at, result=result
                )
                result = result.model_copy(update={"memory_saved": True})
            logger.info(
                "analysis_finished analysis_id=%s quality=%s duration=%.2f",
                analysis_id,
                result.quality,
                result.duration_seconds,
            )
            return result
        except AnalysisServiceError:
            raise
        except Exception as exc:
            logger.error(
                "analysis_failed analysis_id=%s error_type=%s", analysis_id, type(exc).__name__
            )
            raise classify_error(exc) from None
