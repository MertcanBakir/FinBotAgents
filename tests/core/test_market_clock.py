from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest

from cli.validation import parse_analysis_date
from finbotagents.agents.analyst_support.collection import submit_context
from finbotagents.dataflows.date_window import get_current_date, withhold_live_profile
from finbotagents.market_clock import market_clock


@pytest.mark.parametrize("month", ["07", "12"])
def test_market_clock_survives_worker_handoff_and_restores_scope(month):
    stamp = datetime.fromisoformat(f"2026-{month}-17T05:00:00+03:00")
    stock_day = f"2026-{month}-16"
    utc_day = f"2026-{month}-17"
    with market_clock("stock", stamp), ThreadPoolExecutor(1) as pool:
        assert submit_context(pool, get_current_date).result() == stock_day
        assert withhold_live_profile(stock_day, "NVDA") is None
        with pytest.raises(ValueError, match="future"):
            parse_analysis_date(f"2026-{month}-18")
        assert parse_analysis_date(utc_day) == utc_day
        with market_clock("crypto"):
            assert parse_analysis_date(utc_day) == utc_day
            assert submit_context(pool, get_current_date).result() == utc_day
        assert get_current_date() == stock_day


@pytest.mark.parametrize(
    "stamp,public,stock,crypto",
    [
        ("2025-12-24T23:59:59", 24, 24, 24),
        ("2025-12-25T00:00:00", 25, 24, 24),
        ("2025-12-25T07:59:59", 25, 24, 25),
        ("2025-12-25T08:00:00", 25, 25, 25),
        ("2026-07-25T06:59:59", 25, 24, 25),
        ("2026-07-25T07:00:00", 25, 25, 25),
        ("2026-03-09T07:00:00", 9, 9, 9),
        ("2026-11-02T07:00:00", 2, 1, 2),
    ],
)
def test_calendar_boundaries(stamp, public, stock, crypto):
    from finbotagents.market_clock import analysis_market_day, application_day, today

    at = datetime.fromisoformat(stamp + "+03:00")
    with market_clock("stock", at):
        assert application_day().day == public
        assert today().day == stock
        assert analysis_market_day(application_day(), at) == today()
        with market_clock("crypto"):
            assert today().day == crypto
            assert analysis_market_day(application_day(), at, "crypto") == today()


def test_report_distinguishes_requested_date_and_market_date():
    from finbotagents.report_html import render_report

    state = {"analysis_date": "2025-12-25", "trade_date": "2025-12-24"}
    html = render_report("NVDA", state, None, [])
    assert "Analysis of 2025-12-25 (Europe/Istanbul)" in html
    assert "Market date: 2025-12-24" in html
