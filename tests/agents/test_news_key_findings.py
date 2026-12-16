import json
from datetime import UTC, datetime

from finbotagents.agents.analyst_support.news.findings import build_news_findings
from finbotagents.agents.analyst_support.news.insider_sales import prepare_insider_sales
from finbotagents.dataflows.vendors.stocktwits import SocialEvidence
from finbotagents.dataflows.vendors.yahoo.news import NewsEvidence


def test_news_findings_deduplicates_urls_and_rejects_future():
    def article(title, url, day):
        return {'title': title, 'link': url, 'publisher': 'Wire', 'pub_date': datetime(2026, 1, day, tzinfo=UTC)}
    evidence = {'Instrument news': NewsEvidence('x', [article('a', 'https://site/a?utm_source=x', 10), article('future', 'https://site/f', 20)]),
                'Sector news': NewsEvidence('x', [article('a', 'https://site/a', 10)]),
                'Insider sales': 'No insider transactions reported'}
    result = build_news_findings({'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}, evidence)
    assert result['findings']['instrument_news']['article_count'] == 1
    assert result['findings']['instrument_news']['items'][0]['source_groups'] == ['instrument_news', 'sector_news']
    assert result['findings']['sector_news']['article_count'] == 0
    assert 'social_reaction' not in result['findings'] and 'social_reaction' not in result['unavailable']
    json.dumps(result, allow_nan=False)


def test_insider_windows_are_separate_and_average_uses_unrounded_values():
    rows = [{'transaction_date': '2026-01-10', 'transaction_type': 'Sale', 'executive': 'A', 'shares': '3', 'transaction_value': '10', 'currency': 'USD'},
            {'transaction_date': '2025-11-10', 'transaction_type': 'Sale', 'executive': 'B', 'shares': '2', 'transaction_value': '9', 'currency': 'USD'}]
    evidence = {'Instrument news': NewsEvidence('x', []), 'Sector news': NewsEvidence('x', []), 'Insider sales': prepare_insider_sales({'data': rows}, '2026-01-15')}
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15'}
    short = build_news_findings({**state, 'analysis_horizon': 'short_1m'}, evidence)
    medium = build_news_findings({**state, 'analysis_horizon': 'medium_3m'}, evidence)
    assert short['findings']['insider_sales']['transaction_count'] == 1
    assert short['findings']['insider_sales']['currencies'][0]['weighted_average_price'] == 10 / 3
    assert medium['findings']['insider_sales']['transaction_count'] == 2
    assert medium['findings']['insider_sales']['currencies'][0]['weighted_average_price'] == 19 / 5


def test_social_only_for_short_horizon():
    social = SocialEvidence('report sample', {'eligible_message_count': 2, 'bullish_count': 1, 'bearish_count': 1})
    evidence = {'StockTwits': social, 'Instrument news': NewsEvidence('x', []), 'Sector news': NewsEvidence('x', [])}
    state = {'company_of_interest': 'BTC-USD', 'trade_date': '2026-01-15', 'asset_type': 'crypto'}
    short = build_news_findings({**state, 'analysis_horizon': 'short_1m'}, evidence)
    medium = build_news_findings({**state, 'analysis_horizon': 'medium_3m'}, evidence)
    assert short['findings']['social_reaction']['bullish_count'] == 1
    assert 'social_reaction' not in medium['findings']
    assert 'insider_sales' not in short['unavailable']


def test_stocktwits_pool_counts_are_independent_of_random_sample(monkeypatch):
    import random

    from finbotagents.dataflows.vendors import stocktwits

    messages = [{'id': i, 'created_at': f'2026-01-15T12:{i:02d}:00Z',
                 'body': f'hello @private{i}', 'user': {'username': 'private'},
                 'entities': {'sentiment': {'basic': 'Bullish' if i < 20 else 'Bearish'}}}
                for i in range(40)]

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return json.dumps({'messages': messages}).encode()

    monkeypatch.setattr(stocktwits, 'urlopen', lambda *args, **kwargs: Response())
    first = stocktwits.fetch_stocktwits_messages('NVDA', limit=5, start_date='2026-01-01', end_date='2026-01-15', rng=random.Random(1))
    second = stocktwits.fetch_stocktwits_messages('NVDA', limit=5, start_date='2026-01-01', end_date='2026-01-15', rng=random.Random(2))
    assert first.statistics == second.statistics
    assert first.statistics['eligible_message_count'] == 40
    assert first.statistics['bullish_count'] == 20
    assert 'private' not in json.dumps(first.statistics)


def test_future_filing_date_is_excluded():
    rows = [{'transaction_date': '2026-01-10', 'filing_date': '2026-01-16', 'transaction_type': 'Sale', 'shares': '1'}]
    assert 'No sales found' in prepare_insider_sales({'data': rows}, '2026-01-15')


def test_cli_all_collects_once_and_matches_single_snapshot(monkeypatch):
    from typer.testing import CliRunner

    from cli.main import app
    from finbotagents.agents import context
    from finbotagents.agents.analyst_support.news import findings as news_findings

    calls = []
    evidence = {'Instrument news': NewsEvidence('x', []), 'Sector news': 'unavailable',
                'Insider sales': 'unavailable'}
    monkeypatch.setattr(context, 'resolve_instrument_identity', lambda symbol: {})
    def collect(*args, **kwargs):
        calls.append(kwargs['include_social'])
        return evidence
    monkeypatch.setattr(news_findings, 'collect_news_evidence', collect)
    runner = CliRunner()
    args = ['key-findings', '--ticker', 'NVDA', '--date', '2026-01-15', '--analysts', 'news']
    all_result = runner.invoke(app, args + ['--horizon', 'all'])
    single = runner.invoke(app, args + ['--horizon', 'long_12m'])
    assert all_result.exit_code == single.exit_code == 0
    assert calls == [True, False]
    assert json.loads(all_result.stdout)['news']['long_12m'] == json.loads(single.stdout)['news']['long_12m']


def test_structured_identity_used_and_historical_sector_not_queried(monkeypatch):
    from finbotagents.agents.analyst_support.news import findings as news_findings

    calls = []
    def fetch(tool, **kwargs):
        calls.append((tool, kwargs))
        return 'not available'
    def fake_social(*args, **kwargs):
        return 'unavailable'
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15',
             'asset_type': 'stock', 'instrument_identity': {'sector': 'Technology', 'industry': 'Chips'},
             'instrument_context': 'Sector: Wrong'}
    monkeypatch.setattr(news_findings, 'is_historical', lambda day: False)
    news_findings.collect_news_evidence(state, fetch, 'company', 'sector', 'insider', fake_social, include_social=False)
    assert next(kw for tool, kw in calls if tool == 'sector')['sector_query'] == 'Chips industry news outlook'
    calls.clear()
    monkeypatch.setattr(news_findings, 'is_historical', lambda day: True)
    news_findings.collect_news_evidence(state, fetch, 'company', 'sector', 'insider', fake_social, include_social=False)
    assert 'sector' not in [tool for tool, _ in calls]


def test_error_causes_and_partial_data_are_not_conflated():
    from finbotagents.agents.analyst_support.collection import EvidenceFailure
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}
    result = build_news_findings(state, {'Instrument news': EvidenceFailure('unavailable', 'provider_not_configured'),
                                        'Sector news': 'Sector classification unavailable or not applicable.',
                                        'Insider sales': 'transactions are withheld'})
    assert result['status'] == 'unavailable'
    assert result['unavailable'] == {'instrument_news': 'provider_not_configured',
                                     'sector_news': 'sector_classification_unavailable',
                                     'insider_sales': 'historical_disclosure_unavailable'}
    result = build_news_findings(state, {'Instrument news': NewsEvidence('received', []),
                                        'Sector news': 'Sector classification unavailable or not applicable.',
                                        'Insider sales': 'No insider transactions reported'})
    assert result['status'] == 'partial'
    assert result['findings']['insider_sales']['transaction_count'] == 0


