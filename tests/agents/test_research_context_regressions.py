"""Regressions for cross-run identity, legacy debates and presentation contracts."""
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from finbotagents.agents.analyst_support.fundamentals.findings import build_fundamentals_findings
from finbotagents.agents.analyst_support.macro.findings import build_macro_findings, calculate_macro
from finbotagents.agents.analyst_support.news.findings import build_news_findings
from finbotagents.agents.managers.research_context import (
    build_research_context,
    build_research_context_details,
    render_debate_context,
)
from finbotagents.agents.managers.research_manager import create_research_manager
from finbotagents.dataflows.vendors.yahoo.news import NewsEvidence
from finbotagents.reporting import write_report_tree
from tests.support.financial_evidence import fundamentals_evidence, macro_evidence
from tests.support.offline_graph import STRUCTURED

BASE = {"company_of_interest": "NVDA", "trade_date": "2026-12-11", "analysis_horizon": "medium_3m"}


def matching(name):
    return {"analyst": name, "symbol": "NVDA", "analysis_date": "2026-12-11", "horizon": "medium_3m", "status": "available", "findings": {"close": 123}}


@pytest.mark.parametrize("field,bad", [("symbol", "AAPL"), ("analysis_date", "2027-01-01"), ("analysis_date", "2026-12-10"), ("horizon", "long_12m"), ("analyst", "news"), ("symbol", ["NVDA"])])
def test_bad_identity_excludes_only_that_analyst(field, bad):
    market = matching("market")
    market[field] = bad
    state = {**BASE, "market_key_findings": market, "macro_key_findings": {"status": "available", "findings": {"cpi": {"mom_pct": 1.25}}}}
    text, sections, statuses = build_research_context_details(state)
    assert "close: 123" not in text and "Reason: Findings" in sections["market"]
    assert statuses["market"] == "unavailable"
    assert "1.25" in sections["macro"] and statuses["macro"] == "available"


def test_legacy_metadata_and_canonical_symbol():
    state = {**BASE, "market_key_findings": {"status": "available", "findings": {"close": 0}}}
    assert "close: 0" in build_research_context(state)[0]
    state["market_key_findings"].update(symbol=" nvda ", analyst="Market", analysis_date="2026-12-11", horizon="medium_3m")
    assert "close: 0" in build_research_context(state)[0]
    # Lack of expected state identity must not be invented for old states.
    assert "close: 0" in build_research_context({"market_key_findings": state["market_key_findings"]})[0]


def test_history_does_not_hide_latest_update():
    debate = {"bull_initial": "bull start", "bear_initial": "bear start", "history": "bull start bear start", "bull_update": "UNIQUE UPDATE"}
    text = render_debate_context(debate)
    assert "bull start" in text and "bear start" in text
    assert text.count("UNIQUE UPDATE") == 1


def test_partial_rounds_retain_top_level_and_history_without_duplicates():
    debate = {"bull_initial": "bull", "bear_initial": "bear", "history": "bull bear legacy extra", "rounds": [{"bull_response": "round response"}], "bull_response": "round response", "bear_response": "other response", "bull_update": "latest update"}
    text = render_debate_context(debate)
    for value in ("bull bear legacy extra", "round response", "other response", "latest update"):
        assert text.count(value) == 1


def test_no_new_metadata_leaks_from_any_level():
    data = matching("market")
    data.update(calculation_debug="SECRET_A", provider_diagnostics="SECRET_B", raw_payload="SECRET_C", internal_metadata="SECRET_D")
    data["findings"].update(raw_payload="SECRET_E", zones={"status": "available", "items": [{"side": "support", "lower": 100, "upper": 110, "internal_metadata": "SECRET_F"}]})
    data["unavailable"] = {"provider_diagnostics": "secret_reason"}
    text, _ = build_research_context({**BASE, "market_key_findings": data})
    assert "SECRET" not in text and "secret_reason" not in text
    assert "lower: 100" in text


def test_true_fundamentals_fixture_nonpositive_eps_and_provenance_is_untouched():
    result = build_fundamentals_findings(BASE, fundamentals_evidence())
    before = deepcopy(result)
    text, sections = build_research_context({**BASE, "fundamentals_key_findings": result})
    assert result == before
    fund = sections["fundamentals"]
    assert "loss_to_profit" in fund and "Not meaningful: growth.eps_growth_yoy_pct (nonpositive prior value)" in fund
    assert "Unavailable: growth.eps_growth_yoy_pct" not in fund
    assert "gross margin" in fund and "2026-09-30" in fund and "2025-09-30" in fund
    assert "provenance" not in fund and len(fund) < 1666


