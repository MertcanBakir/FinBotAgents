from contextvars import ContextVar
from datetime import datetime, timezone
import json
import math
from time import monotonic
from pathlib import Path
from typing import Annotated

import yfinance as yf

from finbotagents.dataflows.date_window import (
    get_current_date,
    withhold_live_profile,
    withhold_undated_statements,
    withhold_undisclosed_trades,
)
from finbotagents.dataflows.errors import VendorUnavailableError, NoMarketDataError
from finbotagents.dataflows.config import get_config
from finbotagents.dataflows.files import replace_file
from finbotagents.dataflows.fundamentals_runtime import runtime
from finbotagents.dataflows.symbols import safe_ticker_component
from finbotagents.dataflows.net import vendor_reachable
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.sec_edgar import statement_capture
from finbotagents.dataflows.vendors.yahoo.common import (
    YAHOO_HOST,
    raise_for_empty,
    yf_retry,
)

# Quote currencies Yahoo gives in a minor unit, and the main unit of each.
_MAIN_UNIT = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}
profile_capture = ContextVar("yahoo_fundamentals_capture", default=None)


# copy_context propagates the identity lookup into each parallel analyst task.
# Keep this short-lived input out of graph state, telemetry and LLM prompts.
_identity_observation = ContextVar("yahoo_identity_observation", default=None)


def recent_identity_profile(symbol, day):
    current = _identity_observation.get()
    if current is None or runtime.get() is None:
        return {}
    key, observed, started, cache_dir, info = current
    if cache_dir != get_config()["data_cache_dir"]:
        return {}
    if key != symbol or observed != day or day != get_current_date() or monotonic() - started > 300:
        return {}
    return info


def record_profile_reuse(day):
    stats = runtime.get()
    stats["cache_hit"] = stats.get("cache_hit", 0) + 1
    stats["profile_cache"] = {"source": "Yahoo Finance", "observed_on": day}


# Cache only complete valuation profiles; failed and partial responses never
# overwrite a usable observation. Same-day and 24-hour limits avoid lookahead.
def _complete_profile(info):
    if not isinstance(info, dict) or not isinstance(info.get("currency"), str) or not info["currency"].strip():
        return False
    return all(isinstance(info.get(k), (int, float)) and not isinstance(info[k], bool)
               and math.isfinite(info[k]) and info[k] > 0
               for k in ("marketCap", "trailingPE", "forwardPE"))

def _profile_path(symbol, day=None):
    day = day or get_current_date()
    return Path(get_config()["data_cache_dir"]) / "yahoo_profiles" / (safe_ticker_component(symbol) + "-" + day + ".json")

