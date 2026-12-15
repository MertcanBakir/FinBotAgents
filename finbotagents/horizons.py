"""Shared analysis horizons and their technical and fundamental data windows."""

from typing import Literal

AnalysisHorizon = Literal["short_1m", "medium_3m", "long_12m"]

HORIZON_LABELS = {
    "short_1m": {"en": "Short (1 month)", "tr": "Kısa (1 ay)"},
    "medium_3m": {"en": "Medium (3 months)", "tr": "Orta (3 ay)"},
    "long_12m": {"en": "Long (12 months)", "tr": "Uzun (12 ay)"},
}

HORIZON_CONFIG = {
    "short_1m": {
        "news_days": 30, "news_social_days": 30, "news_insider_days": 30, "news_social": True,
        "macro_months": {"inflation": 15, "monthly": 6, "daily": 3}, "macro_change_months": 1, "macro_inflation_fields": ("mom_pct", "yoy_pct"), "macro_unemployment": False,
        "market_groups": ("ema", "rsi", "macd", "atr", "rvol", "roc", "obv", "bollinger"),
        "target_days": 21,
        "history_rows": 180,
        "fundamentals_lookback_months": 7,
        "fundamentals_groups": ("guidance",),
        "fundamentals_required_groups": ("guidance",),
        "fundamentals_period": "quarter",
        "fundamentals_margins": (),
        "fundamentals_valuation_fields": (),
        "primary_timeframe": "1d",
        "sma": (20, 50),
        "ema": (10, 20),
        "macd": (8, 21, 5),
        "rsi": 14,
        "bollinger": (20, 2),
        "atr": 14,
        "vwma": 20,
        "mfi": 14,
        "roc": (5, 20),
        "rvol": 20,
        "adx": 14,
        "zone_lookback": 63,
        "obv_lookback": 20,
    },
    "medium_3m": {
        "news_days": 30, "news_social_days": 30, "news_insider_days": 90, "news_social": False,
        "macro_months": {"inflation": 18, "monthly": 12, "daily": 6}, "macro_change_months": 3, "macro_inflation_fields": ("mom_pct", "yoy_pct", "yoy_change_3m_pp"), "macro_unemployment": True,
        "market_groups": ("sma", "ema", "rsi", "macd", "adx", "rvol", "atr", "roc", "obv"),
        "target_days": 63,
        "history_rows": 350,
        "fundamentals_lookback_months": 13,
        "fundamentals_groups": ("guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation"),
        "fundamentals_required_groups": ("guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation"),
        "fundamentals_period": "quarter",
        "fundamentals_margins": ("gross_margin_pct", "operating_margin_pct"),
        "fundamentals_valuation_fields": (("forward_pe", "forwardPE"), ("trailing_pe", "trailingPE")),
        "primary_timeframe": "1d",
        "sma": (50, 200),
        "ema": (20, 50),
        "macd": (12, 26, 9),
        "rsi": 14,
        "bollinger": (20, 2),
        "atr": 14,
        "vwma": 50,
        "mfi": 14,
        "roc": (20, 63),
        "rvol": 20,
        "adx": 14,
        "zone_lookback": 126,
        "obv_lookback": 63,
    },
    "long_12m": {
        "news_days": 30, "news_social_days": 30, "news_insider_days": 180, "news_social": False,
        "macro_months": {"inflation": 27, "monthly": 24, "daily": 12}, "macro_change_months": 12, "macro_inflation_fields": ("yoy_pct", "yoy_change_12m_pp"), "macro_unemployment": True,
        "market_groups": ("sma", "roc", "macd", "atr", "adx"),
        "target_days": 252,
        "history_rows": 1000,
        "fundamentals_lookback_months": 13,
        "fundamentals_groups": ("guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation"),
        "fundamentals_required_groups": ("guidance", "growth", "profitability", "liquidity", "cash_flow", "valuation", "latest_quarter"),
        "fundamentals_period": "annual",
        "fundamentals_margins": ("gross_margin_pct", "operating_margin_pct", "net_margin_pct"),
        "fundamentals_valuation_fields": (("forward_pe", "forwardPE"), ("trailing_pe", "trailingPE"),
                                          ("roe_pct", "returnOnEquity"),
                                          ("debt_to_equity_pct", "debtToEquity")),
        "primary_timeframe": "1d",
        "sma": (50, 200),
        "ema": (50, 100),
        "macd": (24, 52, 18),
        "rsi": 28,
        "bollinger": (50, 2),
        "atr": 21,
        "vwma": 50,
        "mfi": 28,
        "roc": (63, 252),
        "rvol": 63,
        "adx": 21,
        "zone_lookback": 252,
        "obv_lookback": 252,
    },
}


def parse_analysis_horizon(value: str | None) -> AnalysisHorizon:
    if not isinstance(value, str) or value not in HORIZON_CONFIG:
        raise ValueError(f"Choose an analysis horizon: {', '.join(HORIZON_CONFIG)}")
    return value


def horizon_context(horizon: AnalysisHorizon) -> str:
    target_days = HORIZON_CONFIG[horizon]["target_days"]
    return f"Analysis horizon: {HORIZON_LABELS[horizon]['en']} (target: {target_days} trading days)."


def horizon_label(horizon: AnalysisHorizon, language: str) -> str:
    language = language.strip().casefold()
    return HORIZON_LABELS[horizon]["tr" if language in {"tr", "turkish", "türkçe"} else "en"]
