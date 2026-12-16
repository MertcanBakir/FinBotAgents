"""Deterministic news findings from the same evidence used by the report."""
import json
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from finbotagents.agents.analyst_support.collection import EvidenceFailure, submit_context
from finbotagents.agents.analyst_support.news.deduplication import deduplicate_news_records
from finbotagents.agents.analyst_support.news.insider_sales import (
    _summarize_sales,
    prepare_insider_sales,
)
from finbotagents.dataflows.config import get_config
from finbotagents.dataflows.date_window import is_historical
from finbotagents.dataflows.symbols import crypto_base, normalize_symbol
from finbotagents.horizons import HORIZON_CONFIG


def supports_insider_data(state):
    """Apply the same News-specific eligibility policy in every entry point."""
    symbol = normalize_symbol(str(state['company_of_interest']))
    quote_type = str((state.get('instrument_identity') or {}).get('quote_type') or '').upper()
    return (state.get('asset_type', 'stock') == 'stock' and not crypto_base(symbol)
            and not symbol.startswith('^') and not symbol.endswith(('=F', '=X'))
            and quote_type in ('', 'EQUITY'))


def supports_sector_news(state):
    return supports_insider_data(state)


def collect_news_evidence(state, fetch_evidence, get_news, get_global_news,
                          get_insider_transactions, fetch_social, *, include_social=True, horizons=None):
    ticker, day = state['company_of_interest'], state['trade_date']
    horizons = horizons or [state.get('analysis_horizon', 'medium_3m')]
    windows = sorted({HORIZON_CONFIG[h]['news_days'] for h in horizons})
    start = (date.fromisoformat(day) - timedelta(days=windows[0])).isoformat()
    social_start = (date.fromisoformat(day) - timedelta(days=HORIZON_CONFIG['short_1m']['news_social_days'])).isoformat()
    identity = state.get('instrument_identity') or {}
    sector = None if is_historical(day) else identity.get('industry') or identity.get('sector')
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {'Instrument news': submit_context(pool, fetch_evidence, get_news, ticker=ticker,
                    start_date=start, end_date=day, trade_date=day)}
        for window in windows[1:]:
            window_start = (date.fromisoformat(day) - timedelta(days=window)).isoformat()
            jobs[f'Instrument news:{window}'] = submit_context(pool, fetch_evidence, get_news, ticker=ticker,
                    start_date=window_start, end_date=day, trade_date=day)
        if sector and supports_sector_news(state):
            jobs['Sector news'] = submit_context(pool, fetch_evidence, get_global_news, curr_date=day,
                    trade_date=day, sector_query=f'{sector} industry news outlook', sector_only=True)
        if include_social:
            jobs['StockTwits'] = submit_context(pool, fetch_social, ticker, limit=30, start_date=social_start, end_date=day)
        if supports_insider_data(state):
            jobs['Insider sales'] = submit_context(pool, fetch_evidence, get_insider_transactions, ticker=ticker, trade_date=day)
        collected = {}
        for label, job in jobs.items():
            try:
                data = job.result()
            except Exception:
                data = EvidenceFailure('Data could not be retrieved.', 'provider_error')
            collected[label] = prepare_insider_sales(data, day) if label == 'Insider sales' else data
    if len(windows) > 1:
        collected['Instrument news by window'] = {windows[0]: collected['Instrument news'],
            **{window: collected.pop(f'Instrument news:{window}') for window in windows[1:]}}
    if 'Sector news' not in collected:
        collected['Sector news'] = (EvidenceFailure('DATA_UNAVAILABLE: sector classification unavailable.',
                                                    'sector_classification_unavailable')
                                    if supports_sector_news(state) else 'SKIPPED: sector news not applicable.')
    return collected


def _timestamp(value):
    try:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace('Z', '+00:00'))
            except ValueError:
                value = datetime.strptime(value, '%Y%m%dT%H%M%S')
        if not isinstance(value, datetime):
            return None
        return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC))
    except (ValueError, TypeError, OverflowError):
        return None


def _articles(evidence, start, end):
    records = getattr(evidence, 'articles', None)
    if records is None:
        try:
            payload = json.loads(evidence) if isinstance(evidence, str) else evidence
            records = payload.get('feed') if isinstance(payload, dict) else None
        except (TypeError, ValueError):
            records = None
    if not isinstance(records, list):
        return None, {}
    out = []
    quality = {'invalid_publication_dates': 0,
               'updated_after_analysis': getattr(evidence, 'updated_count', 0)}
    for row in records:
        if not isinstance(row, dict):
            continue
        published = _timestamp(row.get('pub_date') or row.get('time_published'))
        updated = _timestamp(row.get('updated_at'))
        if published is None:
            quality['invalid_publication_dates'] += 1
            continue
        if not start <= published.date() <= end:
            continue
        # A newer version cannot establish what the historical text said.
        if updated and updated.date() > end:
            quality['updated_after_analysis'] += 1
            continue
        title = row.get('title')
        title = title if isinstance(title, str) else None
        publisher = row.get('publisher') or row.get('source')
        publisher = publisher if isinstance(publisher, str) and publisher != 'Unknown' else None
        out.append({
            'headline': title if title and title != 'No title' else None,
            'published_at': published.isoformat(),
            'updated_at': updated.isoformat() if updated else None,
            'publisher': publisher,
            'summary': row.get('summary') if isinstance(row.get('summary'), str) else None,
            'source_url': row.get('link') or row.get('url') or None,
            'provider_topics': [topic['topic'] for topic in row.get('topics', [])
                                if isinstance(topic, dict) and isinstance(topic.get('topic'), str)]
                               if isinstance(row.get('topics'), list) else [],
        })
    quality['invalid_publication_dates'] = max(quality['invalid_publication_dates'],
                                                getattr(evidence, 'invalid_date_count', 0))
    return out, quality