def test_alpha_news_filters_future_undated_and_later_revisions(monkeypatch):
    from finbotagents.dataflows.vendors.alpha_vantage import news
    rows = [{'title': 'safe', 'time_published': '20260115T235959'},
            {'title': 'future', 'time_published': '20260116T000000'},
            {'title': 'undated'},
            {'title': 'revised', 'time_published': '20260110T120000', 'updated_at': '2026-01-16T00:00:00Z'}]
    monkeypatch.setattr(news, '_make_api_request', lambda *args: json.dumps({'feed': rows}))
    response = news.get_news('NVDA', '2026-01-01', '2026-01-15')
    assert [item['title'] for item in json.loads(response)['feed']] == ['safe']
    assert response.invalid_date_count == 1
    assert response.updated_count == 1
    result = build_news_findings({'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'asset_type': 'crypto',
                                  'analysis_horizon': 'long_12m'}, {'Instrument news': response})
    assert result['status'] == 'partial'
    assert result['findings']['instrument_news']['discarded_records'] == {'invalid_publication_dates': 1, 'updated_after_analysis': 1}


def test_missing_api_key_error_is_preserved_without_secret_text():
    from types import SimpleNamespace

    from finbotagents.agents.analyst_support.collection import fetch_evidence
    from finbotagents.dataflows.errors import VendorNotConfiguredError
    def missing(**kwargs):
        raise VendorNotConfiguredError('secret')
    result = fetch_evidence(SimpleNamespace(func=missing, name='news'))
    assert result.reason == 'provider_not_configured'
    assert 'secret' not in result


