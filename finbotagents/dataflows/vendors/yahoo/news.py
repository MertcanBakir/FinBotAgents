"""yfinance-based news data fetching functions."""

import contextlib
from datetime import UTC, datetime

import yfinance as yf
from dateutil.relativedelta import relativedelta

from finbotagents.dataflows.config import get_config
from finbotagents.dataflows.date_window import coverage_gap, in_window, to_utc
from finbotagents.dataflows.errors import VendorUnavailableError
from finbotagents.dataflows.symbols import normalize_symbol
from finbotagents.dataflows.vendors.yahoo.common import yf_retry

_EARLIEST = datetime.min.replace(tzinfo=UTC)


class NewsEvidence(str):
    """Rendered evidence carrying the records from which it was rendered."""

    def __new__(cls, text, articles, invalid_date_count=0, updated_count=0):
        result = super().__new__(cls, text)
        result.articles = articles
        result.invalid_date_count = invalid_date_count
        result.updated_count = updated_count
        result.source = 'Yahoo Finance'
        return result


def _extract_article_data(article: dict) -> dict:
    """Extract article data from yfinance news format (handles nested 'content' structure).

    Yahoo sends some fields as null rather than leaving them out, so each falls
    back to its default on a null as well as on a missing key (#1458).
    """
    content = article.get("content")
    if isinstance(content, dict):
        url_obj = content.get("canonicalUrl") or content.get("clickThroughUrl") or {}
        pub_date_str = content.get("pubDate") or ""
        pub_date = None
        if pub_date_str:
            with contextlib.suppress(ValueError, AttributeError):
                pub_date = datetime.fromisoformat(pub_date_str.replace("Z", "+00:00"))

        return {
            "title": content.get("title") or "No title",
            "summary": content.get("summary") or "",
            "publisher": (content.get("provider") or {}).get("displayName") or "Unknown",
            "link": url_obj.get("url") or "",
            "pub_date": pub_date,
            "updated_at": content.get("updatedAt"),
        }
    # Fallback for flat structure. Parse the epoch publish time so flat
    # articles are date-filterable too (otherwise they bypass the
    # historical window and leak future news, #992/#1007).
    pub_date = None
    ts = article.get("providerPublishTime")
    if ts:
        # Epoch seconds are UTC; parse them as UTC-aware so filtering does
        # not shift with the host timezone (#1126).
        with contextlib.suppress(ValueError, OSError, TypeError):
            pub_date = datetime.fromtimestamp(ts, tz=UTC)
    return {
        "title": article.get("title") or "No title",
        "summary": article.get("summary") or "",
        "publisher": article.get("publisher") or "Unknown",
        "link": article.get("link") or "",
        "pub_date": pub_date,
        "updated_at": article.get("updated_at"),
    }


def _search_news(canonical: str, limit: int) -> tuple[list, bool]:
    """Yahoo search's articles tagged with ``canonical``, and whether it knows the symbol.

    Search answers when the quote feed is empty, but its articles are a
    relevance-picked sample, and some are tagged loosely; only those tagged with
    the symbol are about it.
    """
    def fetch():
        search = yf.Search(canonical, news_count=limit)
        return search.news or [], search.quotes or []

    result = yf_retry(fetch)
    if result is None:  # Yahoo answered "not found": its search is down
        return [], False
    news, quotes = result
    tagged = [
        a for a in news
        if canonical in (t.upper() for t in a.get("relatedTickers") or [])
    ]
    knows = any((q.get("symbol") or "").upper() == canonical for q in quotes)
    return tagged, knows or bool(news)


def _format_articles(articles: list[dict]) -> str:
    out = ""
    for data in articles:
        published = data["pub_date"]
        stamp = f", published {to_utc(published):%Y-%m-%d %H:%M UTC}" if published else ""
        out += f"### {data['title']} (source: {data['publisher']}{stamp})\n"
        if data["summary"]:
            out += f"{data['summary']}\n"
        if data["link"]:
            out += f"Link: {data['link']}\n"
        out += "\n"
    return out


def _known_by_end(article, end_dt):
    """Do not send a known later revision into a historical report."""
    raw = article.get('updated_at')
    if not raw:
        return True
    try:
        updated = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except ValueError:
        return False
    return to_utc(updated).date() <= end_dt.date()


