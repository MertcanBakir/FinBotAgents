"""Reusable deterministic financial evidence for analyst tests."""

from datetime import date, timedelta

from dateutil.relativedelta import relativedelta

from finbotagents.agents.analyst_support.macro import findings as m

DAY = "2026-12-11"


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


def fundamentals_evidence():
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


def macro_evidence():
    monthly = [{'date': str(date(2024, 9, 1) + relativedelta(months=i)), 'value': str(100 + i)} for i in range(27)]
    daily = [{'date': str(date.fromisoformat(DAY) - timedelta(days=i)), 'value': str(4 + i / 1000)} for i in range(450)]
    return {'series': {name: {'series_id': sid, 'vintage_date': DAY, 'observations': monthly if name in {'cpi', 'core_pce', 'fed_funds_rate', 'unemployment'} else daily} for name in m.MACRO_INDICATORS for sid in [m.resolve_series_id(name)]}, 'news': '## Global\n### Fed interest rate decision\nnews'}