def test_sector_router_falls_back_after_unsupported_query(monkeypatch):
    from finbotagents.dataflows import router
    monkeypatch.setattr(router, 'get_vendor', lambda category, method: 'alpha_vantage,yfinance')
    calls = []
    def unsupported(*args, **kwargs):
        calls.append('alpha')
        return 'DATA_UNAVAILABLE: sector query not supported'
    def success(*args, **kwargs):
        calls.append('yahoo')
        return 'sector articles'
    monkeypatch.setitem(router.VENDOR_METHODS, 'get_global_news', {'alpha_vantage': unsupported, 'yfinance': success})
    assert router.route_to_vendor('get_global_news', '2026-01-15', sector_only=True) == 'sector articles'
    assert calls == ['alpha', 'yahoo']


def test_graph_resolves_identity_once_and_preserves_structured_state(monkeypatch):
    from finbotagents.graph import trading_graph
    from finbotagents.graph.propagation import Propagator
    calls = []
    def identity(ticker):
        calls.append(ticker)
        return {'company_name': 'NVIDIA', 'sector': 'Technology', 'industry': 'Chips'}
    monkeypatch.setattr(trading_graph, 'resolve_instrument_identity', identity)
    graph = object.__new__(trading_graph.FinBotAgentsGraph)
    graph.propagator = Propagator()
    graph.config = {'analysis_horizon': 'short_1m'}
    state = graph.create_run_state('NVDA', '2026-01-15')
    assert calls == ['NVDA']
    assert state['instrument_identity']['industry'] == 'Chips'
    assert isinstance(state['instrument_context'], str)


def test_invalid_publication_dates_and_incomplete_insider_values_make_partial():
    rows = [{'transaction_date': '2026-01-10', 'transaction_type': 'Sale',
             'executive': 'A', 'shares': '2', 'currency': 'USD'}]
    news = NewsEvidence('received', [{'title': 'unknown date', 'pub_date': None}], 1)
    result = build_news_findings({'company_of_interest': 'NVDA', 'trade_date': '2026-01-15',
                                  'analysis_horizon': 'long_12m'},
                                 {'Instrument news': news, 'Sector news': NewsEvidence('empty', []),
                                  'Insider sales': prepare_insider_sales({'data': rows}, '2026-01-15')})
    assert result['status'] == 'partial'
    assert result['findings']['instrument_news']['discarded_records']['invalid_publication_dates'] == 1
    currency = result['findings']['insider_sales']['currencies'][0]
    assert currency['reported_sale_value'] is None and currency['missing_value_records'] == 1


def test_yahoo_does_not_send_later_revision_to_historical_report(monkeypatch):
    from finbotagents.dataflows.vendors.yahoo import news
    article = {'content': {'title': 'original', 'pubDate': '2026-01-10T10:00:00Z',
                           'updatedAt': '2026-01-16T00:00:00Z'}}
    class Ticker:
        def __init__(self, symbol):
            pass
        def get_news(self, count):
            return [article]
    monkeypatch.setattr(news.yf, 'Ticker', Ticker)
    result = news.get_news_yfinance('NVDA', '2026-01-01', '2026-01-15')
    assert 'original' not in result


def test_news_dates_timezone_boundaries_and_distinct_publishers():
    rows = [{'title': 'Same title', 'publisher': 'One', 'pub_date': datetime.fromisoformat('2026-01-16T01:00:00+02:00')},
            {'title': 'Same title', 'publisher': 'Two', 'pub_date': datetime.fromisoformat('2026-01-15T23:00:00+00:00')},
            {'title': 'After date', 'publisher': 'One', 'pub_date': datetime.fromisoformat('2026-01-16T00:00:00+00:00')}]
    result = build_news_findings({'company_of_interest': 'BTC-USD', 'asset_type': 'crypto',
                                  'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'},
                                 {'Instrument news': NewsEvidence('items', rows)})
    items = result['findings']['instrument_news']['items']
    assert result['status'] == 'available'
    assert len(items) == 2
    assert {item['publisher'] for item in items} == {'One', 'Two'}
    assert all(item['published_at'].startswith('2026-01-15T23:00:00') for item in items)


