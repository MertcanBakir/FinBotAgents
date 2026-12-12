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
  memory log, and saved reports keep working unchanged
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field, field_validator, model_validator

# LLMs sometimes write a placeholder string ("None", "N/A", ...) into an optional
# numeric field instead of omitting it. Coerce those to None so the structured
# call validates instead of erroring (#1058). Pydantic still parses real numeric
# strings ("189.5") to float.
_NULLISH_FLOAT = {"", "none", "n/a", "na", "null", "nil", "-", "tbd", "unknown"}


def _coerce_optional_float(value):
    """Normalise an LLM-written optional numeric field before validation.

    Three shapes show up in practice: a placeholder string ("None", "N/A") in
    place of an omitted value (#1058); a percentage where a price was asked for
    ("15%", #1288); and a human-formatted price ("$1,234.50"). A percentage
    cannot be salvaged into an absolute level -- reading "15%" as 15 would put a
    stop at $15 on a $600 stock -- so it is dropped like a placeholder, leaving
    one bad field to null out instead of failing the whole proposal. A formatted
    price is reduced to its number.

    Anything that is not a single number is dropped the same way. A range
    ("150-160") or a hedge ("around 150") would otherwise reach pydantic, fail
    validation, and discard the whole decision, losing every field the model got
    right along with the price.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.lower() in _NULLISH_FLOAT or text.endswith("%"):
        return None
    cleaned = text.replace(",", "").lstrip("$€£¥").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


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
    decisive_evidence: str = Field(description="Decisive evidence and its mechanism over the selected horizon")
    strongest_counterargument: str = Field(description="Strongest supported opposing claim")
    missing_or_unreliable_evidence: str
    invalidation_condition: str = Field(description="Observable development that invalidates the thesis")


def render_research_plan(plan: ResearchPlan, *, include_recommendation: bool = True) -> str:
    sections = []
    if include_recommendation:
        sections.append(f"**Recommendation**: {plan.recommendation.value}")
    sections.extend([
        f"**Decisive Evidence**: {plan.decisive_evidence}",
        f"**Strongest Counterargument**: {plan.strongest_counterargument}",
        f"**Missing or Unreliable Evidence**: {plan.missing_or_unreliable_evidence}",
        f"**Invalidation Condition**: {plan.invalidation_condition}",
    ])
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
    entry_price: float | None = None
    stop_loss: float | None = None

    @field_validator("entry_price", "stop_loss", mode="before")
    @classmethod
    def normalize_price(cls, value):
        return _coerce_optional_float(value)

    @model_validator(mode="after")
    def require_trigger(self):
        if self.execution_status == ExecutionStatus.CONDITIONAL and not (self.trigger_condition or "").strip():
            raise ValueError("Conditional proposals require a trigger")
        if self.execution_status == ExecutionStatus.WAIT and self.action != TraderAction.HOLD:
            raise ValueError("Waiting requires Hold")
        return self


def render_trader_proposal(proposal: TraderProposal, language: str = "en") -> str:
    status = proposal.execution_status.value
    if language.lower() in {"tr", "turkish", "türkçe"}:
        status = {"act_now": "Şimdi değerlendir", "conditional": "Koşul gerçekleşirse değerlendir", "wait": "Şimdilik bekle"}[status]
    return "\n\n".join([f"**Execution Status**: {status}", f"**Action**: {proposal.action.value}", f"**Trigger Condition**: {proposal.trigger_condition or 'not provided'}", f"**Timing Reasoning**: {proposal.timing_reasoning}", f"**Entry Price**: {proposal.entry_price if proposal.entry_price is not None else 'not provided'}", f"**Stop Loss**: {proposal.stop_loss if proposal.stop_loss is not None else 'not provided'}"])


def render_final_decision(research: ResearchPlan, trader: TraderProposal, horizon_label: str, language: str = "en") -> str:
    return f"**Rating**: {research.recommendation.value}\n\n**Time Horizon**: {horizon_label}\n\n{render_research_plan(research, include_recommendation=False)}\n\n{render_trader_proposal(trader, language)}"
