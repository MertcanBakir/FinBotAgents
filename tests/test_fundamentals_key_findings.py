import json
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

from cli.main import app
from finbotagents.agents.analyst_support import fundamentals as support
from finbotagents.agents.analyst_support.fundamentals_findings import build_fundamentals_findings
from finbotagents.agents.analysts.fundamentals_analyst import create_fundamentals_analyst


def fact(metric, tag, value, start, end, filed, unit="USD"):
    return {
        "metric": metric,
        "tag": tag,
        "value": value,
        "start": start,
        "end": end,
        "filed_on": filed,
        "unit": unit,
        "form": "10-Q",
        "source": "SEC EDGAR",
    }


def evidence():
    records = [
        fact("Revenue", "Revenues", 100, "2025-07-01", "2025-09-30", "2025-11-01"),
        fact("Revenue", "Revenues", 150, "2026-07-01", "2026-09-30", "2026-11-01"),
        fact("Revenue", "Revenues", 999, "2026-07-01", "2026-09-30", "2027-01-01"),
        fact("Gross Profit", "GrossProfit", 40, "2025-07-01", "2025-09-30", "2025-11-01"),
        fact("Gross Profit", "GrossProfit", 75, "2026-07-01", "2026-09-30", "2026-11-01"),
        fact(
            "Diluted EPS",
            "EarningsPerShareDiluted",
            -1,
            "2025-07-01",
            "2025-09-30",
            "2025-11-01",
            "USD/shares",
        ),
        fact(
            "Diluted EPS",
            "EarningsPerShareDiluted",
            2,
            "2026-07-01",
            "2026-09-30",
            "2026-11-01",
            "USD/shares",
        ),
    ]
    return {"sources": {}, "facts": {"income_statement": records}, "errors": {}}


def state(horizon="medium_3m"):
    return {"company_of_interest": "ABC", "trade_date": "2026-12-11", "analysis_horizon": horizon}


def test_financial_period_precision_and_negative_base():
    result = build_fundamentals_findings(state(), evidence())
    assert result["findings"]["growth"]["revenue_growth_yoy_pct"] == 50
    assert result["findings"]["profitability"]["gross_margin_yoy_change_pp"] == 10
    assert "eps_growth_yoy_pct" not in result["findings"]["growth"]
    assert result["unavailable"]["growth.eps_growth_yoy_pct"] == "nonpositive_prior_value"
    json.dumps(result, allow_nan=False)


def test_ytd_never_becomes_quarter_and_short_excludes_statements():
    data = evidence()
    data["facts"]["income_statement"] = [
        fact("Revenue", "Revenues", 400, "2026-01-01", "2026-09-30", "2026-11-01")
    ]
    assert "growth" not in build_fundamentals_findings(state(), data)["findings"]
    result = build_fundamentals_findings(state("short_1m"), evidence())
    assert "growth" not in result["findings"] and "growth" not in result["unavailable"]
    assert result["status"] == "unavailable"


def test_cli_all_reuses_snapshot_and_matches_analyst(monkeypatch):
    data = evidence()
    data["sources"] = dict.fromkeys(
        ("get_income_statement", "get_balance_sheet", "get_cashflow"), "No data"
    )
    collect = Mock(return_value=data)
    monkeypatch.setattr(support, "collect_fundamentals_evidence", collect)
    monkeypatch.setattr(
        "finbotagents.agents.analysts.fundamentals_analyst.collect_fundamentals_evidence", collect
    )
    llm = Mock()
    llm.invoke.return_value = AIMessage(content="Report")
    expected = create_fundamentals_analyst(llm)(state())["fundamentals_key_findings"]
    collect.reset_mock()
    result = CliRunner().invoke(
        app,
        [
            "key-findings",
            "--ticker",
            "ABC",
            "--date",
            "2026-12-11",
            "--horizon",
            "all",
            "--analysts",
            "fundamentals",
        ],
    )
    assert json.loads(result.stdout)["fundamentals"]["medium_3m"] == expected
    collect.assert_called_once()
    llm.invoke.assert_called_once()


