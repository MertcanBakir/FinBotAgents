"""Pydantic schemas used by agents that produce structured output.

The framework's primary artifact is still prose: each agent's natural-language
reasoning is what users read in the saved markdown reports and what the
downstream agents read as context.  Structured output is layered onto the
two decision-making agents (Research Manager and Trader)
so that:

- Their outputs follow consistent section headers across runs and providers
- Each provider's native structured-output mode is used (json_schema for
  OpenAI/xAI, response_schema for Gemini, tool-use for Anthropic)
- Schema field descriptions become the model's output instructions, freeing
  the prompt body to focus on context and the rating-scale guidance
- A render helper turns the parsed Pydantic instance back into the same
  markdown shape the rest of the system already consumes, so display,
  central memory, and saved reports keep working unchanged
"""

from __future__ import annotations

import math
import re
from datetime import date
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from finbotagents.horizons import AnalysisHorizon, horizon_label


def _coerce_optional_float(value):
    """Accept absolute prices in either locale. Reject ambiguous grouped strings."""
    if isinstance(value, str):
        text = re.sub(r"^[$€£¥]\s*", "", value.strip())
        if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+\.[0-9]+", text):
            text = text.replace(",", "")
        elif re.fullmatch(r"[0-9]{1,3}(\.[0-9]{3})+,[0-9]+", text):
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", text):
            return None
        elif re.fullmatch(r"[0-9]+([.,][0-9]+)?", text):
            text = text.replace(",", ".")
        else:
            return None
        value = float(text)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 < value < math.inf else None


# ---------------------------------------------------------------------------
# Shared rating types
# ---------------------------------------------------------------------------


class TraderAction(StrEnum):
    """3-tier transaction direction used by the Trader.

    The Trader's job is to translate the Research Manager's investment plan
    into a concrete transaction proposal: should the desk execute a Buy, a
    Sell, or sit on Hold this round.
    """

    BUY = "Buy"
    HOLD = "Hold"
    SELL = "Sell"


# ---------------------------------------------------------------------------
# Research Manager
# ---------------------------------------------------------------------------


class ResearchRating(StrEnum):
    BUY = "Buy"
    HOLD = "Hold"
    SELL = "Sell"


class ResearchPlan(BaseModel):
    recommendation: ResearchRating
    decisive_evidence: str = Field(
        description="Decisive evidence and its mechanism over the selected horizon"
    )
    strongest_counterargument: str = Field(description="Strongest supported opposing claim")
    missing_or_unreliable_evidence: str
    invalidation_condition: str = Field(
        description="Observable development that invalidates the thesis"
    )


def render_research_plan(plan: ResearchPlan, *, include_recommendation: bool = True) -> str:
    sections = []
    if include_recommendation:
        sections.append(f"**Recommendation**: {plan.recommendation.value}")
    sections.extend(
        [
            f"**Decisive Evidence**: {plan.decisive_evidence}",
            f"**Strongest Counterargument**: {plan.strongest_counterargument}",
            f"**Missing or Unreliable Evidence**: {plan.missing_or_unreliable_evidence}",
            f"**Invalidation Condition**: {plan.invalidation_condition}",
        ]
    )
    return "\n\n".join(sections)


class ExecutionStatus(StrEnum):
    ACT_NOW = "act_now"
    CONDITIONAL = "conditional"
    WAIT = "wait"


class TraderProposal(BaseModel):
    execution_status: ExecutionStatus
    action: TraderAction
    trigger_condition: str | None = None
    timing_reasoning: str
    trigger_price: float | None = None
    trigger_rule: Literal["close_above", "close_below", "other"] | None = None
    sell_intent: Literal["exit", "short"] | None = None
    entry_price: float | None = None
    stop_loss: float | None = None

    @field_validator("trigger_price", "entry_price", "stop_loss", mode="before")
    @classmethod
    def normalize_price(cls, value):
        return _coerce_optional_float(value)

    @model_validator(mode="after")
    def require_trigger(self):
        if (
            self.execution_status == ExecutionStatus.CONDITIONAL
            and not (self.trigger_condition or "").strip()
        ):
            raise ValueError("Conditional proposals require a trigger")
        if (self.execution_status == ExecutionStatus.WAIT) != (self.action == TraderAction.HOLD):
            raise ValueError("Waiting requires Hold")
        return self