def test_stocktwits_partial_fetch_keeps_eligible_counts_but_marks_partial(monkeypatch):
    from finbotagents.dataflows.vendors import stocktwits
    rows = [{'id': 1, 'created_at': '2026-01-15T12:00:00Z', 'body': '@person',
             'entities': {'sentiment': {'basic': 'Bullish'}}}]
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps({'messages': rows, 'cursor': {'more': True, 'max': 1}}).encode()
    monkeypatch.setattr(stocktwits, 'urlopen', lambda *args, **kwargs: Response())
    result = stocktwits.fetch_stocktwits_messages('BTC-USD', max_pages=1, start_date='2026-01-01', end_date='2026-01-15')
    findings = build_news_findings({'company_of_interest': 'BTC-USD', 'asset_type': 'crypto',
                                    'trade_date': '2026-01-15', 'analysis_horizon': 'short_1m'},
                                   {'Instrument news': NewsEvidence('empty', []), 'StockTwits': result})
    assert findings['status'] == 'partial'
    assert findings['findings']['social_reaction']['bullish_count'] == 1
    assert 'person' not in json.dumps(findings)


def test_normal_news_analyst_matches_shared_deterministic_builder(monkeypatch):
    from unittest.mock import MagicMock

    from langchain_core.messages import AIMessage

    from finbotagents.agents.analysts import news_analyst

    rows = [{'title': 'Update', 'publisher': 'Publisher', 'pub_date': datetime(2026, 1, 15, 12, tzinfo=UTC),
             'link': 'https://example.org/story'}]
    social = SocialEvidence('sample', {'eligible_message_count': 1, 'bullish_count': 1, 'bearish_count': 0})
    evidence = {'Instrument news': NewsEvidence('headline', rows), 'Sector news': 'unavailable',
                'Insider sales': 'No insider transactions reported', 'StockTwits': social}
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'short_1m',
             'asset_type': 'stock', 'instrument_identity': {}}
    monkeypatch.setattr(news_analyst, 'collect_news_evidence', lambda *args, **kwargs: evidence)
    llm = MagicMock()
    llm.invoke.return_value = AIMessage(content='### NEWS\nNews\n### REACTION\nReaction\n### CATALYSTS\nWatch')
    actual = news_analyst.create_news_analyst(llm)(state)
    assert actual['news_key_findings'] == build_news_findings(state, evidence)
    llm.invoke.assert_called_once()


def test_shared_deduplication_report_findings_and_duplicate_counts():
    from finbotagents.agents.analyst_support.news.findings import (
        prepare_news_records,
        render_news_records,
    )
    stamp = datetime(2026, 1, 10, tzinfo=UTC)
    def article(title, link, updated=None, publisher='Wire'):
        return {'title': title, 'link': link, 'publisher': publisher, 'pub_date': stamp,
                'updated_at': updated, 'summary': 'source summary'}
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}
    company = [article('Original', 'https://example.com/story?utm_source=x'),
               article('Independent', 'https://other.com/article', publisher='Other')]
    sector = [article('Different title', 'https://example.com/story'),
              article('Original', 'https://third.com/story'),
              article('Updated version', 'https://example.com/story', '2026-01-12T10:00:00Z')]
    evidence = {'Instrument news': NewsEvidence('x', company), 'Sector news': NewsEvidence('x', sector),
                'Insider sales': 'No insider transactions reported'}
    prepared = prepare_news_records(state, evidence)
    findings = build_news_findings(state, evidence, prepared)
    rendered = render_news_records(evidence, prepared)
    instrument = findings['findings']['instrument_news']
    sector_out = findings['findings']['sector_news']
    assert instrument['article_count'] == 2
    merged = next(item for item in instrument['items'] if item['headline'] == 'Original')
    assert merged['source_groups'] == ['instrument_news', 'sector_news']
    assert sector_out['returned_article_count'] == 3
    assert sector_out['duplicate_article_count'] == 2
    assert sector_out['article_count'] == 1
    assert sum(text.count('### ') for text in rendered.values()) == 3
    assert 'Updated version' in rendered['Sector news']
    assert 'Different title' in rendered['Instrument news']
    assert 'source summary' in rendered['Instrument news']
    assert 'summary' not in instrument['items'][0]