def test_cli_combines_market_and_fundamentals(monkeypatch):
    from finbotagents.agents.analyst_support import market

    monkeypatch.setattr(support, "collect_fundamentals_evidence", lambda state: evidence())
    monkeypatch.setattr(market, "run_market_findings", lambda state: {"status": "available"})
    result = CliRunner().invoke(
        app,
        [
            "key-findings",
            "--ticker",
            "ABC",
            "--date",
            "2026-12-11",
            "--horizon",
            "medium_3m",
            "--analysts",
            "market,fundamentals",
        ],
    )
    assert result.exit_code == 0
    assert set(json.loads(result.stdout)) == {"market", "fundamentals"}


def test_zero_revenue_does_not_produce_margin_or_nan():
    data = evidence()
    for row in data["facts"]["income_statement"]:
        if row["metric"] == "Revenue" and row["end"] == "2026-09-30":
            row["value"] = 0
    result = build_fundamentals_findings(state(), data)
    assert "profitability" not in result["findings"]
    json.dumps(result, allow_nan=False)


def test_fallback_balance_requires_observation_date_and_preserves_source():
    data = evidence()
    data["facts"]["balance_sheet"] = [
        {
            "metric": "Current Assets",
            "tag": "Current Assets",
            "unit": "USD",
            "value": 100,
            "start": None,
            "end": "2026-09-30",
            "filed_on": None,
            "observed_on": "2026-12-11",
            "source": "Yahoo Finance",
        },
        {
            "metric": "Current Liabilities",
            "tag": "Current Liabilities",
            "unit": "USD",
            "value": 50,
            "start": None,
            "end": "2026-09-30",
            "filed_on": None,
            "observed_on": "2026-12-11",
            "source": "Yahoo Finance",
        },
    ]
    result = build_fundamentals_findings(state(), data)
    assert result["findings"]["liquidity"]["current_ratio"] == 2
    assert result["findings"]["liquidity"]["Current Assets"]["source"] == "Yahoo Finance"
    for row in data["facts"]["balance_sheet"]:
        row["observed_on"] = "2026-12-12"
    assert "liquidity" not in build_fundamentals_findings(state(), data)["findings"]


def test_provider_error_is_not_reported_as_missing_statement():
    data = evidence()
    data["facts"]["income_statement"] = []
    data["errors"]["get_income_statement"] = "provider_error"
    assert build_fundamentals_findings(state(), data)["unavailable"]["growth"] == "provider_error"


def test_annual_free_cash_flow_growth_uses_matching_years():
    data = evidence()
    data["facts"]["cashflow"] = []
    for start, end, filed, operating, capex in (
        ("2024-01-01", "2024-12-31", "2025-02-01", 100, 20),
        ("2025-01-01", "2025-12-31", "2026-02-01", 160, 40),
    ):
        for name, tag, value in [
            ("Operating Cash Flow", "NetCashProvidedByUsedInOperatingActivities", operating),
            ("Capital Expenditure", "PaymentsToAcquirePropertyPlantAndEquipment", capex),
        ]:
            row = fact(name, tag, value, start, end, filed)
            row["form"] = "10-K"
            data["facts"]["cashflow"].append(row)
    result = build_fundamentals_findings(state("long_12m"), data)
    assert result["findings"]["cash_flow"]["derived_free_cash_flow"]["value"] == 120
    assert result["findings"]["cash_flow"]["derived_free_cash_flow_growth_yoy_pct"] == 50