def test_true_macro_fixture_compacts_references_and_preserves_precision():
    result = build_macro_findings(BASE, calculate_macro(macro_evidence(), BASE["trade_date"], BASE["analysis_horizon"]))
    result["findings"]["cpi"]["mom_pct"] = 0.8000000000000007
    result["findings"]["cpi"]["yoy_pct"] = 10.526315789473696
    result["findings"]["cpi"]["yoy_change_3m_pp"] = -0.2844950213371149
    text, sections = build_research_context({**BASE, "macro_key_findings": result})
    macro = sections["macro"]
    assert "mom (%): 0.8" in macro and "yoy (%): 10.53" in macro and "-0.28" in macro
    assert "2025-11-01" in macro and "reference:" in macro
    assert "value in observation unit" not in macro and len(macro) < 2327
    result["findings"]["cpi"]["mom_pct"] = 0.00000123
    assert "1.23e-06" in build_research_context({**BASE, "macro_key_findings": result})[0]


def test_stats_uses_actual_context_status_for_legacy_and_mismatch(tmp_path):
    for case, data in (("legacy", {"status": "available", "findings": {"close": 150}}), ("bad", {**matching("market"), "symbol": "AAPL"})):
        llm = Mock()
        llm.with_structured_output.return_value.invoke.return_value = STRUCTURED[next(k for k in STRUCTURED if k.__name__ == "ResearchPlan")]
        state = {**BASE, "market_key_findings": data, "investment_debate_state": {"history": "legacy"}}
        manager = create_research_manager(llm)(state)
        final = {**state, **manager}
        write_report_tree(final, "NVDA", tmp_path / case, html=False)
        import json
        stats = json.loads((tmp_path / case / "NVDA" / BASE["trade_date"] / BASE["analysis_horizon"] / "research_manager" / "context_stats.json").read_text())
        expected = "available" if case == "legacy" else "unavailable"
        assert stats["statuses"]["market"] == expected
        assert f"Status: {expected}" in manager["research_manager_context"]["analyst_context"]
        assert stats["context_content_chars"] == stats["context_chars"]


@pytest.mark.parametrize("horizon", ["short_1m", "medium_3m", "long_12m"])
def test_actual_four_builder_outputs_reach_structured_manager(monkeypatch, horizon):
    import pandas as pd

    from finbotagents.agents.analyst_support.market import (
        evidence as market_evidence,
        findings as market,
    )
    from tests.support.market_fixtures import _rows_for_findings
    rows = _rows_for_findings(350)
    rows["Date"] = pd.bdate_range(end=BASE["trade_date"], periods=len(rows))
    rows.attrs["yahoo_daily_provenance"] = {"observed_at": "2026-12-12T13:00:00+00:00", "exchange_timezone": "America/New_York"}
    monkeypatch.setattr(market_evidence, "load_prices", lambda *a, **k: rows)
    news = {"Instrument news": NewsEvidence("fixture", [{"title": "Example headline", "link": "https://example.com/story", "publisher": "Wire", "pub_date": datetime(2026, 12, 10, tzinfo=UTC)}]), "Sector news": NewsEvidence("fixture", []), "Insider sales": "No insider transactions reported"}
    state = {**BASE, "analysis_horizon": horizon, "asset_type": "stock", "selected_analysts": ["market", "fundamentals", "macro", "news"], "investment_debate_state": {"history": "legacy"}}
    state["market_key_findings"] = market.run_market_findings(state)
    state["fundamentals_key_findings"] = build_fundamentals_findings(state, fundamentals_evidence())
    state["macro_key_findings"] = build_macro_findings(state, calculate_macro(macro_evidence(), BASE["trade_date"], horizon))
    state["news_key_findings"] = build_news_findings(state, news)
    llm = Mock()
    llm.with_structured_output.return_value.invoke.return_value = STRUCTURED[next(k for k in STRUCTURED if k.__name__ == "ResearchPlan")]
    result = create_research_manager(llm)(state)
    prompt = llm.with_structured_output.return_value.invoke.call_args.args[0]
    for evidence in ("close:", "### Fundamentals", "cpi", "Example headline"):
        assert evidence in prompt
    if horizon == "medium_3m":
        assert "loss_to_profit" in prompt
    if horizon == "short_1m":
        assert "loss_to_profit" not in prompt
    assert "https://example.com" not in prompt
    assert result["research_manager_context"]["statuses"]["market"] in ("available", "partial")


