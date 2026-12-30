"""Live report contract. Evaluation fields are never accepted from a producer."""

from datetime import UTC, date, datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from finbotagents import __version__
from finbotagents.agents.rating import run_rating
from finbotagents.agents.schemas import ResearchPlan, TradePlan
from finbotagents.horizons import HORIZON_CONFIG, AnalysisHorizon
from finbotagents.market_clock import market_day as market_day
from finbotagents.memory.limits import MAX_CENTRAL_CONTEXT_CHARS
from finbotagents.report_quality import assess_report, evidence_statuses
from finbotagents.service.errors import redact_text
from finbotagents.service.models import Analyst, Contract, Rating, validate_ticker

Asset = Literal["stock", "crypto"]
Status = Literal["PENDING", "EVALUATING", "EVALUATED", "RETRY", "FAILED", "EXCLUDED"]


class Context(Contract):
    text: str = Field(default="", max_length=MAX_CENTRAL_CONTEXT_CHARS)
    count: int = Field(default=0, ge=0, le=8)


def _format_memory_record(row: dict) -> str:
    def field(key):
        return str(row[key]) if row[key] is not None else "n/a"

    text = (
        f"{row['ticker']} | {row['analysis_date']} | {row['analysis_horizon']} | {row['research_rating']}\n"
        f"Return (%) {field('stock_return_pct')}, alpha (pp) {field('alpha_pct')}, direction {field('directional_result')}, relative {field('relative_result')}\n"
        f"Trader {field('action')}, plan outcome {field('evaluation_result')}\n"
        f"Prior evidence: {field('evidence')[:340]}\nObservation: {field('evaluation_summary')[:350]}"
    )
    return redact_text(text)[:980]


def build_memory_context(rows: list[dict], max_chars: int = MAX_CENTRAL_CONTEXT_CHARS) -> Context:
    """Keep the query order and count only records visible within the text budget."""
    budget = min(max_chars, MAX_CENTRAL_CONTEXT_CHARS)
    text = ""
    count = 0
    for row in rows:
        if text:
            text += "\n\n"
        if len(text) >= budget:
            break
        text += _format_memory_record(row)
        count += 1
    return Context(text=text[:budget], count=count)


class ProviderCounters(Contract):
    accesses: dict[str, int]
    outcomes: dict[str, Literal["received", "empty", "unavailable", "skipped"]]


class Statistics(Contract):
    quick_provider: str
    quick_model: str
    deep_provider: str
    deep_model: str
    research_depth: int = Field(ge=1, le=5)
    selected_analysts: tuple[Analyst, ...] = Field(min_length=1, max_length=4)
    language: str
    duration_seconds: float = Field(ge=0, allow_inf_nan=False)
    pre_analysis_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    graph_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    memory_records_used: int = Field(ge=0, le=8)
    memory_context_chars: int = Field(ge=0, le=MAX_CENTRAL_CONTEXT_CHARS)
    agent_stats: dict[str, dict[str, int]]
    provider_stats: dict[str, ProviderCounters]
    # Existing queued reports include this field in their submission hash.
    resumed: bool = False

    def columns(self):
        result = self.model_dump(mode="json", exclude={"resumed"})
        for field in (
            "input_tokens",
            "output_tokens",
            "llm_calls",
            "usage_missing",
            "data_access_count",
            "error_count",
        ):
            counts = [a[field] for a in self.agent_stats.values()]
            if any(x < 0 for x in counts) or sum(counts) > 2**31 - 1:
                raise ValueError("Invalid counters")
            result[field] = sum(counts)
        result["usage_complete"] = (
            not self.resumed and result["usage_missing"] == 0 and result["llm_calls"] > 0
        )
        return result


