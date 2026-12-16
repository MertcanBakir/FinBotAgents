"""The whole graph, end to end, with scripted models and no network.

Analysts fetch their inputs through the vendor router,
the debates and managers run, and the decision is parsed and logged. This pins
the wiring: a restructure that drops a node, a tool or an edge fails here.
"""

from __future__ import annotations

import copy

import pandas as pd
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import Field

from finbotagents.agents import context, schemas
from finbotagents.agents.analysts import news_analyst
from finbotagents.dataflows import router
from finbotagents.dataflows.vendors.yahoo import market as yahoo_market, snapshot
from finbotagents.default_config import DEFAULT_CONFIG
from finbotagents.graph import trading_graph

TRADE_DATE = "2026-01-09"

# Enough for every free-text reader: the PM's labelled rating and the trader's
# closing proposal line.
TEXT = "Report.\n\n**Rating**: Overweight\n\nFINAL TRANSACTION PROPOSAL: **BUY**"

STRUCTURED = {
    schemas.ResearchPlan: schemas.ResearchPlan(
        recommendation=schemas.ResearchRating.BUY, decisive_evidence="e", strongest_counterargument="c", missing_or_unreliable_evidence="m", invalidation_condition="i"),
    schemas.TraderProposal: schemas.TraderProposal(action=schemas.TraderAction.BUY, execution_status="act_now", timing_reasoning="r"),

}

class ScriptedModel(BaseChatModel):
    """Answers with canned text or supported structured output."""

    structured: bool = True
    calls: list = Field(default_factory=list)   # shared across bound copies
    fail_at: int | None = None                  # raise on this call, once

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def with_structured_output(self, schema, **kwargs):
        if not self.structured:
            raise NotImplementedError
        return RunnableLambda(lambda _: self._count() or STRUCTURED[schema])

    def _count(self) -> None:
        self.calls.append(1)
        if len(self.calls) == self.fail_at:
            raise RuntimeError("provider unavailable")

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self._count()
        if "Return only a JSON object" in str(messages[0].content):
            message = AIMessage(content='{"groups": ["rsi", "invalid-code"]}')
        else:
            message = AIMessage(content=TEXT)
        return ChatResult(generations=[ChatGeneration(message=message)])


class _Client:
    def __init__(self, model):
        self.model = model

    def get_llm(self):
        return self.model


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Every vendor answers offline; returns the set of router methods called."""
    called: set[str] = set()
    for method, vendors in router.VENDOR_METHODS.items():
        for vendor in vendors:
            monkeypatch.setitem(vendors, vendor,
                                lambda *a, _m=method, **k: called.add(_m) or f"{_m} data")
    monkeypatch.setitem(router.VENDOR_METHODS["get_macro_observations"], "fred",
                        lambda *a, **k: called.add("get_macro_observations") or {
                            "vintage_date": TRADE_DATE, "series_id": router.get_macro_observations.__globals__["_resolve_series_id"](a[0]),
                            "observations": [{"date": TRADE_DATE, "value": "4.0"}],
                        })
    prices = pd.DataFrame({
        "Date": pd.bdate_range(end=TRADE_DATE, periods=60),
        "Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.5, "Volume": 1_000_000,
    })
    monkeypatch.setattr(snapshot, "load_ohlcv",
                        lambda *a, **k: called.add("ohlcv") or prices.copy())
    monkeypatch.setattr(news_analyst, "fetch_stocktwits_messages", lambda *a, **k: "no posts")
    monkeypatch.setattr(yahoo_market.yf, "Ticker", lambda s: type("T", (), {"info": {"longName": "NVIDIA"}})())
    context._identity.cache_clear()
    return called


def _graph(tmp_path, monkeypatch, model, debug=False, **config):
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg.setdefault("analysis_horizon", "medium_3m")
    cfg.update(results_dir=str(tmp_path / "results"), data_cache_dir=str(tmp_path / "cache"),
               memory_log_path=str(tmp_path / "log.md"), **config)
    monkeypatch.setattr(trading_graph, "create_tier_client", lambda config, tier, **k: _Client(model))
    return trading_graph.FinBotAgentsGraph(config=cfg, debug=debug)