@pytest.mark.parametrize("analyst", ["market", "fundamentals", "macro", "news"])
def test_each_analyst_rejects_wrong_identity(analyst):
    data = {"analyst": analyst, "symbol": "AAPL", "analysis_date": BASE["trade_date"], "horizon": BASE["analysis_horizon"], "status": "available", "findings": {}}
    _, sections, statuses = build_research_context_details({**BASE, analyst + "_key_findings": data})
    assert "Findings symbol does not match" in sections[analyst]
    assert statuses[analyst] == "unavailable"


def test_display_precision_is_metric_specific():
    state = {**BASE, "market_key_findings": {**matching("market"), "findings": {"close": 0.0000000123, "rsi_14": 53.45678, "adx_14": {"value": 27.56789}, "atr_14": {"value": 0.0000000345}}}}
    text, _ = build_research_context(state)
    assert "1.23e-08" in text and "3.45e-08" in text
    assert "rsi 14: 53.46" in text and "adx 14: value: 27.57" in text


def test_debate_substring_is_not_a_message_match():
    text = render_debate_context({"history": "Bear: We do not recommend Buy.", "bull_update": "Buy."})
    assert "Bear: We do not recommend Buy." in text
    assert "Bull update (round unknown):\nBuy." in text


def test_same_content_from_different_researchers_and_phases_is_retained():
    debate = {"bull_initial": "b", "bear_initial": "s", "rounds": [{"bull_response": "same", "bear_response": "other", "bull_update": "update", "bear_update": "complete"}], "bear_response": "same"}
    text = render_debate_context(debate)
    assert "Round 1, Bull response:\nsame" in text
    assert "Bear response (round unknown):\nsame" in text


def test_recognized_history_deduplicates_only_complete_same_role_messages():
    debate = {"bull_initial": "bull start", "bear_initial": "bear start", "history": "Bull initial thesis:\nbull start\n\nBear initial thesis:\nbear start", "bull_update": "new"}
    text = render_debate_context(debate)
    assert text.count("bull start") == text.count("bear start") == text.count("new") == 1
    debate = {"history": "Bear update:\nidentical", "bull_update": "identical"}
    text = render_debate_context(debate)
    assert "Bear update:\nidentical" in text and "Bull update (round unknown):\nidentical" in text


def test_news_social_scope_and_intentionally_excluded_pages():
    news = {"status": "available", "findings": {"social_reaction": {"eligible_message_count": 12, "bullish_count": 7, "bearish_count": 5, "pages_fetched": 42, "partial_fetch": True}}}
    text, _ = build_research_context({"news_key_findings": news})
    assert "eligible message count: 12" in text and "partial fetch: yes" in text
    assert "pages fetched" not in text and "42" not in text


def test_status_is_not_parsed_from_rendered_section(monkeypatch):
    from finbotagents.agents.managers import research_context
    monkeypatch.setattr(research_context, "render_market_findings", lambda data, selected, *, status: f"### Market\nExtra explanatory line\nStatus: {status}")
    _, sections, statuses = research_context.build_research_context_details({"market_key_findings": {"status": "available"}})
    assert "Extra explanatory line" in sections["market"]
    assert statuses["market"] == "available"


@pytest.mark.parametrize("field,expected", [("analyst", "Findings belong to a different analyst."),
                                           ("analysis_date", "Findings date does not match the requested analysis date."),
                                           ("symbol", "Findings symbol does not match the requested instrument."),
                                           ("horizon", "Findings horizon does not match the selected horizon.")])
def test_metadata_mismatch_reasons_are_clear(field, expected):
    value = {"analyst": "news", "analysis_date": "2026-12-10", "symbol": "AAPL", "horizon": "long_12m"}[field]
    data = {**matching("market"), field: value}
    _, sections = build_research_context({**BASE, "market_key_findings": data})
    assert expected in sections["market"]