def test_alpha_balance_captures_raw_fields_without_second_call(monkeypatch):
    import json

    from finbotagents.dataflows.vendors.alpha_vantage import fundamentals as alpha
    from finbotagents.dataflows.vendors.sec_edgar import statement_capture

    fetch = Mock(
        return_value=json.dumps(
            {
                "quarterlyReports": [
                    {
                        "fiscalDateEnding": "2026-09-30",
                        "reportedCurrency": "USD",
                        "totalCurrentAssets": "100.125",
                        "totalCurrentLiabilities": "50",
                    }
                ]
            }
        )
    )
    monkeypatch.setattr(alpha, "_make_api_request", fetch)
    monkeypatch.setattr(alpha, "withhold_undated_statements", lambda *args: None)
    monkeypatch.setattr(alpha, "get_current_date", lambda: "2026-12-11")
    captured = {}
    token = statement_capture.set(captured)
    try:
        alpha.get_balance_sheet("ABC", as_of_date="2026-12-11")
    finally:
        statement_capture.reset(token)
    fetch.assert_called_once()
    assert captured["balance_sheet"][0]["value"] == 100.125
    assert captured["balance_sheet"][0]["source"] == "Alpha Vantage"


def test_yahoo_balance_captures_raw_fields_without_second_call(monkeypatch):
    import pandas as pd

    from finbotagents.dataflows.vendors.sec_edgar import statement_capture
    from finbotagents.dataflows.vendors.yahoo import fundamentals as yahoo

    frame = pd.DataFrame(
        {pd.Timestamp("2026-09-30"): [100.125, 50]}, index=["Current Assets", "Current Liabilities"]
    )
    monkeypatch.setattr(yahoo, "withhold_undated_statements", lambda *args: None)
    monkeypatch.setattr(yahoo, "get_current_date", lambda: "2026-12-11")
    monkeypatch.setattr(
        yahoo.yf, "Ticker", lambda symbol: type("Ticker", (), {"quarterly_balance_sheet": frame})()
    )
    captured = {}
    t1 = statement_capture.set(captured)
    t2 = yahoo.profile_capture.set({"fields": {"financialCurrency": "USD"}})
    try:
        yahoo.get_balance_sheet("ABC", as_of_date="2026-12-11")
    finally:
        statement_capture.reset(t1)
        yahoo.profile_capture.reset(t2)
    assert captured["balance_sheet"][0]["value"] == 100.125
    assert captured["balance_sheet"][0]["source"] == "Yahoo Finance"


def test_removed_fields_absent_for_all_horizons_and_guidance_retained():
    data = evidence()
    data["sources"]["get_company_guidance"] = {
        "source": "SEC EDGAR",
        "guidance": [{"metric": "revenue", "filed_on": "2026-12-01", "low": 100, "high": 110}],
    }
    for horizon in ("short_1m", "medium_3m", "long_12m"):
        result = build_fundamentals_findings(state(horizon), data)
        assert result["findings"]["guidance"]["items"][0]["low"] == 100
        for key in ("earnings", "estimates", "consensus_comparison"):
            assert key not in result["findings"]
            assert key not in result["unavailable"]


def _annual_cash_evidence():
    data = evidence()
    data["facts"]["cashflow"] = []
    for start, end, filed, operating, capex in (
        ("2024-01-01", "2024-12-31", "2025-02-01", 100, 20),
        ("2025-01-01", "2025-12-31", "2026-02-01", 160, 40),
    ):
        for name, tag, value in (
            ("Operating Cash Flow", "NetCashProvidedByUsedInOperatingActivities", operating),
            ("Capital Expenditure", "PaymentsToAcquirePropertyPlantAndEquipment", capex),
        ):
            row = fact(name, tag, value, start, end, filed)
            row["form"] = "10-K"
            data["facts"]["cashflow"].append(row)
    return data


