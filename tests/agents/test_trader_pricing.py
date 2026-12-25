import json

import pytest

from finbotagents.agents.schemas import TraderProposal, render_trader_proposal
from finbotagents.agents.trader.pricing import price_snapshot, resolve_plan
from finbotagents.reporting import write_report_tree

SNAPSHOT = {
    "date": "2026-12-16",
    "close": 123.28,
    "atr": 9.18,
    "zones": [{"side": "resistance", "lower": 137.60, "upper": 144.27782}],
}


def proposal(action="Buy", execution_status="act_now", **kwargs):
    return TraderProposal(
        action=action, execution_status=execution_status, timing_reasoning="test", **kwargs
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("144,28", 144.28),
        ("137,60", 137.6),
        ("€1.234,50", 1234.5),
        ("$1,234.50", 1234.5),
        ("1,234", None),
        (0, None),
        (-2, None),
        (True, None),
        (float("inf"), None),
        ("15%", None),
        ("NaN", None),
        ("100-200", None),
    ],
)
def test_price_format(raw, expected):
    p = proposal(entry_price=raw, stop_loss=raw, trigger_price=raw)
    assert p.entry_price == p.stop_loss == p.trigger_price == expected


def test_conditional_breakout_and_report(tmp_path):
    p = proposal(
        execution_status="conditional",
        trigger_rule="close_above",
        trigger_price="144,28",
        trigger_condition="Kapanış ve tez doğrulaması",
    )
    plan = resolve_plan(p, SNAPSHOT)
    assert (plan.entry_price, plan.entry_source) == (144.28, "trigger")
    assert (plan.stop_loss, plan.stop_source) == (137.6, "zone")
    output = render_trader_proposal(plan, "tr")
    assert "**Execution Status**: conditional" in output
    assert "**Stop Loss**: 137.60 (zone)" in output
    assert "Kapanış ve tez doğrulaması" in output
    assert "Reference Price" in output and "123.28" in output
    assert "2026-12-16" not in output and "Time Horizon" not in output
    data = plan.model_dump(mode="json")
    write_report_tree(
        {"trader_proposal": data, "trader_investment_plan": output}, "NVDA", tmp_path, html=False
    )
    file = tmp_path / "3_trading/trader_proposal.json"
    assert json.loads(file.read_text()) == data
    write_report_tree({}, "NVDA", tmp_path, html=False)
    assert not file.exists()


def test_wait_removes_levels():
    plan = resolve_plan(proposal("Hold", "wait", entry_price=120, stop_loss=110), SNAPSHOT)
    assert plan.price_status == "no_trade" and plan.entry_price is plan.stop_loss is None
    text = render_trader_proposal(plan, "tr")
    assert "No new trade" in text and "Not applicable" in text
    assert "not provided" not in text


def test_no_guess_from_text_or_missing_evidence():
    p = proposal(execution_status="conditional", trigger_condition="Above 144.28")
    plan = resolve_plan(p, SNAPSHOT)
    assert plan.entry_price is None and plan.price_status == "insufficient_data"
    assert resolve_plan(proposal(entry_price=1), {}).price_status == "price_unavailable"
    assert resolve_plan(proposal(), SNAPSHOT | {"atr": None}).price_status == "insufficient_data"


def test_stops_and_exit():
    buy = resolve_plan(proposal(stop_loss=150), SNAPSHOT)
    assert buy.entry_source == "reference_close" and buy.stop_loss == pytest.approx(114.10)
    assert resolve_plan(proposal(stop_loss=100), SNAPSHOT).stop_source == "trader"
    short = resolve_plan(proposal("Sell", sell_intent="short", stop_loss=100), SNAPSHOT)
    assert short.stop_loss == pytest.approx(132.46)
    sale = resolve_plan(proposal("Sell", sell_intent="exit"), SNAPSHOT)
    assert sale.price_status == "ready" and sale.stop_loss is None


def test_snapshot_guards():
    market = {
        "status": "partial",
        "last_completed_candle_date": "2026-12-16",
        "symbol": "NVDA",
        "analysis_date": "2026-12-18",
        "horizon": "medium_3m",
        "findings": {"close": 123.28, "atr_14": {"value": 9.18}},
    }
    state = {
        "company_of_interest": "NVDA",
        "trade_date": "2026-12-18",
        "analysis_horizon": "medium_3m",
        "market_key_findings": market,
    }
    assert price_snapshot(state)["atr"] == 9.18
    assert not price_snapshot(state | {"company_of_interest": "OTHER"})
    market["last_completed_candle_date"] = state["trade_date"]
    assert price_snapshot(state)["date"] == state["trade_date"]
    market["last_completed_candle_date"] = "2026-12-19"
    assert not price_snapshot(state)


def test_ready_plan_requires_valid_levels():
    from pydantic import ValidationError

    from finbotagents.agents.schemas import TradePlan

    plan = resolve_plan(proposal(), SNAPSHOT).model_dump()
    for field, value in (("stop_loss", 140), ("entry_price", None), ("reference_date", None)):
        with pytest.raises(ValidationError):
            TradePlan.model_validate(plan | {field: value})


@pytest.mark.smoke
@pytest.mark.parametrize("seed", [19, 307, 2026])
def test_generated_trade_invariants(seed):
    """Generate reproducible price scales, ATRs and invalid, equal or absent stops."""
    from random import Random

    rng = Random(seed)
    for _ in range(100):
        close = rng.randint(10, 10**8) / 100
        atr = close * rng.uniform(.001, .95)
        snapshot = dict(SNAPSHOT, close=close, atr=atr)
        for action, direction, kwargs in (("Buy", -1, {}), ("Sell", 1, {"sell_intent": "short"})):
            stop = rng.choice([None, close, close - direction * atr])
            plan = resolve_plan(proposal(action, stop_loss=stop, **kwargs), snapshot)
            assert plan.price_status == "ready" and plan.entry_price == close
            assert plan.stop_source == "atr"
            assert (plan.stop_loss - close) * direction > 0
            assert plan.stop_loss == pytest.approx(close + direction * atr)
        hold = resolve_plan(proposal("Hold", "wait", entry_price=close, stop_loss=atr), snapshot)
        assert hold.entry_price is hold.stop_loss is None
        assert hold.price_status == "no_trade"


@pytest.mark.parametrize("side,lower,upper,expected", [
    ("support", 100, 115, 115), ("resistance", 100, 115, 105),
    ("support", 100, 100, 105), ("support", None, 115, 105), ("support", 99, 115, 105),
])
def test_short_breakout_uses_only_a_matching_valid_zone(side, lower, upper, expected):
    order = proposal("Sell", "conditional", sell_intent="short", trigger_rule="close_below",
                     trigger_price=100, trigger_condition="Below support")
    snapshot = dict(SNAPSHOT, atr=5, zones=[{"side": side, "lower": lower, "upper": upper}])
    assert resolve_plan(order, snapshot).stop_loss == expected