def test_all_sector_duplicates_are_reported_as_duplicates():
    stamp = datetime(2026, 1, 10, tzinfo=UTC)
    row = {'title': 'Story', 'link': 'https://example.com/story', 'publisher': 'Wire', 'pub_date': stamp}
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}
    out = build_news_findings(state, {'Instrument news': NewsEvidence('x', [row]),
                                      'Sector news': NewsEvidence('x', [row]),
                                      'Insider sales': 'No insider transactions reported'})['findings']['sector_news']
    assert (out['returned_article_count'], out['duplicate_article_count'], out['article_count']) == (1, 1, 0)


def test_invalid_insider_dates_are_not_zero_sales():
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}
    for row, field in [({'transaction_date': 'bad', 'transaction_type': 'Sale'}, 'invalid_transaction_date'),
                       ({'transaction_date': '2026-01-14', 'filing_date': 'bad', 'transaction_type': 'Sale'}, 'invalid_filing_date')]:
        evidence = {'Instrument news': NewsEvidence('x', []), 'Sector news': NewsEvidence('x', []),
                    'Insider sales': prepare_insider_sales({'data': [row]}, state['trade_date'])}
        result = build_news_findings(state, evidence)
        assert result['status'] == 'partial'
        assert result['findings']['insider_sales']['transaction_count'] is None
        assert result['findings']['insider_sales']['discarded_records'][field] == 1


def test_valid_and_invalid_insider_sales_remain_partial():
    rows = [{'transaction_date': '2026-01-14', 'transaction_type': 'Sale', 'shares': '2', 'transaction_value': '10', 'currency': 'USD'},
            {'transaction_date': 'bad', 'transaction_type': 'Sale'}]
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-01-15', 'analysis_horizon': 'long_12m'}
    result = build_news_findings(state, {'Instrument news': NewsEvidence('x', []), 'Sector news': NewsEvidence('x', []),
                                         'Insider sales': prepare_insider_sales({'data': rows}, state['trade_date'])})
    assert result['status'] == 'partial'
    assert result['findings']['insider_sales']['transaction_count'] == 1
    assert result['findings']['insider_sales']['discarded_records']['invalid_transaction_date'] == 1


def test_news_specific_eligibility_for_etf_index_and_future():
    from finbotagents.agents.analyst_support.news.findings import (
        supports_insider_data,
        supports_sector_news,
    )
    for symbol, identity in [('SPY', {'quote_type': 'ETF'}), ('^GSPC', {}), ('GC=F', {})]:
        state = {'company_of_interest': symbol, 'asset_type': 'stock', 'instrument_identity': identity}
        assert not supports_insider_data(state)
        assert not supports_sector_news(state)
    assert supports_insider_data({'company_of_interest': 'NVDA', 'asset_type': 'stock', 'instrument_identity': {'quote_type': 'EQUITY'}})


def test_configured_news_window_controls_fetch_and_all_uses_each_distinct_window(monkeypatch):
    from finbotagents.agents.analyst_support.news import findings as news_findings
    from finbotagents.horizons import HORIZON_CONFIG
    calls = []
    def fetch(tool, **kwargs):
        if tool == 'news':
            calls.append(kwargs['start_date'])
        return NewsEvidence('x', [])
    monkeypatch.setitem(HORIZON_CONFIG['long_12m'], 'news_days', 90)
    state = {'company_of_interest': 'BTC-USD', 'asset_type': 'crypto', 'trade_date': '2026-01-15',
             'analysis_horizon': 'long_12m'}
    data = news_findings.collect_news_evidence(state, fetch, 'news', 'sector', 'insider', lambda *a, **kw: '',
                                                include_social=False, horizons=['short_1m', 'long_12m'])
    assert set(calls) == {'2025-12-16', '2025-10-17'}
    assert build_news_findings(state, data)['findings']['instrument_news']['requested_start'] == '2025-10-17'


def test_etf_equivalence_skips_company_specific_fetches(monkeypatch):
    from finbotagents.agents.analyst_support.news import findings as news_findings
    monkeypatch.setattr(news_findings, 'is_historical', lambda day: False)
    calls = []
    def fetch(tool, **kwargs):
        calls.append(tool)
        return NewsEvidence('x', [])
    common = {'company_of_interest': 'SPY', 'trade_date': '2026-01-15',
              'asset_type': 'stock', 'instrument_identity': {'quote_type': 'ETF', 'sector': 'Financial'}}
    for state in (common, {**common, 'instrument_context': 'ETF'}):
        calls.clear()
        evidence = news_findings.collect_news_evidence(state, fetch, 'news', 'sector', 'insider',
                                                        lambda *a, **kw: '', include_social=False)
        assert calls == ['news']
        output = build_news_findings({**state, 'analysis_horizon': 'long_12m'}, evidence)
        assert 'sector_news' not in output['unavailable']
        assert 'insider_sales' not in output['unavailable']