def test_reported_fcf_takes_priority_and_same_definition_growth():
    data = _annual_cash_evidence()
    data["facts"]["reported_fcf"] = [
        {
            "value": 75,
            "unit": "USD",
            "start": "2024-01-01",
            "end": "2024-12-31",
            "filed_on": "2025-02-01",
            "source": "SEC EDGAR",
            "tag": "abc:FreeCashFlow",
            "verified_definition": "cash_flow_less_capex_and_principal",
        },
        {
            "value": 115,
            "unit": "USD",
            "start": "2025-01-01",
            "end": "2025-12-31",
            "filed_on": "2026-02-01",
            "source": "SEC EDGAR",
            "tag": "abc:FreeCashFlow",
            "verified_definition": "cash_flow_less_capex_and_principal",
        },
    ]
    result = build_fundamentals_findings(state("long_12m"), data)["findings"]["cash_flow"]
    assert result["reported_free_cash_flow"]["value"] == 115
    assert "derived_free_cash_flow" not in result
    assert result["reported_free_cash_flow_growth_yoy_pct"] == pytest.approx(53.333333333333336)
    assert result["free_cash_flow_growth_method"] == "issuer_reported"
    data["facts"]["reported_fcf"][0]["tag"] = "other:FreeCashFlow"
    result = build_fundamentals_findings(state("long_12m"), data)
    assert "reported_free_cash_flow_growth_yoy_pct" not in result["findings"]["cash_flow"]
    assert "cash_flow.free_cash_flow_growth_yoy_pct" in result["unavailable"]


@pytest.mark.parametrize("scenario", ["complete", "no_capex", "capex_only", "older", "empty"])
def test_reported_fcf_period_is_independent_of_cash_flow_statement(scenario):
    data = _annual_cash_evidence()
    data["facts"]["reported_fcf"] = [
        {"value": value, "unit": "USD", "start": f"{year}-01-01",
         "end": f"{year}-12-31", "filed_on": f"{year + 1}-02-01",
         "source": "SEC EDGAR", "tag": "abc:FreeCashFlow",
         "verified_definition": "issuer_definition"}
        for year, value in ((2024, 75), (2025, 115))
    ]
    rows = data["facts"]["cashflow"]
    if scenario == "no_capex":
        rows = [row for row in rows if row["metric"] != "Capital Expenditure"]
    elif scenario == "capex_only":
        rows = [row for row in rows if row["metric"] == "Capital Expenditure"]
    elif scenario == "older":
        rows = [row for row in rows if row["end"] == "2024-12-31"]
    elif scenario == "empty":
        rows = []
    data["facts"]["cashflow"] = rows

    cash = build_fundamentals_findings(state("long_12m"), data)["findings"]["cash_flow"]
    assert cash["reported_free_cash_flow"]["value"] == 115
    assert cash["reported_free_cash_flow"]["end"] == "2025-12-31"
    assert cash["prior_reported_free_cash_flow"]["value"] == 75
    assert cash["reported_free_cash_flow_growth_yoy_pct"] == pytest.approx(100 * 40 / 75)
    if scenario == "older":
        assert cash["statement_period_end"] == "2024-12-31"
        assert cash["reported_fcf_period_end"] == "2025-12-31"
        assert "period_end" not in cash
        assert cash["derived_free_cash_flow"]["period_end"] == "2024-12-31"
    else:
        assert cash["period_end"] == "2025-12-31"


def test_reported_fcf_comparison_rejects_different_definitions_with_older_statement():
    data = _annual_cash_evidence()
    data["facts"]["cashflow"] = [r for r in data["facts"]["cashflow"] if r["end"] == "2024-12-31"]
    data["facts"]["reported_fcf"] = [
        {"value": value, "unit": "USD", "start": f"{year}-01-01",
         "end": f"{year}-12-31", "filed_on": f"{year + 1}-02-01",
         "source": "SEC EDGAR", "tag": "abc:FreeCashFlow", "verified_definition": definition}
        for year, value, definition in ((2024, 75, "old"), (2025, 115, "new"))
    ]
    result = build_fundamentals_findings(state("long_12m"), data)
    assert result["findings"]["cash_flow"]["reported_free_cash_flow"]["value"] == 115
    assert "reported_free_cash_flow_growth_yoy_pct" not in result["findings"]["cash_flow"]
    assert result["unavailable"]["cash_flow.free_cash_flow_growth_yoy_pct"] == "comparable_prior_period_unavailable"