class TradePlan(TraderProposal):
    reference_price: float | None = Field(gt=0, allow_inf_nan=False)
    reference_date: date | None
    price_status: Literal["ready", "no_trade", "price_unavailable", "insufficient_data"]
    entry_source: Literal["trader", "reference_close", "trigger"] | None
    stop_source: Literal["trader", "zone", "atr"] | None

    @model_validator(mode="after")
    def validate_plan(self):
        if self.price_status == "price_unavailable":
            if self.reference_price is not None:
                raise ValueError("Unavailable prices cannot have a reference")
        elif self.reference_price is None or self.reference_date is None:
            raise ValueError("A dated reference close is required")
        if self.action == TraderAction.HOLD:
            if self.entry_price is not None or self.stop_loss is not None:
                raise ValueError("Hold cannot include execution levels")
            if self.price_status not in {"no_trade", "price_unavailable"}:
                raise ValueError("Hold cannot be marked executable")
        elif self.price_status == "no_trade":
            raise ValueError("Only Hold can use no_trade")
        if self.price_status == "ready":
            if not self.entry_price or not self.entry_source:
                raise ValueError("Missing planned entry or exit")
            if self.action == TraderAction.SELL and not self.sell_intent:
                raise ValueError("Sell requires an exit or short intent")
            if self.sell_intent != "exit":
                if not self.stop_loss or not self.stop_source:
                    raise ValueError("Missing protective stop")
                if self.action == TraderAction.BUY and self.stop_loss >= self.entry_price:
                    raise ValueError("Buy stop must be below entry")
                if self.sell_intent == "short" and self.stop_loss <= self.entry_price:
                    raise ValueError("Short stop must be above entry")
        return self


def render_trader_proposal(proposal: TraderProposal, language: str = "en") -> str:
    tr = language.strip().casefold() in {"tr", "turkish", "türkçe"}
    status = proposal.execution_status.value
    missing = "Insufficient data"
    unavailable = "Fiyat alınamadı" if tr else "Price unavailable"
    na = "Not applicable"
    hold = proposal.action == TraderAction.HOLD
    exit_only = proposal.action == TraderAction.SELL and proposal.sell_intent == "exit"

    def display(value):
        return f"{value:.2f}" if value >= 1 else str(value)

    lines = [f"**Execution Status**: {status}", f"**Action**: {proposal.action.value}"]
    if isinstance(proposal, TradePlan):
        lines.append(
            f"**Reference Price**: {display(proposal.reference_price) if proposal.reference_price else unavailable}"
        )
        if proposal.price_status in {"price_unavailable", "insufficient_data"}:
            lines.append("**Plan**: " + ("Eksik veri" if tr else "Incomplete data"))
    if proposal.execution_status == ExecutionStatus.CONDITIONAL:
        lines.append(f"**Trigger Condition**: {proposal.trigger_condition}")
    lines.append(f"**Timing Reasoning**: {proposal.timing_reasoning}")
    entry = (
        "No new trade"
        if hold
        else display(proposal.entry_price)
        if proposal.entry_price
        else missing
    )
    stop = (
        na if hold or exit_only else display(proposal.stop_loss) if proposal.stop_loss else missing
    )
    if isinstance(proposal, TradePlan):
        if proposal.entry_source == "reference_close":
            entry = f"{entry} (ref.)"
        if proposal.stop_source == "zone":
            stop = f"{stop} (zone)"
        elif proposal.stop_source == "atr":
            stop = f"{stop} (1 ATR)"
    label = (
        "Exit Price"
        if exit_only
        else "Planned Entry Price"
        if proposal.execution_status == ExecutionStatus.CONDITIONAL
        else "Entry Price"
    )
    lines.extend([f"**{label}**: {entry}", f"**Stop Loss**: {stop}"])
    return "\n\n".join(lines)


def render_final_decision(
    research: ResearchPlan, trader: TraderProposal, horizon: AnalysisHorizon, language: str = "en"
) -> str:
    return f"**Rating**: {research.recommendation.value}\n\n**Time Horizon**: {horizon_label(horizon, 'en')}\n\n{render_research_plan(research, include_recommendation=False)}\n\n{render_trader_proposal(trader, language)}"
