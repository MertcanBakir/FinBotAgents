import json

from finbotagents.dataflows.date_window import (
    get_current_date,
    withhold_live_profile,
    withhold_undated_statements,
)
from finbotagents.dataflows.vendors.alpha_vantage.common import _make_api_request
from finbotagents.dataflows.vendors.sec_edgar import statement_capture


def get_fundamentals(ticker: str, as_of_date: str = None) -> str:
    """
    Retrieve comprehensive fundamental data for a given ticker symbol using Alpha Vantage.

    OVERVIEW serves only present-day values and carries no historical vintage, so
    a past ``as_of_date`` withholds it rather than leaking post-decision figures
    into a backtest (#1300); so are the statement endpoints below, which carry
    no filing date.

    Args:
        ticker (str): Ticker symbol of the company
        as_of_date (str): Analysis date, yyyy-mm-dd

    Returns:
        str: Company overview data including financial ratios and key metrics
    """
    withheld = withhold_live_profile(as_of_date, ticker)
    if withheld:
        return withheld

    params = {
        "symbol": ticker,
    }

    return _make_api_request("OVERVIEW", params)


def get_balance_sheet(ticker: str, freq: str = "quarterly", as_of_date: str = None):
    """Retrieve balance sheet data for a given ticker symbol using Alpha Vantage."""
    withheld = withhold_undated_statements(as_of_date, ticker, "Balance Sheet")
    if withheld:
        return withheld
    result = _make_api_request("BALANCE_SHEET", {"symbol": ticker})
    capture = statement_capture.get()
    if capture is not None:
        try:
            payload = json.loads(result) if isinstance(result, str) else result
            records = []
            for row in payload.get("quarterlyReports", []):
                unit, end = row.get("reportedCurrency"), row.get("fiscalDateEnding")
                if not unit or not end:
                    continue
                for label, tag in (
                    ("Total Assets", "totalAssets"),
                    ("Current Assets", "totalCurrentAssets"),
                    ("Cash and Equivalents", "cashAndCashEquivalentsAtCarryingValue"),
                    ("Current Liabilities", "totalCurrentLiabilities"),
                    ("Stockholders Equity", "totalShareholderEquity"),
                ):
                    try:
                        value = float(row[tag])
                    except (KeyError, TypeError, ValueError):
                        continue
                    records.append(
                        {
                            "metric": label,
                            "tag": tag,
                            "unit": unit,
                            "value": value,
                            "start": None,
                            "end": end,
                            "filed_on": None,
                            "observed_on": get_current_date(),
                            "source": "Alpha Vantage",
                        }
                    )
            capture["balance_sheet"] = records
        except (ValueError, AttributeError, TypeError):
            pass
    return result


def get_cashflow(ticker: str, freq: str = "quarterly", as_of_date: str = None):
    """Retrieve cash flow statement data for a given ticker symbol using Alpha Vantage."""
    withheld = withhold_undated_statements(as_of_date, ticker, "Cash Flow")
    if withheld:
        return withheld
    return _make_api_request("CASH_FLOW", {"symbol": ticker})


def get_income_statement(ticker: str, freq: str = "quarterly", as_of_date: str = None):
    """Retrieve income statement data for a given ticker symbol using Alpha Vantage."""
    withheld = withhold_undated_statements(as_of_date, ticker, "Income Statement")
    if withheld:
        return withheld
    return _make_api_request("INCOME_STATEMENT", {"symbol": ticker})
