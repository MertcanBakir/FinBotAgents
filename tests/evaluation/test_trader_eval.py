"""Run the production Trader against synthetic evidence without live market data."""

import json
import os
from collections import Counter
from time import monotonic

import pytest

from finbotagents.agents.schemas import ResearchPlan
from finbotagents.agents.trader.trader import create_trader
from tests.support.offline_graph import ScriptedModel

CASES = [
    ("growth", "Buy", "Revenue accelerated and the completed close broke resistance.", 110),
    ("decline", "Sell", "Revenue fell and the completed close broke support.", 80),
    ("conflict", "Hold", "Earnings grew but cash flow deteriorated.", 100),
    ("missing", "Hold", "No completed prices or volatility available.", None),
]


def evaluate(model, repeats=2):
    trader = create_trader(model)
    rows = []
    for name, stance, evidence, close in CASES:
        research = ResearchPlan(
            recommendation=stance,
            decisive_evidence=evidence,
            strongest_counterargument="Limited history",
            missing_or_unreliable_evidence="No guidance",
            invalidation_condition="Evidence reverses",
        )
        state = {
            "company_of_interest": "TEST",
            "trade_date": "2026-01-12",
            "analysis_horizon": "medium_3m",
            "investment_plan": research.model_dump_json(),
            "research_plan": research.model_dump(),
            "market_report": evidence,
        }
        if close:
            state["market_key_findings"] = {
                "status": "available",
                "symbol": "TEST",
                "analysis_date": state["trade_date"],
                "last_completed_candle_date": state["trade_date"],
                "horizon": "medium_3m",
                "findings": {"close": close, "atr_14": {"value": 4}},
            }
        for _ in range(repeats):
            started = monotonic()
            try:
                plan = trader(state)["trader_proposal"]
            except (ValueError, RuntimeError) as exc:
                rows.append({"case": name, "error": type(exc).__name__})
                continue
            valid = plan["reference_price"] == close
            if close is None or plan["action"] == "Hold":
                valid &= plan["entry_price"] is plan["stop_loss"] is None
            rows.append(
                {
                    "case": name,
                    "action": plan["action"],
                    "valid": valid,
                    "seconds": round(monotonic() - started, 3),
                }
            )
    return {
        "rows": rows,
        "distribution": Counter(r.get("action", "error") for r in rows),
        "consistent_cases": sum(
            len({r["action"] for r in rows if r["case"] == case and "action" in r}) == 1
            and sum(r["case"] == case and "action" in r for r in rows) == repeats
            for case, *_ in CASES
        ),
    }


def test_eval_detects_constant_buy_without_forcing_a_distribution():
    result = evaluate(ScriptedModel())
    assert result["distribution"] == {"Buy": 8}
    assert result["consistent_cases"] == 4
    assert all(row["valid"] for row in result["rows"])


@pytest.mark.live_api
def test_live_trader_eval(record_property):
    from finbotagents.llm_clients.openai_client import DeepSeekChatOpenAI

    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key or key == "placeholder":
        pytest.skip("Export DEEPSEEK_API_KEY for the live evaluation")
    model = DeepSeekChatOpenAI(
        model="deepseek-v4-flash",
        api_key=key,
        base_url="https://api.deepseek.com",
        timeout=60,
        max_retries=0,
    )
    report = json.dumps(evaluate(model))
    print(report)
    record_property("trader_eval", report)
    assert all(r.get("valid") for r in json.loads(report)["rows"])