def test_guidance_currency_missing_marks_partial():
    data = evidence()
    data["sources"]["get_company_guidance"] = {
        "source": "SEC EDGAR",
        "guidance": [
            {
                "metric": "revenue",
                "currency": None,
                "filed_on": "2026-11-01",
                "period_ends": ["2027-01-24", "2027-01-31"],
                "low": 1,
                "high": 2,
            }
        ],
    }
    result = build_fundamentals_findings(state("short_1m"), data)
    assert result["status"] == "partial"
    assert result["unavailable"]["guidance.items[0].currency"] == "currency_could_not_be_verified"
    assert result["findings"]["guidance"]["items"][0]["period_end_candidates"] == [
        "2027-01-24",
        "2027-01-31",
    ]


def test_latest_quarter_uses_valid_comparable_period_and_small_numbers():
    data = evidence()
    data["sources"]["get_company_guidance"] = {
        "source": "SEC EDGAR",
        "guidance": [
            {
                "metric": "eps",
                "currency": "USD",
                "filed_on": "2026-11-01",
                "low": 0.000934,
                "high": 0.000935,
            }
        ],
    }
    result = build_fundamentals_findings(state("long_12m"), data)
    latest = result["findings"]["latest_quarter"]
    assert latest["revenue_growth_yoy_pct"] == 50
    assert latest["gross_margin_pct"] == 50
    assert latest["period_type"] == "standalone_quarter"
    assert result["findings"]["guidance"]["items"][0]["low"] == 0.000934


def test_valuation_roe_rounding_and_undated_reference_price():
    data = evidence()
    data["profile"] = {
        "source": "Yahoo Finance",
        "observed_on": "2026-12-11",
        "fields": {
            "forwardPE": 7.658668,
            "trailingPE": 13.6981735,
            "returnOnEquity": 1.17364,
            "debtToEquity": 14.517,
        },
    }
    data["sources"]["get_analyst_price_targets"] = {
        "source": "Yahoo Finance",
        "observed_on": "2026-12-11",
        "target_currency": "USD",
        "current": 127.53,
        "median": 230,
        "median_vs_reference_pct": 80.35,
    }
    result = build_fundamentals_findings(state("long_12m"), data)["findings"]
    assert result["valuation"]["forward_pe"] == 7.658668
    assert result["valuation"]["roe_pct"] == pytest.approx(117.364)
    assert "median_vs_reference_pct" not in result["price_targets"]
    assert result["price_targets"]["reference_price_date"] is None


def test_reported_q4_replaces_older_quarter_and_preserves_source():
    data = evidence()
    data["facts"]["income_statement"] = [
        row for row in data["facts"]["income_statement"] if row["end"] != "2026-09-30"
    ]
    annual = fact("Revenue", "Revenues", 133188, "2025-08-29", "2026-09-03", "2026-10-09")
    annual["form"] = "10-K"
    data["facts"]["income_statement"].append(annual)
    data["facts"]["release_quarter"] = {
        "period_type": "standalone_quarter",
        "period_end": "2026-09-03",
        "filed_on": "2026-09-30",
        "source": "SEC EDGAR",
        "source_url": "https://example.invalid/release",
        "currency": "USD",
        "basis": "gaap",
        "revenue": {"value": 54229000000, "unit": "USD", "end": "2026-09-03"},
        "gross_margin_pct": 86.75,
        "operating_margin_pct": 80.68,
        "revenue_growth_yoy_pct": 379.25,
    }
    result = build_fundamentals_findings(state("long_12m"), data)
    assert result["findings"]["latest_quarter"]["period_end"] == "2026-09-03"
    assert result["findings"]["latest_quarter"]["source_url"].endswith("release")
    assert "latest_available_standalone_quarter" not in result["findings"]
    assert "latest_quarter" not in result["unavailable"]
    assert result["findings"]["growth"]["fiscal_year_weeks"] == 53
    data["facts"]["release_quarter"]["filed_on"] = "2026-12-12"
    result = build_fundamentals_findings(state("long_12m"), data)
    assert "latest_quarter" not in result["findings"]
    assert result["unavailable"]["latest_quarter"] == "newer_annual_period_quarter_not_verified"


