"""Plain data functions. Collectors supply the instrument and analysis cutoff."""

from typing import Literal

from finbotagents.dataflows.date_window import as_of, as_of_window
from finbotagents.dataflows.router import route_to_vendor


def get_fundamentals(ticker: str, curr_date: str, trade_date: str = "") -> str:
    return route_to_vendor("get_fundamentals", ticker, as_of(curr_date, trade_date))


def _frequency(freq: str) -> str:
    if freq not in ("quarterly", "annual"):
        raise ValueError("Invalid statement frequency")
    return freq


def get_balance_sheet(
    ticker: str,
    freq: Literal["annual", "quarterly"] = "quarterly",
    curr_date: str | None = None,
    trade_date: str = "",
) -> str:
    return route_to_vendor(
        "get_balance_sheet", ticker, _frequency(freq), as_of(curr_date, trade_date)
    )


def get_cashflow(
    ticker: str,
    freq: Literal["annual", "quarterly"] = "quarterly",
    curr_date: str | None = None,
    trade_date: str = "",
) -> str:
    return route_to_vendor("get_cashflow", ticker, _frequency(freq), as_of(curr_date, trade_date))


def get_income_statement(
    ticker: str,
    freq: Literal["annual", "quarterly"] = "quarterly",
    curr_date: str | None = None,
    trade_date: str = "",
) -> str:
    return route_to_vendor(
        "get_income_statement", ticker, _frequency(freq), as_of(curr_date, trade_date)
    )


def get_company_guidance(
    ticker: str, curr_date: str | None = None, trade_date: str = ""
) -> dict | str:
    return route_to_vendor("get_company_guidance", ticker, as_of(curr_date, trade_date))


def get_analyst_price_targets(
    ticker: str, curr_date: str | None = None, trade_date: str = ""
) -> dict | str:
    return route_to_vendor("get_analyst_price_targets", ticker, as_of(curr_date, trade_date))


def get_valuation_benchmarks(
    ticker: str, curr_date: str | None = None, trade_date: str = ""
) -> dict:
    day = as_of(curr_date, trade_date)
    result = {}
    for key, method in (
        ("industry", "get_industry_pe"),
        ("company_history", "get_company_pe_history"),
    ):
        try:
            result[key] = route_to_vendor(method, ticker, day)
        except Exception as exc:
            result[key] = {"unavailable": f"Data could not be retrieved ({type(exc).__name__})."}
    return result


def get_news(ticker: str, start_date: str, end_date: str, trade_date: str = "") -> str:
    try:
        start_date, end_date = as_of_window(start_date, end_date, trade_date)
    except ValueError as e:
        return str(e)
    return route_to_vendor("get_news", ticker, start_date, end_date)


def get_global_news(
    curr_date: str,
    look_back_days: int | None = None,
    limit: int | None = None,
    trade_date: str = "",
    sector_query: str | None = None,
    sector_only: bool = False,
) -> str:
    options = {"sector_query": sector_query} if sector_query else {}
    if sector_only:
        options["sector_only"] = True
    return route_to_vendor(
        "get_global_news", as_of(curr_date, trade_date), look_back_days, limit, **options
    )


def get_insider_transactions(ticker: str, trade_date: str = "") -> str:
    return route_to_vendor("get_insider_transactions", ticker, trade_date or None)
