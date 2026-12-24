"""Map real graph fields to twelve cards without another LLM or invented text."""

from __future__ import annotations

import json
import re
from datetime import datetime
from uuid import UUID

from finbotagents import __version__
from finbotagents.agents.rating import RATINGS_5_TIER, parse_rating
from finbotagents.agents.schemas import TradePlan
from finbotagents.market_clock import analysis_market_day
from finbotagents.report_quality import evidence_statuses, report_quality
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
        "Risk değerlendirmesi",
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
        "Risk assessment",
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


def _text(value) -> str | None:
    return redact_text(value.strip()) if isinstance(value, str) and value.strip() else None


def _summary(decision: str) -> str | None:
    # Extract supported summary headers without fabricating a replacement.
    match = re.search(
        r"(?ims)^\s*\*\*(?:Decisive Evidence|Executive Summary)\*\*\s*:\s*(.*?)"
        r"(?=^\s*\*\*[^\n]+\*\*\s*:|\Z)",
        decision,
    )
    return _text(match.group(1)) if match else None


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
    explicit = state.get("final_rating")
    parsed = parse_rating(decision)
    rating = explicit if explicit in RATINGS_5_TIER else parsed
    warnings = []
    if explicit not in (None, "REVIEW", *RATINGS_5_TIER):
        warnings.append("INVALID_EXPLICIT_RATING")
        rating = "REVIEW"
    if explicit == "REVIEW" or (explicit in RATINGS_5_TIER and parsed not in (explicit, "REVIEW")):
        rating = "REVIEW"
        warnings.append("RATING_REQUIRES_REVIEW")
    trade = _text(state.get("trader_investment_plan"))
    action_match = re.search(
        r"(?im)^\s*(?:[-*]\s+)?Action\s*:\s*(Buy|Hold|Sell)\b", (trade or "").replace("**", "")
    )
    action = action_match.group(1).title() if action_match else None
    plan = None
    if raw_plan := state.get("trader_proposal"):
        plan = TradePlan.model_validate(raw_plan)
        plan = plan.model_copy(update={
            "timing_reasoning": redact_text(plan.timing_reasoning),
            "trigger_condition": _text(plan.trigger_condition),
        })
        action = plan.action.value
    if action is None:
        warnings.append("TRADE_ACTION_UNPARSEABLE")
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
        ("executive_summary", _summary(decision), {}),
        ("technical", _text(state.get("market_report")), {}),
        ("fundamentals", _text(state.get("fundamentals_report")), {}),
        ("news", _text(state.get("news_report")), {}),
        ("macro", _text(state.get("macro_report")), {}),
        ("bull", _text(debate.get("bull_history")), {}),
        ("bear", _text(debate.get("bear_history")), {}),
        (
            "trade_plan",
            trade,
            {"research_manager": text} if (text := _text(state.get("investment_plan"))) else {},
        ),
        ("risk", None, {}),
        ("final_assessment", redact_text(decision), {}),
        ("provenance", redact_text(provenance), {}),
        ("disclaimer", DISCLAIMER[request.language], {}),
    ]
    sections = tuple(
        ReportSection(code=code, title=title, content_markdown=text, parts=parts)
        for (code, text, parts), title in zip(values, TITLES[request.language], strict=True)
    )
    requested = {
        "market": "technical",
        "fundamentals": "fundamentals",
        "news": "news",
        "macro": "macro",
    }
    required = {requested[key] for key in request.analysts} | {
        "bull",
        "bear",
        "trade_plan",
        "executive_summary",
    }
    for section in sections:
        if section.code in required and section.content_markdown is None:
            warnings.append(f"MISSING_SECTION_{section.code.upper()}")
    if not state.get("investment_plan"):
        warnings.append("MISSING_RESEARCH_PLAN")
    for name, status in evidence_statuses(state, request.analysts).items():
        if name + "_key_findings" in state and status not in {"available", "partial"}:
            warnings.append(f"UNAVAILABLE_EVIDENCE_{name.upper()}")
    quality = report_quality(
        state, request.analysts, review=rating == "REVIEW" or action is None, warnings=warnings
    )
    rows = state.get("agent_stats")
    return AnalysisResult(
        statistics=overview(rows, state.get("statistics_metadata") or {}) if rows else None,
        analysis_id=analysis_id,
        ticker=request.ticker,
        analysis_date=request.analysis_date,
        analysis_horizon=request.analysis_horizon,
        final_rating=rating,
        trade_action=action,
        trader_proposal=plan,
        quality=quality,
        sections=sections,
        effective_config=config,
        upstream_version=__version__,
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=max(0, duration_seconds),
        warning_codes=tuple(warnings),
    )