def _failure_reason(evidence):
    """Distinguish only conditions actually reported by a source."""
    if reason := getattr(evidence, 'reason', None):
        return reason
    text = str(evidence or '').casefold()
    if 'sector classification unavailable' in text:
        return 'sector_classification_unavailable'
    if 'does not support' in text and 'sector' in text:
        return 'unsupported_sector_query'
    if 'transactions are withheld' in text:
        return 'historical_disclosure_unavailable'
    if 'revised after the analysis date' in text:
        return 'historical_revision_unavailable'
    if 'rate limit' in text:
        return 'provider_rate_limited'
    if 'no labeled stocktwits' in text:
        return 'no_labeled_messages'
    if 'no stocktwits messages' in text:
        return 'no_messages_in_returned_feed'
    if 'not an absence' in text or ('unavailable for' in text and 'coverage' in text):
        return 'historical_coverage_unavailable'
    if text.startswith('no_data_available:'):
        return 'no_usable_records'
    return 'provider_unavailable'


def _insider(evidence, trade_date, days):
    if not hasattr(evidence, 'rows'):
        text = str(evidence)
        if 'No sales found' in text or 'No insider transactions reported' in text:
            return {'window_days': days, 'transaction_count': 0, 'coverage': 'unknown'}, None
        return None, _failure_reason(evidence)
    start = date.fromisoformat(trade_date) - timedelta(days=days)
    field = 'Start Date' if evidence.csv_format else 'transaction_date'
    rows = [r for r in evidence.rows if date.fromisoformat(r[field]) >= start]
    discarded = dict(getattr(evidence, 'discarded_records', {}))
    if getattr(evidence, 'invalid_filing_dates', None) is not None:
        discarded['invalid_filing_date'] = sum(
            start <= date.fromisoformat(day) <= date.fromisoformat(trade_date)
            for day in evidence.invalid_filing_dates
        )
    if not rows and any(discarded.values()):
        return {'window_days': days, 'transaction_count': None, 'discarded_records': discarded,
                'coverage': 'unknown'}, None
    data = json.loads(_summarize_sales(rows, trade_date, evidence.csv_format, days))
    currencies = []
    for currency, assumed in sorted({(g['currency'], g['currency_defaulted']) for g in data['by_person_role_currency']}):
        groups = [g for g in data['by_person_role_currency'] if g['currency'] == currency and g['currency_defaulted'] == assumed]
        shares = sum(Decimal(g['known_shares']) for g in groups)
        values = sum(Decimal(g['known_value']) for g in groups)
        priced_shares = sum(Decimal(g['priced_shares']) for g in groups)
        # Calculate using the same matched-value totals, without group average rounding.
        matched_value = sum(Decimal(g['priced_value']) for g in groups)
        missing_value = sum(g['missing_value'] for g in groups)
        transactions = sum(g['transactions'] for g in groups)
        def safe_number(value):
            result = float(value)
            return result if math.isfinite(result) else None

        missing_shares = sum(g['missing_shares'] for g in groups)
        currencies.append({'currency': currency, 'currency_assumed': assumed,
                           'total_shares': safe_number(shares) if missing_shares < transactions else None,
                           'missing_shares_records': missing_shares,
                           'reported_sale_value': safe_number(values) if missing_value < transactions else None,
                           'missing_value_records': missing_value,
                           'priced_records': sum(g['priced_records'] for g in groups),
                           'weighted_average_price': safe_number(matched_value / priced_shares) if priced_shares else None})
    names = {g['person'] for g in data['by_person_role_currency'] if g['person'] != 'Unknown'}
    return {'window_days': days, 'transaction_count': data['unique_records'],
            'known_unique_sellers': len(names), 'currencies': currencies,
            'latest_transaction_date': data['latest_transaction']['date'] if data['latest_transaction'] else None,
            'discarded_records': discarded, 'coverage': 'unknown'}, None


