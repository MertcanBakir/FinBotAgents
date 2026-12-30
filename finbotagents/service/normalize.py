"""Map real graph fields to twelve cards without another LLM or invented text."""

from __future__ import annotations

import json
import re
from datetime import datetime
from uuid import UUID

from finbotagents import __version__
from finbotagents.market_clock import analysis_market_day
from finbotagents.report_quality import assess_report
from finbotagents.statistics_report import overview

from .config import effective_config
from .errors import AnalysisServiceError, redact_text
from .models import AnalysisRequest, AnalysisResult, ReportSection, ServiceSettings

TITLES = {
    "tr": (
        "Yönetici özeti",
        "Teknik analiz",
        "Temel analiz",
        "Haber analizi",
        "Makroekonomik analiz",
        "Boğa görüşü",
        "Ayı görüşü",
        "İşlem planı",
        "Nihai değerlendirme",
        "Kullanılan veri ve modeller",
        "Yasal uyarı",
    ),
    "en": (
        "Executive summary",
        "Technical analysis",
        "Fundamentals",
        "News",
        "Macro",
        "Bull case",
        "Bear case",
        "Trade plan",
        "Final assessment",
        "Data and models",
        "Disclaimer",
    ),
}
DISCLAIMER = {
    "tr": "Bu içerik yapay zekâ tarafından üretilmiştir; hata veya eksik veri içerebilir. "
    "Kişiye özel yatırım tavsiyesi değildir. Geçmiş sonuçlar gelecek performansı garanti etmez.",
    "en": "AI-generated research may contain errors or missing data. It is not personalized "
    "investment advice. Past outcomes do not guarantee future performance.",
}


def _v1_sections(values, language):
    """Preserve the deprecated ninth slot only in the version-1 wire format."""
    sections = []
    for (code, text, parts), title in zip(values, TITLES[language], strict=True):
        if code == "final_assessment":
            legacy_title = "Risk değerlendirmesi" if language == "tr" else "Risk assessment"
            sections.append(ReportSection(code="risk", title=legacy_title))
        sections.append(ReportSection(code=code, title=title, content_markdown=text, parts=parts))
    return tuple(sections)


def _text(value) -> str | None:
    return redact_text(value.strip()) if isinstance(value, str) and value.strip() else None


def normalize_result(
    *,
    state: dict,
    request: AnalysisRequest,
    settings: ServiceSettings,
    analysis_id: UUID,
    started_at: datetime,
    finished_at: datetime,
    duration_seconds: float,
    data_sources: dict | None = None,
) -> AnalysisResult:
    trade_date = analysis_market_day(request.analysis_date, started_at)
    decision = _text(state.get("final_trade_decision"))
    if not decision:
        raise AnalysisServiceError("MISSING_FINAL_DECISION")
    if (
        state.get("company_of_interest") != request.ticker
        or str(state.get("trade_date")) != trade_date.isoformat()
    ):
        raise AnalysisServiceError("RESULT_IDENTITY_MISMATCH")
    assessment = assess_report(state, request.analysts)
    plan = assessment.plan
    if plan is not None:
        plan = plan.model_copy(update={
            "timing_reasoning": redact_text(plan.timing_reasoning),
            "trigger_condition": _text(plan.trigger_condition),
        })
    debate = state.get("investment_debate_state") or {}
    config = effective_config(request, settings)
    provenance = json.dumps(
        {
            "finbotagents_version": __version__,
            "analysis_date": request.analysis_date.isoformat(),
            "market_date": trade_date.isoformat(),
            "analysis_horizon": request.analysis_horizon,
            "configuration": config.model_dump(mode="json"),
            "configured_data_sources": {
                key: value
                for key, value in (data_sources or {}).items()
                if isinstance(key, str)
                and re.fullmatch(r"[a-z_]{1,80}", key)
                and isinstance(value, str)
                and re.fullmatch(r"[a-z_, -]{1,120}", value)
            },
            "data_freshness": "not_independently_verified",
        },
        ensure_ascii=False,
    )
    values = [
        ("executive_summary", _text(assessment.summary), {}),
        ("technical", _text(state.get("market_report")), {}),
        ("fundamentals", _text(state.get("fundamentals_report")), {}),
        ("news", _text(state.get("news_report")), {}),
        ("macro", _text(state.get("macro_report")), {}),
        ("bull", _text(debate.get("bull_history")), {}),
        ("bear", _text(debate.get("bear_history")), {}),
        (
            "trade_plan",
            _text(state.get("trader_investment_plan")),
            {"research_manager": text} if (text := _text(state.get("investment_plan"))) else {},
        ),
        ("final_assessment", redact_text(decision), {}),
        ("provenance", redact_text(provenance), {}),
        ("disclaimer", DISCLAIMER[request.language], {}),
    ]
    sections = _v1_sections(values, request.language)
    rows = state.get("agent_stats")
    return AnalysisResult(
        statistics=overview(rows, state.get("statistics_metadata") or {}) if rows else None,
        analysis_id=analysis_id,
        ticker=request.ticker,
        analysis_date=request.analysis_date,
        analysis_horizon=request.analysis_horizon,
        final_rating=assessment.rating,
        trade_action=assessment.action,
        trader_proposal=plan,
        quality=assessment.quality,
        sections=sections,
        effective_config=config,
        upstream_version=__version__,
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=max(0, duration_seconds),
        warning_codes=assessment.warnings,
    )
