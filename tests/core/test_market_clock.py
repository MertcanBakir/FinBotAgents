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
            parse_analysis_date(utc_day)
        with market_clock("crypto"):
            assert parse_analysis_date(utc_day) == utc_day
            assert submit_context(pool, get_current_date).result() == utc_day
        assert get_current_date() == stock_day
