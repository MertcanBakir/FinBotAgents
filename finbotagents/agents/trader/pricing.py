"""Resolve a proposed plan against the analysis snapshot, without fetching new prices."""

from datetime import date

from finbotagents.agents.schemas import TradePlan, TraderProposal, _coerce_optional_float
from finbotagents.horizons import HORIZON_CONFIG


def price_snapshot(state):
    market = state.get("market_key_findings") or {}
    try:
        day = date.fromisoformat(market["last_completed_candle_date"])
        if day > date.fromisoformat(state["trade_date"]):
            return {}
    except (KeyError, ValueError, TypeError):
        return {}
    if (
        market.get("status") not in {"available", "partial"}
        or market.get("symbol") != state["company_of_interest"]
        or market.get("analysis_date") != state["trade_date"]
        or market.get("horizon") != state["analysis_horizon"]
    ):
        return {}
    data = market["findings"]
    period = HORIZON_CONFIG[state["analysis_horizon"]]["atr"]
    zones = data.get("zones") or {}
    return {
        "date": day.isoformat(),
        "close": _coerce_optional_float(data.get("close")),
        "atr": _coerce_optional_float((data.get(f"atr_{period}") or {}).get("value")),
        "zones": [
            {key: z[key] for key in ("side", "lower", "upper")}
            for z in zones.get("items", [])
            if zones.get("status") == "available"
        ],
    }


def _fallback_stop(snapshot, entry, buy, rule):
    # Only use the opposite boundary for a matching breakout, never an unrelated zone.
    if rule == ("close_above" if buy else "close_below"):
        for zone in snapshot.get("zones", []):
            if zone["side"] != ("resistance" if buy else "support"):
                continue
            low, high = map(_coerce_optional_float, (zone["lower"], zone["upper"]))
            if not low or not high or low >= high:
                continue
            boundary, stop = (high, low) if buy else (low, high)
            matches = boundary == entry or round(boundary, 2) == entry
            if matches and (stop < entry if buy else stop > entry):
                return stop, "zone"
    if atr := snapshot.get("atr"):
        stop = _coerce_optional_float(entry - atr if buy else entry + atr)
        if stop and stop != entry:
            return stop, "atr"
    return None, None


def resolve_plan(proposal: TraderProposal, snapshot: dict) -> TradePlan:
    close = snapshot.get("close")
    entry = stop = entry_source = stop_source = None
    status = "price_unavailable"
    buy = proposal.action == "Buy"
    conditional = proposal.execution_status == "conditional"
    intent = proposal.sell_intent if proposal.action == "Sell" else None
    rule = (proposal.trigger_rule or "other") if conditional else None
    if close and proposal.action == "Hold":
        status = "no_trade"
    elif close:
        entry = proposal.entry_price
        if entry:
            entry_source = "trader"
        elif conditional and rule != "other" and proposal.trigger_price:
            entry, entry_source = proposal.trigger_price, "trigger"
        elif not conditional:
            entry, entry_source = close, "reference_close"
        if entry and (buy or intent == "short"):
            stop = proposal.stop_loss
            if stop and (stop < entry if buy else stop > entry):
                stop_source = "trader"
            else:
                stop, stop_source = _fallback_stop(snapshot, entry, buy, rule)
        status = "ready" if entry and (stop or intent == "exit") else "insufficient_data"
    return TradePlan(
        **(
            proposal.model_dump()
            | {
                "trigger_condition": proposal.trigger_condition if conditional else None,
                "trigger_price": proposal.trigger_price if conditional else None,
                "trigger_rule": rule,
                "sell_intent": intent,
                "reference_price": close,
                "reference_date": snapshot.get("date") if close else None,
                "entry_price": entry,
                "stop_loss": stop,
                "entry_source": entry_source,
                "stop_source": stop_source,
                "price_status": status,
            }
        )
    )
