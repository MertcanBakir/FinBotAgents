from datetime import date, timedelta

import pytest
from dateutil.relativedelta import relativedelta

from finbotagents.agents.analyst_support.macro.evidence import macro_news_only, macro_windows
from finbotagents.agents.analyst_support.macro.findings import calculate_macro
from finbotagents.dataflows.vendors import fred
from finbotagents.technical_analysis.reporting import render_zones
from finbotagents.technical_analysis.zones import ZoneEvidence


@pytest.mark.parametrize('horizon,inflation,monthly,daily', [
    ('short_1m', 15, 6, 3), ('medium_3m', 18, 12, 6), ('long_12m', 27, 24, 12),
])
def test_windows_follow_horizon_and_cover_annual_inflation(horizon, inflation, monthly, daily):
    end = date(2026, 11, 19)
    windows = dict(macro_windows(str(end), horizon))
    assert windows['cpi'] == (end - (end - relativedelta(months=inflation))).days
    assert windows['core_pce'] == windows['cpi']
    assert windows['unemployment'] == (end - (end - relativedelta(months=monthly))).days
    assert windows['fed_funds_rate'] == windows['unemployment']
    assert windows['10y_treasury'] == (end - (end - relativedelta(months=daily))).days + 10
    assert windows['yield_curve'] == windows['10y_treasury']


def _calculate(indicator, points, horizon="long_12m"):
    data = {"series_id": fred.resolve_series_id(indicator), "vintage_date": "2026-11-19",
            "observations": [{"date": day, "value": str(value)} for day, value in points]}
    return calculate_macro({"series": {indicator: data}}, "2026-11-19", horizon)[indicator]


def test_inflation_uses_exact_calendar_references():
    entry = _calculate("cpi", [("2025-10-01", 100), ("2026-09-01", 103), ("2026-10-01", 104)])
    assert entry["values"]["yoy_pct"] == pytest.approx(4)
    assert entry["values"]["mom_pct"] == pytest.approx(100 / 103)
    assert entry["references"]["yoy_pct"] == "2025-10-01"
    missing = _calculate("cpi", [("2025-11-01", 100), ("2026-10-01", 104)])
    assert missing["errors"]["yoy_pct"] == "reference_observation_missing"


def test_rates_use_basis_points_and_unemployment_uses_percentage_points():
    points = [("2026-09-01", 4), ("2026-10-01", 4.25)]
    assert _calculate("fed_funds_rate", points)["values"]["change_1m_bps"] == 25
    assert _calculate("unemployment", points)["values"]["change_1m_pp"] == .25


def test_daily_change_uses_prior_observation_with_bounded_weekend_gap():
    points = [("2026-10-16", 4), ("2026-11-18", 4.25)]
    entry = _calculate("10y_treasury", points)
    assert entry["values"]["change_1m_bps"] == 25
    assert entry["references"]["change_1m_bps"] == "2026-10-16"
    stale = _calculate("10y_treasury", [("2026-10-01", 4), ("2026-11-18", 4.25)])
    assert stale["errors"]["change_1m_bps"] == "reference_observation_missing"


def test_daily_annual_reference_survives_fred_table_truncation(monkeypatch):
    latest = date(2026, 11, 18)
    points = [{"date": "2025-11-18", "value": "4.00"}]
    points += [{"date": str(latest - timedelta(days=i)), "value": "4.25"} for i in reversed(range(100))]
    def request(path, params):
        assert params["realtime_start"] == params["realtime_end"] == "2026-11-19"
        return ({"seriess": [{"title": "Treasury", "units": "Percent", "frequency": "Daily"}]}
                if path == "series" else {"observations": points})
    monkeypatch.setattr(fred, "_request", request)
    raw, available = fred._fetch_report("DGS10", "2026-11-19", "2025-11-09", "2026-11-19")
    assert available and "| 2025-11-18 |" not in raw
    assert '"2025-11-18": "4.00"' in raw
    entry = _calculate("10y_treasury", [(p["date"], p["value"]) for p in points])
    assert entry["values"]["change_12m_bps"] == 25


def test_macro_headlines_exclude_company_only_stories():
    text = '## Global\n### NVIDIA CEO news\ncompany\n### Fed interest rate decision\nmacro'
    filtered = macro_news_only(text)
    assert 'NVIDIA' not in filtered and 'Fed interest rate decision' in filtered
    assert macro_news_only('## Global\n### NVIDIA CEO news\ncompany').startswith('NO_DATA_AVAILABLE:')


def test_zone_display_rounding_does_not_change_calculated_bounds():
    zone = ZoneEvidence(252, 'support', date(2026, 1, 1), (211.5891, 215.4711))
    rendered = render_zones([zone])
    assert '211.59–215.47' in rendered
    assert zone.bounds == (211.5891, 215.4711)