def _write_profile(symbol, info, day):
    if not _complete_profile(info):
        return
    try:
        payload = json.dumps({"symbol": symbol, "observed_on": day,
                              "saved_at": datetime.now(timezone.utc).isoformat(), "info": info}, allow_nan=False)
        path = _profile_path(symbol, day)
        path.parent.mkdir(parents=True, exist_ok=True)
        replace_file(path, lambda temp: Path(temp).write_text(payload, encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        pass

def _read_profile(symbol, day):
    try:
        payload = json.loads(_profile_path(symbol, day).read_text(encoding="utf-8"))
        saved = datetime.fromisoformat(payload["saved_at"])
        age = (datetime.now(timezone.utc) - saved).total_seconds()
        if (payload["symbol"] == symbol and payload["observed_on"] == day
                and 0 <= age <= 86400 and _complete_profile(payload["info"])):
            return payload["info"]
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass
    return None

def get_fundamentals(
    ticker: Annotated[str, "ticker symbol of the company"],
    as_of_date: Annotated[str, "analysis date in YYYY-MM-DD format"] = None
):
    """Get company fundamentals overview from yfinance.

    ``Ticker.info`` is a present-day snapshot with no historical vintage, so a
    past ``as_of_date`` withholds it through the shared point-in-time guard
    (``date_window.withhold_live_profile``, #1300).
    """
    canonical = normalize_symbol(ticker)

    # Guard before the request: the response would only be discarded, and the
    # answer does not depend on it.
    withheld = withhold_live_profile(as_of_date, canonical)
    if withheld:
        return withheld

    stats = runtime.get()
    if stats is not None:
        stats["yahoo_profile_requested"] = True
    day = get_current_date()
    initial = recent_identity_profile(canonical, day)
    # Loss-making issuers may legitimately have no trailing P/E. Preserve
    # their usable quote and forward metrics without inventing a multiple.
    if _complete_profile(initial) or (
        initial.get("currency") and initial.get("marketCap")
        and (initial.get("forwardPE") or initial.get("currentPrice"))
    ):
        record_profile_reuse(day)
        return _format_profile(canonical, initial, day, True, profile_capture.get())
    cached = False
    failure = None
    try:
        info = yf_retry(lambda: yf.Ticker(canonical).info)
        if not isinstance(info, dict) or not any(info.get(k) is not None for k in (
            "marketCap", "trailingPE", "forwardPE", "longName", "sector", "industry"
        )):
            raise_for_empty(ticker, canonical, "fundamentals")
    except (VendorUnavailableError, NoMarketDataError) as exc:
        if stats is None:
            raise
        failure = exc
        info = {}

    if stats is not None:
        if _complete_profile(info):
            if monotonic() < stats.get("deadline", math.inf):
                _write_profile(canonical, info, day)
        else:
            # Keep a single coherent valuation snapshot, never splice together prices.
            saved = _read_profile(canonical, day)
            if saved:
                stats["cache_hit"] += 1
                stats["profile_cache"] = {"source": "Yahoo Finance", "observed_on": day}
                cached = True
                info = saved
            else:
                stats["cache_miss"] += 1
                if failure is not None:
                    raise failure
            stats.setdefault("provider_failures", []).append({
                "method": "get_fundamentals", "provider": "yfinance",
                "reason": str(failure)[:200] if failure else "Incomplete valuation profile",
            })
    return _format_profile(canonical, info, day, cached, profile_capture.get())


def cached_profile_on_timeout(ticker, trade_date, capture):
    """Read locally if the standard Yahoo request outlives the collection window."""
    day = get_current_date()
    if trade_date != day:
        return None
    canonical = normalize_symbol(ticker)
    info = _read_profile(canonical, day)
    if not info:
        return None
    return _format_profile(canonical, info, day, True, capture)


def _format_profile(canonical, info, day, cached, capture):
    if capture is not None:
        capture.update({"source": "Yahoo Finance", "observed_on": day,
                        "cache_used": cached, "partial": not _complete_profile(info),
                        "fields": {key: info.get(key) for key in
                                   ("forwardPE", "trailingPE", "returnOnEquity", "debtToEquity", "financialCurrency", "currency")}})

    # Yahoo gives these two in percent (dividendYield 0.41 is 0.41%; debtToEquity
    # 78.4 is 78.4%, a ratio of 0.78) but the margins and returns as fractions,
    # so each carries its unit.
    dividend_yield, debt_to_equity = info.get("dividendYield"), info.get("debtToEquity")
    # Money figures come in three currencies (#1456): price levels in the quote
    # currency, which can be a minor unit (London in pence, GBp); market cap and
    # per-share figures in that currency's main unit (GBP), as Yahoo's own P/E
    # and P/B are computed against them; income figures in the currency the
    # company reports in (an ADR quotes in USD, reports in TWD), or bare when
    # Yahoo does not say which.
    quote = info.get("currency")
    main = _MAIN_UNIT.get(quote, quote)
    reported = info.get("financialCurrency")

    def money(key, currency):
        value = info.get(key)
        return None if value is None else f"{value} {currency}" if currency else value

    fields = [
        ("Name", info.get("longName")),
        ("Sector", info.get("sector")),
        ("Industry", info.get("industry")),
        ("Market Cap", money("marketCap", main)),
        ("PE Ratio (TTM)", info.get("trailingPE")),
        ("Forward PE", info.get("forwardPE")),
        ("PEG Ratio", info.get("pegRatio")),
        ("Price to Book", info.get("priceToBook")),
        ("EPS (TTM)", money("trailingEps", main)),
        ("Forward EPS", money("forwardEps", main)),
        ("Dividend Yield", None if dividend_yield is None else f"{dividend_yield}%"),
        ("Beta", info.get("beta")),
        ("52 Week High", money("fiftyTwoWeekHigh", quote)),
        ("52 Week Low", money("fiftyTwoWeekLow", quote)),
        ("50 Day Average", money("fiftyDayAverage", quote)),
        ("200 Day Average", money("twoHundredDayAverage", quote)),
        ("Revenue (TTM)", money("totalRevenue", reported)),
        ("Gross Profit", money("grossProfits", reported)),
        ("EBITDA", money("ebitda", reported)),
        ("Net Income", money("netIncomeToCommon", reported)),
        ("Profit Margin", info.get("profitMargins")),
        ("Operating Margin", info.get("operatingMargins")),
        ("Return on Equity", info.get("returnOnEquity")),
        ("Return on Assets", info.get("returnOnAssets")),
        ("Debt to Equity", None if debt_to_equity is None
         else f"{debt_to_equity}% ({debt_to_equity / 100:.2f}x)"),
        ("Current Ratio", info.get("currentRatio")),
        ("Book Value", money("bookValue", main)),
        ("Free Cash Flow", money("freeCashflow", reported)),
    ]

    lines = [f"{label}: {v}" for label, v in fields if v is not None]

    # yfinance returns a stub dict (e.g. {"trailingPegRatio": None}) for
    # unknown symbols, so `info` is truthy but every field is empty. Treat
    # "no usable fields" as no data rather than emitting a bare header the
    # agent might fabricate around.
    if not lines:
        raise_for_empty(ticker, canonical, "fundamental fields")

    provenance = f"Source: Yahoo Finance; observed on: {day}" + ("; cached observation" if cached else "")
    return f"# Company Fundamentals for {canonical}\n{provenance}\n\n" + "\n".join(lines)


def _statement(ticker, freq, as_of_date, title, quarterly_attr, annual_attr) -> str:
    """One financial statement as CSV, for a run dated today."""
    canonical = normalize_symbol(ticker)
    withheld = withhold_undated_statements(as_of_date, canonical, title)
    if withheld:
        return withheld
    what = title.lower()
    attr = quarterly_attr if freq.lower() == "quarterly" else annual_attr
    data = yf_retry(lambda: getattr(yf.Ticker(canonical), attr))
    if data is None or data.empty:
        raise_for_empty(ticker, canonical, f"{what} data")
    capture = statement_capture.get()
    profile = profile_capture.get() or {}
    currency = profile.get("fields", {}).get("financialCurrency")
    if capture is not None and title == "Balance Sheet" and currency:
        records = []
        for label, aliases in (("Total Assets", ("Total Assets",)),
                               ("Current Assets", ("Current Assets",)),
                               ("Cash and Equivalents", ("Cash And Cash Equivalents",)),
                               ("Current Liabilities", ("Current Liabilities",)),
                               ("Total Liabilities", ("Total Liabilities Net Minority Interest",)),
                               ("Stockholders Equity", ("Stockholders Equity",))):
            for alias in aliases:
                if alias not in data.index:
                    continue
                for end, value in data.loc[alias].items():
                    try:
                        number = float(value)
                        period_end = end.date().isoformat()
                    except (TypeError, ValueError, AttributeError):
                        continue
                    records.append({"metric": label, "tag": alias, "unit": currency, "value": number,
                                    "start": None, "end": period_end, "filed_on": None,
                                    "observed_on": get_current_date(), "source": "Yahoo Finance"})
                break
        capture["balance_sheet"] = records
    return f"# {title} data for {canonical} ({freq})\n" + data.to_csv()


def get_balance_sheet(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None
):
    """Get balance sheet data from yfinance."""
    return _statement(ticker, freq, as_of_date, "Balance Sheet", "quarterly_balance_sheet", "balance_sheet")


def get_cashflow(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None
):
    """Get cash flow data from yfinance."""
    return _statement(ticker, freq, as_of_date, "Cash Flow", "quarterly_cashflow", "cashflow")


def get_income_statement(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None
):
    """Get income statement data from yfinance."""
    return _statement(ticker, freq, as_of_date, "Income Statement", "quarterly_income_stmt", "income_stmt")


def get_insider_transactions(
    ticker: Annotated[str, "ticker symbol of the company"],
    as_of_date: Annotated[str | None, "analysis date, yyyy-mm-dd"] = None,
):
    """Get insider transactions data from yfinance, for a run dated today."""
    canonical = normalize_symbol(ticker)
    withheld = withhold_undisclosed_trades(as_of_date, canonical)
    if withheld:
        return withheld
    data = yf_retry(lambda: yf.Ticker(canonical).insider_transactions)

    # Empty is normal here (many valid symbols have no insider filings),
    # so report it plainly rather than treating the symbol as invalid.
    if data is None or data.empty:
        if not vendor_reachable(YAHOO_HOST):
            raise VendorUnavailableError("Yahoo Finance is unreachable; insider filings were not retrieved")
        return f"No insider transactions reported for symbol '{canonical}'"

    return f"# Insider Transactions data for {canonical}\n" + data.to_csv()


def get_company_profile(ticker: str) -> dict:
    """Yahoo's current profile for ``ticker``: name, sector, industry and the like."""
    canonical = normalize_symbol(ticker)
    info = yf_retry(lambda: yf.Ticker(canonical).info) or {}
    # The graph resolves identity before analysts start. Keep this complete
    # observation available even if the subsequent analyst request times out.
    day = get_current_date()
    _identity_observation.set((canonical, day, monotonic(), get_config()["data_cache_dir"], dict(info)))
    _write_profile(canonical, info, day)
    return info