def prepare_news_records(state, evidence):
    horizon = state.get("analysis_horizon", "medium_3m")
    end = date.fromisoformat(state["trade_date"])
    start = end - timedelta(days=HORIZON_CONFIG[horizon]["news_days"])
    sector_start = end - timedelta(days=get_config()["global_news_lookback_days"])
    sources = [("instrument_news", "Instrument news")]
    if supports_sector_news(state):
        sources.append(("sector_news", "Sector news"))
    instrument = evidence.get('Instrument news by window', {}).get(HORIZON_CONFIG[horizon]['news_days'], evidence.get('Instrument news'))
    extracted = {key: _articles(instrument if key == 'instrument_news' else evidence.get(label), sector_start if key == "sector_news" else start, end)
                 for key, label in sources}
    groups, duplicates = deduplicate_news_records({key: value[0] for key, value in extracted.items()})
    return extracted, groups, duplicates


def render_news_records(evidence, prepared):
    """Render precisely the records used by findings; retain source failures."""
    _, groups, duplicates = prepared
    result = {}
    for key, label in [('instrument_news', 'Instrument news'), ('sector_news', 'Sector news')]:
        records = groups.get(key)
        if records is None:
            result[label] = evidence.get(label, 'Source not applicable.')
            continue
        lines = []
        for item in records:
            headline = item.get('headline') or 'Untitled article'
            publisher = item.get('publisher') or 'Unknown publisher'
            lines.append(f"### {headline} (source: {publisher}, published {item['published_at']})")
            lines.extend(f'Alternate headline: {title}' for title in item.get('alternate_headlines', []))
            if item.get('updated_at'):
                lines.append(f"Updated: {item['updated_at']}")
            if item.get('summary'):
                lines.append(item['summary'])
            lines.extend(item.get('additional_summaries', []))
            if item.get('source_url'):
                lines.append(f"Link: {item['source_url']}")
            lines.extend(f'Alternate link: {url}' for url in item.get('alternate_source_urls', []))
            lines.append('')
        if not lines:
            lines.append('No unique articles; all usable records were duplicated.' if duplicates.get(key)
                         else 'No usable articles in the returned records.')
        result[label] = '\n'.join(lines)
    return result


def build_news_findings(state, evidence, prepared=None):
    horizon = state.get('analysis_horizon', 'medium_3m')
    config = HORIZON_CONFIG[horizon]
    end = date.fromisoformat(state['trade_date'])
    start = end - timedelta(days=config['news_days'])
    findings, unavailable = {}, {}
    sector_start = end - timedelta(days=get_config()['global_news_lookback_days'])
    extracted, groups, duplicates = prepared or prepare_news_records(state, evidence)
    for key, items in groups.items():
        raw_evidence = (evidence.get('Sector news') if key == 'sector_news' else
                        evidence.get('Instrument news by window', {}).get(config['news_days'], evidence.get('Instrument news')))
        if items is None:
            unavailable[key] = _failure_reason(raw_evidence)
        else:
            times = [item['published_at'] for item in items]
            findings[key] = {'requested_start': (sector_start if key == 'sector_news' else start).isoformat(), 'requested_end': end.isoformat(),
                             'returned_article_count': len(extracted[key][0]) + sum(extracted[key][1].values()),
                             'duplicate_article_count': duplicates[key],
                             'article_count': len(items), 'items': [{k: v for k, v in item.items() if k not in {'summary', 'additional_summaries'}} for item in items], 'coverage': 'unknown',
                             'source': getattr(raw_evidence, 'source', 'Alpha Vantage'),
                             'first_article_at': min(times) if times else None,
                             'last_article_at': max(times) if times else None,
                             'discarded_records': extracted[key][1],
                             'coverage_note': 'Returned articles do not establish complete coverage; historical article versions may be unavailable.'}
    if config['news_social']:
        social = getattr(evidence.get('StockTwits'), 'statistics', None)
        if social and social['eligible_message_count']:
            findings['social_reaction'] = {'source': 'StockTwits', 'population': 'retrieved_deduplicated_labeled_messages',
                                           'requested_start': (end - timedelta(days=config['news_social_days'])).isoformat(), 'requested_end': end.isoformat(),
                                           'note': 'Retrieved labeled messages only; not all investors or a monthly trend.', **social}
        else:
            unavailable['social_reaction'] = _failure_reason(evidence.get('StockTwits'))
    if supports_insider_data(state):
        insider, reason = _insider(evidence.get('Insider sales'), state['trade_date'], config['news_insider_days'])
        if insider is not None:
            findings['insider_sales'] = insider
        else:
            unavailable['insider_sales'] = reason
    # Source availability and coverage are separate: a received search result
    # remains explicitly marked as having unknown coverage above.
    incomplete = any(item.get('partial_fetch') for item in findings.values() if isinstance(item, dict))
    incomplete |= any(any(item.get('discarded_records', {}).values())
                      for item in findings.values() if isinstance(item, dict))
    incomplete |= any(group['missing_value_records'] or group['missing_shares_records']
                      for group in findings.get('insider_sales', {}).get('currencies', []))
    status = ('partial' if findings and (unavailable or incomplete)
              else 'available' if findings else 'unavailable')
    return {'schema_version': 1, 'analyst': 'news', 'symbol': state['company_of_interest'],
            'analysis_date': state['trade_date'], 'horizon': horizon, 'status': status,
            'findings': findings, 'unavailable': unavailable}