def test_all_real_builder_unavailable_keys_reach_context(monkeypatch):
    from finbotagents.agents.analyst_support.market import (
        evidence as market_evidence,
        findings as market,
    )
    from tests.support.market_fixtures import _rows_for_findings
    rows = _rows_for_findings(30).drop(columns="Volume")
    monkeypatch.setattr(market_evidence, "load_prices", lambda *args, **kwargs: rows)
    state = {**BASE, "company_of_interest": "NVDA", "trade_date": "2026-11-03"}
    market_result = market.run_market_findings(state)
    fund_state = {**state, "analysis_horizon": "long_12m"}
    fund_data = fundamentals_evidence()
    fund_data["facts"]["reported_fcf"] = [{"value": 10, "unit": "USD", "start": "2025-01-01", "end": "2025-12-31", "filed_on": "2026-02-01", "source": "SEC EDGAR", "tag": "FreeCashFlow"}]
    fund_result = build_fundamentals_findings(fund_state, fund_data)
    ev = macro_evidence()
    ev["series"]["cpi"] = {"reason": "provider_error"}
    macro_result = build_macro_findings(BASE, calculate_macro(ev, BASE["trade_date"], BASE["analysis_horizon"]))
    news_state = {**state, "asset_type": "stock"}
    news_result = build_news_findings(news_state, {"Instrument news": "unavailable", "Sector news": "unavailable", "Insider sales": "unavailable"})
    for analyst, owner, result in (("market", state, market_result), ("fundamentals", fund_state, fund_result), ("macro", BASE, macro_result), ("news", news_state, news_result)):
        text, _ = build_research_context({**owner, analyst + "_key_findings": result})
        assert result["unavailable"], analyst
        for missing in result["unavailable"]:
            assert missing in text, (analyst, missing, text)
    assert "cash_flow.operating_cash_flow" in fund_result["unavailable"]
    assert any(key.startswith("close_200_sma") for key in market_result["unavailable"])


@pytest.mark.parametrize("key", [
    "close_200_sma", "close_200_sma_lag_63", "close_20_ema_lag_63", "close_50_ema",
    "close_50_ema_lag_63", "close_50_sma", "close_50_sma_lag_63", "macdh_12,26,9",
    "macdh_12,26,9_lag_1", "macdh_12,26,9_lag_2", "macds_12,26,9", "macd_12,26,9",
    "roc_63", "bollinger_upper_20_2", "cash_flow.operating_cash_flow",
])
def test_actual_unavailable_path_names_are_not_dropped(key):
    analyst = "fundamentals" if key.startswith("cash_flow.") else "market"
    data = {"status": "partial", "findings": {}, "unavailable": {key: "insufficient_or_invalid_data", "raw_payload": "provider_error"}}
    text, _ = build_research_context({analyst + "_key_findings": data})
    assert key in text and "insufficient or invalid data" in text
    assert "raw_payload" not in text


@pytest.mark.parametrize("horizon", ["short_1m", "medium_3m", "long_12m"])
def test_every_market_builder_unavailable_path_renders(monkeypatch, horizon):
    from finbotagents.agents.analyst_support.market import (
        evidence as market_evidence,
        findings as market,
    )
    from tests.support.market_fixtures import _rows_for_findings
    rows = _rows_for_findings(30).drop(columns="Volume")
    monkeypatch.setattr(market_evidence, "load_prices", lambda *args, **kwargs: rows)
    state = {"company_of_interest": "NVDA", "trade_date": "2026-11-03", "analysis_horizon": horizon}
    findings = market.run_market_findings(state)
    text, _ = build_research_context({**state, "market_key_findings": findings})
    assert findings["unavailable"]
    assert all(key in text for key in findings["unavailable"])


def test_unknown_round_is_not_assumed_equal_to_earlier_round():
    debate = {"history": "Round 1, Bull response:\nsame content", "bull_response": "same content"}
    text = render_debate_context(debate)
    assert "Round 1, Bull response:\nsame content" in text
    assert "Bull response (round unknown):\nsame content" in text


@pytest.mark.parametrize("language", ["English", "Turkish"])
def test_real_single_round_legacy_history_does_not_repeat_messages(monkeypatch, language):
    from finbotagents.agents.researchers import common
    monkeypatch.setattr(common, "get_config", lambda: {"output_language": language})
    debate = {f"{side}_{phase}": f"unique {side} {phase} message" for side in ("bull", "bear") for phase in ("initial", "response", "update")}
    legacy = common.render_debate(debate)
    assert "rounds" not in legacy
    text = render_debate_context(legacy)
    for value in debate.values():
        assert text.count(value) == 1, (language, value, text)


def test_partial_legacy_history_keeps_unmatched_update():
    debate = {"history": "### Initial thesis\n\nbull start\n\n### 1. Bull's update\n\nold", "bull_initial": "bull start", "bull_update": "new"}
    text = render_debate_context(debate)
    assert "old" in text and "Bull update (round unknown):\nnew" in text
