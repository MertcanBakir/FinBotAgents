"""Horizon-aware macro evidence preparation, with bounded model input."""
import re
from datetime import date

from dateutil.relativedelta import relativedelta

from finbotagents.horizons import HORIZON_CONFIG, parse_analysis_horizon


def macro_windows(trade_date, horizon):
    horizon = parse_analysis_horizon(horizon)
    windows = HORIZON_CONFIG[horizon]["macro_months"]
    inflation, monthly, daily = windows["inflation"], windows["monthly"], windows["daily"]
    end = date.fromisoformat(trade_date)
    def days(months):
        return (end - (end - relativedelta(months=months))).days
    # Daily observations may end before the requested date (weekends/holidays).
    # Keep a small boundary buffer so a 12-month comparison is still reachable.
    return (("cpi", days(inflation)), ("core_pce", days(inflation)),
            ("fed_funds_rate", days(monthly)), ("10y_treasury", days(daily) + 10),
            ("unemployment", days(monthly)), ("yield_curve", days(daily) + 10))


def macro_news_only(data):
    """Keep headlines with explicit economy/policy signals, not generic company news."""
    if not isinstance(data, str) or '\n### ' not in data:
        return data
    prefix, *articles = data.split('\n### ')
    signal = re.compile(r'\b(fed|federal reserve|central bank|interest rates?|inflation|cpi|pce|gdp|'
                        r'unemployment|jobs report|payrolls|recession|treasury|bond yields?|'
                        r'tariffs?|monetary|fiscal|oil prices?|economic growth)\b', re.I)
    kept = [article for article in articles if signal.search(article.splitlines()[0])]
    return (prefix + '\n### ' + '\n### '.join(kept) if kept
            else 'NO_DATA_AVAILABLE: No relevant macro headlines in the returned search sample.')