class LiveReport(Contract):
    analysis_id: UUID
    ticker: str
    analysis_date: date
    analysis_horizon: AnalysisHorizon
    created_at: AwareDatetime
    asset_type: Asset
    sector: str | None = Field(default=None, max_length=256)
    currency: str | None = Field(default=None, max_length=24)
    finbotagents_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=32)
    report_quality: Literal["complete", "partial", "needs_review"]
    research_rating: Rating
    research_plan: ResearchPlan | None
    final_decision: str = Field(min_length=1, max_length=40000)
    evidence_statuses: dict[str, str]
    trader_proposal: TradePlan | None
    statistics: Statistics

    @model_validator(mode="after")
    def validate_record(self):
        if (
            validate_ticker(self.ticker) != self.ticker
            or market_day(self.created_at, self.asset_type) != self.analysis_date
        ):
            raise ValueError("Not a live report")
        if self.created_at > datetime.now(UTC):
            raise ValueError("Future timestamp")
        plan = self.trader_proposal
        if plan and plan.reference_date and plan.reference_date > self.analysis_date:
            raise ValueError("Future reference")
        try:
            self.statistics.columns()
        except KeyError as exc:
            raise ValueError("Incomplete counters") from exc
        return self

    @property
    def exclusion(self):
        if self.report_quality != "complete":
            return self.report_quality
        if (
            run_rating({
                "final_rating": self.research_rating,
                "final_trade_decision": self.final_decision,
            }) == "REVIEW"
            or not self.research_plan
            or self.research_plan.recommendation != self.research_rating
        ):
            return "invalid_research"
        if not self.trader_proposal or not self.trader_proposal.reference_price:
            return "missing_reference"
        if any(
            self.evidence_statuses.get(a) not in {"available", "partial"}
            for a in self.statistics.selected_analysts
        ):
            return "missing_evidence"
        return None

    @property
    def target_days(self):
        return HORIZON_CONFIG[self.analysis_horizon]["target_days"]

    @property
    def status(self) -> Status:
        return "EXCLUDED" if self.exclusion else "PENDING"


def build_report(state, config, analysis_id, created_at, *, result=None):
    """Keep aggregate counters only. Never transmit prompts, credentials or local paths."""
    rows = state.get("agent_stats") or []
    meta = state.get("statistics_metadata") or {}
    stats = {}
    providers = {}
    for row in rows:
        stats[row["agent"]] = {
            "input_tokens": row["tokens_in"],
            "output_tokens": row["tokens_out"],
            "llm_calls": row["llm_calls"],
            "usage_missing": row["usage_missing"],
            "error_count": row["errors"],
            "data_access_count": sum(row["data_accesses"].values()),
        }
        providers[row["agent"]] = {
            "accesses": row["data_accesses"],
            "outcomes": row.get("data_outcomes", {}),
        }
    if result is None:
        selected = tuple(state.get("selected_analysts") or ())
        assessment = assess_report(state, selected)
        rating, quality = assessment.rating, assessment.quality
    else:
        selected = result.effective_config.analysts
        rating, quality = result.final_rating, result.quality
    statuses = evidence_statuses(state, selected)
    market = state.get("market_key_findings") or {}
    provider = config["llm_provider"]
    info = Statistics(
        quick_provider=config.get("quick_think_provider") or provider,
        quick_model=config["quick_think_llm"],
        deep_provider=config.get("deep_think_provider") or provider,
        deep_model=config["deep_think_llm"],
        research_depth=config["max_debate_rounds"],
        selected_analysts=selected,
        language=config["output_language"],
        duration_seconds=result.duration_seconds if result else meta.get("total_seconds") or 0,
        pre_analysis_seconds=meta.get("pre_analysis_seconds"),
        graph_seconds=meta.get("graph_seconds"),
        memory_records_used=state.get("memory_records_used", 0),
        memory_context_chars=len(state.get("past_context") or ""),
        agent_stats=stats,
        provider_stats=providers,
    )
    report = LiveReport(
        analysis_id=analysis_id,
        created_at=created_at,
        ticker=state["company_of_interest"].upper(),
        analysis_date=state["trade_date"],
        analysis_horizon=state["analysis_horizon"],
        asset_type=state.get("asset_type", "stock"),
        sector=(state.get("instrument_identity") or {}).get("sector"),
        currency=market.get("currency")
        or (state.get("instrument_identity") or {}).get("quote_currency"),
        finbotagents_version=__version__,
        report_quality=quality,
        research_rating=rating,
        research_plan=state.get("research_plan"),
        final_decision=state["final_trade_decision"],
        evidence_statuses=statuses,
        trader_proposal=state.get("trader_proposal"),
        statistics=info,
    )
    return LiveReport.model_validate(clean(report.model_dump(mode="json")))


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return redact_text(value) if isinstance(value, str) else value
