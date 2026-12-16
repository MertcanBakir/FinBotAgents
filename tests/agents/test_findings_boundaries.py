"""Boundary cases for evidence availability and point-in-time reporting."""
import pytest

from finbotagents.agents.analyst_support.fundamentals import findings as fundamentals
from finbotagents.agents.analyst_support.news.findings import _failure_reason
from finbotagents.agents.managers.research_context import (
    build_research_context_details,
    render_debate_context,
    render_macro_findings,
    render_market_findings,
)


@pytest.mark.parametrize(("message", "reason"), [
    ("Provider does not support sector filters", "unsupported_sector_query"),
    ("Revised after the analysis date", "historical_revision_unavailable"),
    ("Rate limit reached", "provider_rate_limited"),
    ("No labeled StockTwits posts", "no_labeled_messages"),
    ("No StockTwits messages found", "no_messages_in_returned_feed"),
    ("Not an absence of trades", "historical_coverage_unavailable"),
    ("Coverage unavailable for this date", "historical_coverage_unavailable"),
    ("NO_DATA_AVAILABLE: no rows", "no_usable_records"),
])
def test_news_failure_preserves_scope(message, reason):
    assert _failure_reason(message) == reason


@pytest.mark.parametrize(("message", "reason"), [
    ("Historical observations are not available", "historical_data_unavailable"),
    ("DATA_UNAVAILABLE", "provider_error"),
    ("No data returned.", "no_data_returned"),
    ("unexpected response", "no_data_or_reason_unknown"),
])
def test_guidance_failure_classification(message, reason):
    result = fundamentals.build_fundamentals_findings(
        {"company_of_interest": "TEST", "trade_date": "2026-06-01", "analysis_horizon": "short_1m"},
        {"sources": {"get_company_guidance": {"unavailable": message}}},
    )
    assert result["unavailable"]["guidance"] == reason


FCF = {"start": "2025-01-01", "end": "2025-12-31", "filed_on": "2026-02-01",
       "value": 100, "tag": "FreeCashFlow", "unit": "USD", "source": "issuer"}


@pytest.mark.parametrize("change", [
    {"filed_on": "2026-05-01"}, {"filed_on": "2025-12-01"}, {"start": "2025-10-01"},
    {"value": float("nan")}, {"filed_on": None}, {"end": "2026-06-30"},
])
def test_reported_fcf_ignores_ineligible_rows(change):
    rows = [FCF, {**FCF, "value": 900, **change}]
    assert fundamentals._latest_reported_fcf(
        {"facts": {"reported_fcf": rows}}, "2026-04-01", "annual"
    ) == (FCF, None)


@pytest.mark.parametrize("change", [{"unit": "EUR"}, {"basis": "adjusted"}, {"value": 99}])
def test_reported_fcf_rejects_conflicting_filings(change):
    rows = [FCF, {**FCF, **change}]
    assert fundamentals._latest_reported_fcf(
        {"facts": {"reported_fcf": rows}}, "2026-04-01", "annual"
    ) == (None, "ambiguous_reported_free_cash_flow")


@pytest.mark.parametrize("change", [
    {"source": "other"}, {"value": -10}, {"start": "2025-01-02"}, {"unit": "EUR"},
])
def test_incompatible_capex_never_creates_derived_cash_flow(change):
    group = {"Operating Cash Flow": FCF, "Capital Expenditure": {**FCF, **change}}
    missing = {}
    fundamentals._build_fcf(group, {}, "2026-04-01", "annual", FCF["end"], missing)
    assert "derived_free_cash_flow" not in group
    assert missing["cash_flow.derived_free_cash_flow"] == "incompatible_inputs"


def test_crypto_news_scope_without_stock_specific_sources():
    _, sections, statuses = build_research_context_details({
        "company_of_interest": "BTC-USD", "asset_type": "crypto", "analysis_horizon": "long_12m",
        "news_key_findings": {"status": "available", "findings": {"instrument_news": {"article_count": 0}}},
    })
    assert statuses["news"] == "available"
    assert "Insider sales: not applicable" in sections["news"]
    assert "Sector news: not applicable" in sections["news"]


def test_macro_reference_date_without_value_and_unusable_measurement():
    text = render_macro_findings({"status": "partial", "findings": {"cpi": {
        "yoy_pct": 3.2, "mom_pct": float("inf"),
        "reference_dates": {"yoy_pct": "2025-01-01"},
    }}})
    assert "3.2 (reference: 2025-01-01)" in text
    assert "inf" not in text


def test_invalid_zones_do_not_hide_valid_price_or_zone():
    zones = [None, {"lower": 99, "upper": 88}, {"lower": 95, "upper": 105}]
    text = render_market_findings({"findings": {"close": 100, "zones": {"items": zones}}})
    assert "price position: inside" in text
    assert text.count("price position:") == 1
    assert "price position:" not in render_market_findings(
        {"findings": {"close": 0, "zones": {"items": zones}}}
    )


def test_missing_debate_and_partial_rounds():
    assert render_debate_context(None) == "Debate unavailable."
    text = render_debate_context({"rounds": [None, {"bull_response": "Higher revenue"}]})
    assert "Round 2, Bull response" in text and "Higher revenue" in text