def test_deduplication_transitive_matches_are_order_independent():
    from itertools import permutations

    from finbotagents.agents.analyst_support.news.deduplication import deduplicate_news_records

    def record(title, url, revision=None):
        return {'headline': title, 'source_url': url, 'publisher': 'Wire',
                'published_at': '2026-12-15T12:00:00Z', 'updated_at': revision}
    chain = [record('Title 1', 'https://example.com/1'),
             record('Title 1', 'https://example.com/2'),
             record('Title 2', 'https://example.com/2')]
    results = [deduplicate_news_records({'instrument_news': list(items)}) for items in permutations(chain)]
    assert all(result == results[0] for result in results)
    assert len(results[0][0]['instrument_news']) == 1
    assert results[0][1]['instrument_news'] == 2
    merged = results[0][0]['instrument_news'][0]
    assert 'Title 2' in merged['alternate_headlines']
    assert 'https://example.com/2' in merged['alternate_source_urls']
    revised = record('Title 2', 'https://example.com/2', '2026-12-15T13:00:00Z')
    assert len(deduplicate_news_records({'instrument_news': chain + [revised]})[0]['instrument_news']) == 2


def test_old_valid_sale_and_undated_invalid_sale_is_unknown_for_short_window():
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-12-15', 'analysis_horizon': 'short_1m'}
    sales = [{'transaction_type': 'Sale', 'transaction_date': '2026-10-01'},
             {'transaction_type': 'Sale', 'transaction_date': 'invalid'}]
    result = build_news_findings(state, {'Instrument news': NewsEvidence('x', []),
        'Sector news': NewsEvidence('x', []), 'StockTwits': SocialEvidence('x', {'eligible_message_count': 1}),
        'Insider sales': prepare_insider_sales({'data': sales}, state['trade_date'])})
    assert result['findings']['insider_sales']['transaction_count'] is None
    assert result['findings']['insider_sales']['discarded_records']['invalid_transaction_date'] == 1
    assert result['status'] == 'partial'


def test_invalid_filing_date_affects_only_windows_containing_transaction():
    sales = [{'transaction_type': 'Sale', 'transaction_date': '2026-10-01', 'filing_date': 'bad'}]
    evidence = prepare_insider_sales({'data': sales}, '2026-12-15')
    base = {'company_of_interest': 'NVDA', 'trade_date': '2026-12-15'}
    sources = {'Instrument news': NewsEvidence('x', []), 'Sector news': NewsEvidence('x', []),
               'StockTwits': SocialEvidence('x', {'eligible_message_count': 1}), 'Insider sales': evidence}
    short = build_news_findings({**base, 'analysis_horizon': 'short_1m'}, sources)
    medium = build_news_findings({**base, 'analysis_horizon': 'medium_3m'}, sources)
    assert short['findings']['insider_sales']['transaction_count'] == 0
    assert short['findings']['insider_sales']['discarded_records']['invalid_filing_date'] == 0
    assert short['status'] == 'available'
    assert medium['findings']['insider_sales']['transaction_count'] is None
    assert medium['findings']['insider_sales']['discarded_records']['invalid_filing_date'] == 1
    assert medium['status'] == 'partial'


def test_deduplication_chain_across_sources_is_order_independent():
    from itertools import permutations

    from finbotagents.agents.analyst_support.news.deduplication import deduplicate_news_records

    def record(title, url):
        return {'headline': title, 'source_url': url, 'publisher': 'Wire',
                'published_at': '2026-12-15T12:00:00Z', 'updated_at': None}
    company = [record('A', 'https://example.com/1'), record('B', 'https://example.com/2')]
    sector = [record('A', 'https://example.com/2')]
    results = [deduplicate_news_records({'instrument_news': list(order), 'sector_news': sector})
               for order in permutations(company)]
    assert results[0] == results[1]
    groups, counts = results[0]
    assert len(groups['instrument_news']) == 1 and not groups['sector_news']
    assert counts == {'instrument_news': 1, 'sector_news': 1}
    assert groups['instrument_news'][0]['source_groups'] == ['instrument_news', 'sector_news']
