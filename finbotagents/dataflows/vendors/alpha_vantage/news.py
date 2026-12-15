
import json
from datetime import UTC, datetime

from finbotagents.dataflows.config import get_config
from finbotagents.dataflows.date_window import withhold_undisclosed_trades
from finbotagents.dataflows.vendors.alpha_vantage.common import (
    _make_api_request,
    format_datetime_for_api,
)


class AlphaNewsEvidence(str):
    def __new__(cls, text, articles, invalid_date_count, updated_count):
        value = super().__new__(cls, text)
        value.articles = articles
        value.invalid_date_count = invalid_date_count
        value.updated_count = updated_count
        value.source = 'Alpha Vantage'
        return value


def get_news(ticker, start_date, end_date) -> dict[str, str] | str:
    """Returns live and historical market news & sentiment data from premier news outlets worldwide.

    Covers stocks, cryptocurrencies, forex, and topics like fiscal policy, mergers & acquisitions, IPOs.

    Args:
        ticker: Stock symbol for news articles.
        start_date: Start date for news search.
        end_date: End date for news search.

    Returns:
        Dictionary containing news sentiment data or JSON string.
    """

    # Without a limit the endpoint returns 50 articles, each with per-ticker
    # sentiment arrays, and all of it reaches the prompt.
    params = {
        "tickers": ticker,
        "time_from": format_datetime_for_api(start_date),
        "time_to": format_datetime_for_api(end_date, end_of_day=True),
        "limit": str(get_config()["news_article_limit"]),
    }

    result = _make_api_request("NEWS_SENTIMENT", params)
    try:
        payload = json.loads(result) if isinstance(result, str) else result
        if not isinstance(payload, dict) or not isinstance(payload.get('feed'), list):
            return result
        start = datetime.strptime(start_date, '%Y-%m-%d').date()
        end = datetime.strptime(end_date, '%Y-%m-%d').date()
        kept = []
        invalid_dates = updated_count = 0
        for article in payload['feed']:
            if not isinstance(article, dict):
                continue
            try:
                stamp = datetime.strptime(article.get('time_published', ''), '%Y%m%dT%H%M%S').replace(tzinfo=UTC)
            except (TypeError, ValueError):
                invalid_dates += 1
                continue
            updated = article.get('updated_at')
            if updated:
                try:
                    revision = datetime.fromisoformat(str(updated).replace('Z', '+00:00'))
                    revision = revision.replace(tzinfo=UTC) if revision.tzinfo is None else revision.astimezone(UTC)
                    if revision.date() > end:
                        updated_count += 1
                        continue
                except ValueError:
                    updated_count += 1
                    continue
            if start <= stamp.date() <= end:
                kept.append(article)
        payload['feed'] = kept
        if 'items' in payload:
            payload['items'] = str(len(kept))
        return AlphaNewsEvidence(json.dumps(payload, ensure_ascii=False, allow_nan=False), kept,
                                 invalid_dates, updated_count)
    except (ValueError, TypeError):
        return 'DATA_UNAVAILABLE: Invalid Alpha Vantage news response.'


def get_global_news(
    as_of_date, look_back_days: int | None = None, limit: int | None = None, *,
    sector_query: str | None = None,
    sector_only: bool = False,
) -> dict[str, str] | str:
    """Returns global market news & sentiment data without ticker-specific filtering.

    Covers broad market topics like financial markets, economy, and more.

    Args:
        as_of_date: Current date in yyyy-mm-dd format.
        look_back_days: Number of days to look back; ``None`` uses
            ``global_news_lookback_days`` from the active config.
        limit: Maximum number of articles; ``None`` uses
            ``global_news_article_limit`` from the active config.

    Returns:
        Dictionary containing global news sentiment data or JSON string.
    """
    from datetime import datetime, timedelta

    if sector_only:
        return "DATA_UNAVAILABLE: Alpha Vantage does not support the supplied free-text sector query."
    config = get_config()
    if look_back_days is None:
        look_back_days = config["global_news_lookback_days"]
    if limit is None:
        limit = config["global_news_article_limit"]

    curr_dt = datetime.strptime(as_of_date, "%Y-%m-%d")
    start_dt = curr_dt - timedelta(days=look_back_days)
    start_date = start_dt.strftime("%Y-%m-%d")

    # NEWS_SENTIMENT supports its own topic categories rather than free text.
    params = {
        "topics": "financial_markets,economy_macro,economy_monetary",
        "time_from": format_datetime_for_api(start_date),
        "time_to": format_datetime_for_api(as_of_date, end_of_day=True),
        "limit": str(limit),
    }

    return _make_api_request("NEWS_SENTIMENT", params)


def get_insider_transactions(symbol: str, as_of_date: str | None = None) -> dict[str, str] | str:
    """Returns latest and historical insider transactions by key stakeholders.

    Covers transactions by founders, executives, board members, etc.

    Args:
        symbol: Ticker symbol. Example: "IBM".
        as_of_date: The analysis date (yyyy-mm-dd); a past one withholds them.

    Returns:
        Dictionary containing insider transaction data or JSON string.
    """

    withheld = withhold_undisclosed_trades(as_of_date, symbol)
    if withheld:
        return withheld
    return _make_api_request("INSIDER_TRANSACTIONS", {"symbol": symbol})