def test_negative_eps_and_derived_fcf_show_absolute_changes():
    data = _annual_cash_evidence()
    data["facts"]["income_statement"] = [
        fact("Revenue", "Revenues", 100, "2024-01-01", "2024-12-31", "2025-02-01"),
        fact("Revenue", "Revenues", 120, "2025-01-01", "2025-12-31", "2026-02-01"),
        fact(
            "Diluted EPS",
            "EarningsPerShareDiluted",
            -25.58,
            "2024-01-01",
            "2024-12-31",
            "2025-02-01",
            "USD/shares",
        ),
        fact(
            "Diluted EPS",
            "EarningsPerShareDiluted",
            -1.62,
            "2025-01-01",
            "2025-12-31",
            "2026-02-01",
            "USD/shares",
        ),
    ]
    for row in data["facts"]["income_statement"]:
        row["form"] = "10-K"
    for row in data["facts"]["cashflow"]:
        if row["end"] == "2024-12-31" and row["metric"] == "Operating Cash Flow":
            row["value"] = -10
    result = build_fundamentals_findings(state("long_12m"), data)
    assert result["findings"]["growth"]["eps_change_absolute"] == pytest.approx(23.96)
    assert result["findings"]["growth"]["eps_transition"] == "loss_narrowed"
    assert "eps_growth_yoy_pct" not in result["findings"]["growth"]
    cash = result["findings"]["cash_flow"]
    assert cash["prior_derived_free_cash_flow"]["value"] == -30
    assert cash["derived_free_cash_flow_change"] == 150
    assert cash["free_cash_flow_transition"] == "negative_to_positive"
    assert "derived_free_cash_flow_growth_yoy_pct" not in cash


def test_reported_table_periods_produce_growth_without_mixing_definitions():
    data = _annual_cash_evidence()
    data["facts"]["reported_fcf"] = [
        {
            "value": 62308000000,
            "unit": "USD",
            "start": "2025-01-01",
            "end": "2025-12-31",
            "filed_on": "2026-02-01",
            "source": "SEC EDGAR",
            "tag": "release:adjusted_free_cash_flow",
            "basis": "adjusted_non_gaap",
            "verified_definition": "release#table-1",
        },
        {
            "value": 3721000000,
            "unit": "USD",
            "start": "2024-01-01",
            "end": "2024-12-31",
            "filed_on": "2026-02-01",
            "source": "SEC EDGAR",
            "tag": "release:adjusted_free_cash_flow",
            "basis": "adjusted_non_gaap",
            "verified_definition": "release#table-1",
        },
    ]
    result = build_fundamentals_findings(state("long_12m"), data)["findings"]["cash_flow"]
    assert result["reported_free_cash_flow"]["value"] == 62308000000
    assert result["prior_reported_free_cash_flow"]["value"] == 3721000000
    assert result["reported_free_cash_flow_growth_yoy_pct"] == pytest.approx(1574.4961031980652)
    assert "derived_free_cash_flow_growth_yoy_pct" not in result


def test_medium_and_long_use_same_newer_q4_without_mixing_old_metrics():
    data = evidence()
    data["facts"]["income_statement"] = [
        r for r in data["facts"]["income_statement"] if r["end"] != "2026-09-30"
    ]
    annual = fact("Revenue", "Revenues", 500, "2025-09-04", "2026-09-03", "2026-10-01")
    annual["form"] = "10-K"
    data["facts"]["income_statement"].append(annual)
    data["facts"]["release_quarter"] = {
        "period_type": "standalone_quarter",
        "period_end": "2026-09-03",
        "filed_on": "2026-09-30",
        "source": "SEC EDGAR",
        "currency": "USD",
        "basis": "gaap",
        "revenue": {"value": 200, "unit": "USD", "end": "2026-09-03"},
        "gross_margin_pct": 80,
        "revenue_growth_yoy_pct": 70,
    }
    medium = build_fundamentals_findings(state("medium_3m"), data)
    long = build_fundamentals_findings(state("long_12m"), data)
    assert medium["findings"]["growth"]["revenue"]["end"] == "2026-09-03"
    assert medium["findings"]["profitability"]["gross_margin_pct"] == 80
    assert "operating_margin_pct" not in medium["findings"]["profitability"]
    assert medium["unavailable"]["growth.eps"] == "not_reported_for_selected_quarter"
    assert long["findings"]["latest_quarter"]["period_end"] == "2026-09-03"
    data["facts"]["release_quarter"]["filed_on"] = "2026-12-12"
    medium = build_fundamentals_findings(state("medium_3m"), data)
    assert medium["findings"]["growth"]["period_status"] == "latest_available_standalone_quarter"
    assert (
        medium["unavailable"]["growth.latest_quarter"] == "newer_annual_period_quarter_not_verified"
    )