def get_news_yfinance(
    ticker: str,
    start_date: str,
    end_date: str,
) -> str:
    """News about ``ticker`` published in the window, from Yahoo Finance.

    The symbol's quote feed comes first. When it is empty, Yahoo search serves
    the articles tagged with the symbol; when it has none, or neither answers,
    Yahoo news is unavailable, which is not an absence of news, and a configured
    next vendor is tried. Search results are a sample, so finding none in the
    window never reads as "no news".
    """
    article_limit = get_config()["news_article_limit"]
    # Query Yahoo with the canonical symbol, like every other yfinance path —
    # a raw broker/forex/crypto alias (XAUUSD, BTCUSD) otherwise silently
    # returns no news. Keep the user's ticker in the report header.
    canonical = normalize_symbol(ticker)
    resolved = "" if canonical == ticker else f" (resolved to {canonical})"
    subject = f"news for {ticker}{resolved}"
    try:
        feed = yf_retry(lambda: yf.Ticker(canonical).get_news(count=article_limit)) or []
    except VendorUnavailableError:
        # The quote feed and search use different Yahoo endpoints.
        feed = []
    articles = [_extract_article_data(a) for a in feed]
    if not feed:
        found, answered = _search_news(canonical, article_limit)
        if not answered:
            raise VendorUnavailableError(f"Yahoo Finance returned no news response for {canonical}")
        if not found:
            # With the quote feed empty, no tagged article says nothing about the
            # company's news (Yahoo tags no article with most non-US listings).
            raise VendorUnavailableError(f"Yahoo Finance has no news articles tagged {canonical}")
        articles = [_extract_article_data(a) for a in found]

    start_dt = datetime.strptime(start_date, "%Y-%m-%d")
    end_dt = datetime.strptime(end_date, "%Y-%m-%d")
    # Keep only articles within the requested window (look-ahead safe).
    in_range = [a for a in articles if in_window(a["pub_date"], start_dt, end_dt)
                and _known_by_end(a, end_dt)]
    revisions = sum(in_window(a['pub_date'], start_dt, end_dt) and not _known_by_end(a, end_dt)
                    for a in articles)
    if in_range:
        return NewsEvidence(f"## {ticker}{resolved} News, from {start_date} to {end_date}:\n\n{_format_articles(in_range)}", in_range, sum(a['pub_date'] is None for a in articles), revisions)

    if revisions:
        return 'DATA_UNAVAILABLE: News was revised after the analysis date; earlier versions are unavailable.'

    if not feed:
        return (f"<Yahoo Finance news unavailable for {start_date}..{end_date}: Yahoo search "
                f"returns only a sample of recent articles about {canonical}, so this is not "
                f"an absence of {subject}>")
    gap = coverage_gap(
        (a["pub_date"] for a in articles),
        start_date, end_date, "Yahoo Finance news", subject,
    )
    return gap or NewsEvidence(f"No news found for {ticker}{resolved} between {start_date} and {end_date}", [])


def get_global_news_yfinance(
    as_of_date: str,
    look_back_days: int | None = None,
    limit: int | None = None,
    *,
    sector_query: str | None = None,
    sector_only: bool = False,
) -> str:
    """
    Retrieve global/macro economic news using yfinance Search.

    Args:
        as_of_date: Current date in yyyy-mm-dd format
        look_back_days: Number of days to look back. ``None`` falls back to
            ``global_news_lookback_days`` from the active config.
        limit: Maximum number of articles to return. ``None`` falls back to
            ``global_news_article_limit`` from the active config.

    Returns:
        Formatted string containing global news articles
    """
    config = get_config()
    if look_back_days is None:
        look_back_days = config["global_news_lookback_days"]
    if limit is None:
        limit = config["global_news_article_limit"]
    search_queries = list(config["global_news_queries"])
    if sector_only:
        search_queries = []
    if sector_query:
        search_queries.insert(0, sector_query)

    curr_dt = datetime.strptime(as_of_date, "%Y-%m-%d")
    start_dt = curr_dt - relativedelta(days=look_back_days)
    start_date = start_dt.strftime("%Y-%m-%d")

    groups = []
    invalid_date_count = 0
    revisions = 0
    first_error = None

    for query in search_queries:
        try:
            found = yf_retry(lambda q=query: yf.Search(
                query=q,
                news_count=limit,
                enable_fuzzy_query=True,
            ).news)
        except VendorUnavailableError as exc:
            first_error = first_error or exc
            continue
        group = []
        for article in found or []:
            data = _extract_article_data(article)
            invalid_date_count += data['pub_date'] is None
            revisions += in_window(data['pub_date'], start_dt, curr_dt) and not _known_by_end(data, curr_dt)
            if in_window(data["pub_date"], start_dt, curr_dt) and _known_by_end(data, curr_dt):
                group.append(data)
        group.sort(key=lambda item: to_utc(item["pub_date"]) if item["pub_date"] else _EARLIEST,
                   reverse=True)
        groups.append(group)

    in_window_news = []
    for rank in range(max(map(len, groups), default=0)):
        for group in groups:
            if len(in_window_news) >= limit:
                break
            if rank < len(group):
                item = group[rank]
                in_window_news.append(item)
        if len(in_window_news) >= limit:
            break
    news_str = _format_articles(in_window_news)

    # Nothing fell inside the window -> say so rather than return an
    # empty-bodied report (#993).
    if not news_str:
        if first_error:
            raise first_error
        if revisions:
            return 'DATA_UNAVAILABLE: News was revised after the analysis date; earlier versions are unavailable.'
        # Results merge several fuzzy searches, so their timestamps prove no
        # continuous coverage; judge the window against the present only.
        gap = coverage_gap((), start_date, as_of_date, "Yahoo Finance global news", "market news")
        return gap or NewsEvidence(f"No global news found between {start_date} and {as_of_date}", [])

    return NewsEvidence(f"## Global Market News, from {start_date} to {as_of_date}:\n\n{news_str}", in_window_news, invalid_date_count, revisions)