def test_guidance_withdrawal_is_dated_evidence_not_empty():
    data = evidence()
    data["sources"]["get_company_guidance"] = {
        "source": "SEC EDGAR",
        "guidance": [],
        "guidance_unavailable": "Company withdrew guidance in its 2026-11-01 release.",
        "withdrawal_source_url": "https://example.com",
    }
    result = build_fundamentals_findings(state("short_1m"), data)
    assert result["status"] == "available"
    assert result["findings"]["guidance"] == {
        "status": "withdrawn",
        "source": "SEC EDGAR",
        "filed_on": "2026-11-01",
        "source_url": "https://example.com",
    }
    data["sources"]["get_company_guidance"]["withdrawal_filed_on"] = "2026-12-12"
    result = build_fundamentals_findings(state("short_1m"), data)
    assert result["status"] == "unavailable"
    assert "guidance" not in result["findings"]


def test_distinct_small_eps_values_keep_full_precision_and_valid_json():
    data = evidence()
    for row in data["facts"]["income_statement"]:
        if row["metric"] == "Diluted EPS":
            row["value"] = 0.014 if row["end"] == "2026-09-30" else 0.011
    result = build_fundamentals_findings(state(), data)
    growth = json.loads(json.dumps(result, allow_nan=False))["findings"]["growth"]
    assert growth["eps"]["value"] == 0.014
    assert growth["prior_eps"]["value"] == 0.011
    assert growth["eps_change_absolute"] == pytest.approx(0.003)
    assert growth["eps_growth_yoy_pct"] == pytest.approx(27.2727272727)


def test_reported_fcf_growth_does_not_depend_on_capex_or_operating_cash_flow():
    data = _annual_cash_evidence()
    data["facts"]["reported_fcf"] = [
        {
            "value": value,
            "unit": "USD",
            "start": start,
            "end": end,
            "filed_on": "2026-02-01",
            "source": "SEC EDGAR",
            "tag": "release:fcf",
            "basis": "adjusted_non_gaap",
            "verified_definition": "same-release-table",
        }
        for value, start, end in [
            (75, "2024-01-01", "2024-12-31"),
            (115, "2025-01-01", "2025-12-31"),
        ]
    ]
    for kept in ("all", "no_capex", "no_statements"):
        case = {**data, "facts": dict(data["facts"])}
        if kept == "no_capex":
            case["facts"]["cashflow"] = [
                r for r in data["facts"]["cashflow"] if r["metric"] != "Capital Expenditure"
            ]
        elif kept == "no_statements":
            case["facts"]["cashflow"] = []
        cash = build_fundamentals_findings(state("long_12m"), case)["findings"]["cash_flow"]
        assert cash["reported_free_cash_flow"]["value"] == 115
        assert cash["prior_reported_free_cash_flow"]["value"] == 75
        assert cash["reported_free_cash_flow_growth_yoy_pct"] == pytest.approx(53.3333333333)
    data["facts"]["reported_fcf"][0]["verified_definition"] = "different"
    result = build_fundamentals_findings(state("long_12m"), data)
    assert "reported_free_cash_flow_growth_yoy_pct" not in result["findings"]["cash_flow"]
