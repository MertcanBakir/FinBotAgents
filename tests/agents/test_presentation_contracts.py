"""Exercise actual findings builders against manager presentation contracts."""

from copy import deepcopy
from datetime import UTC, datetime

import pandas as pd
import pytest

from finbotagents.agents.analyst_support.fundamentals import presentation as fundamentals
from finbotagents.agents.analyst_support.fundamentals.findings import build_fundamentals_findings
from finbotagents.agents.analyst_support.macro import (
    findings as macro_findings,
    presentation as macro,
)
from finbotagents.agents.analyst_support.market import (
    evidence as market_evidence,
    findings as market_findings,
    presentation as market,
)
from finbotagents.agents.analyst_support.news import presentation as news
from finbotagents.agents.analyst_support.news.findings import build_news_findings
from finbotagents.agents.managers.research_context import render_analyst_findings
from finbotagents.dataflows.vendors.yahoo.news import NewsEvidence
from tests.support.financial_evidence import fundamentals_evidence, macro_evidence
from tests.support.market_fixtures import _rows_for_findings

HORIZONS = ('short_1m', 'medium_3m', 'long_12m')


def unclassified(value, contract, path=(), parent=''):
    errors = []
    if isinstance(value, dict):
        for key, item in value.items():
            field_path = (*path, str(key))
            if hasattr(contract, 'classify_field'):
                classified = contract.classify_field(field_path) is not None
            else:
                classified = key in contract.EXCLUDED_FIELDS or contract.contract_key(key, parent=parent)
            if not classified:
                errors.append('.'.join(field_path).replace('.[]', '[]'))
            errors.extend(unclassified(item, contract, (*path, str(key)), key))
    elif isinstance(value, list):
        for item in value:
            errors.extend(unclassified(item, contract, (*path, '[]'), parent))
    return errors


def actual_results(monkeypatch, horizon):
    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-12-11',
             'analysis_horizon': horizon, 'asset_type': 'stock'}
    rows = _rows_for_findings(350)
    rows['Date'] = pd.bdate_range(end=state['trade_date'], periods=len(rows))
    rows.attrs['yahoo_daily_provenance'] = {'observed_at': '2026-12-12T13:00:00+00:00', 'exchange_timezone': 'America/New_York'}
    monkeypatch.setattr(market_evidence, 'load_prices', lambda *a, **kw: rows)
    article = {'title': 'Example headline', 'link': 'https://example.com/private', 'publisher': 'Wire',
               'pub_date': datetime(2026, 12, 10, tzinfo=UTC)}
    ev = {'Instrument news': NewsEvidence('fixture', [article]), 'Sector news': NewsEvidence('fixture', []),
          'Insider sales': 'No insider transactions reported'}
    return {
        'market': (market, market_findings.run_market_findings(state)),
        'fundamentals': (fundamentals, build_fundamentals_findings(state, fundamentals_evidence())),
        'macro': (macro, macro_findings.build_macro_findings(state, macro_findings.calculate_macro(macro_evidence(), state['trade_date'], horizon))),
        'news': (news, build_news_findings(state, ev)),
    }


@pytest.mark.parametrize('horizon', HORIZONS)
def test_real_findings_have_explicit_field_decisions(monkeypatch, horizon):
    for name, (contract, result) in actual_results(monkeypatch, horizon).items():
        metadata = {key: value for key, value in result.items() if key not in {'status', 'findings', 'unavailable'}}
        assert not unclassified(metadata, contract), (name, unclassified(metadata, contract))
        assert not unclassified(result.get('findings', {}), contract), (name, unclassified(result.get('findings', {}), contract))
        assert all(contract.allowed_unavailable(path) for path in result.get('unavailable', {})), (name, result.get('unavailable'))
        before = deepcopy(result)
        render_analyst_findings(name, result)
        assert result == before


def test_unclassified_field_is_detected_but_not_forwarded():
    result = {'status': 'available', 'findings': {'close': 120, 'new_unclassified_metric': 'SECRET'}}
    assert unclassified(result['findings'], market) == ['new_unclassified_metric']
    assert not market.allowed_unavailable('new_unclassified_metric')
    assert 'SECRET' not in render_analyst_findings('market', result)


@pytest.mark.parametrize('field', ['new_metric', 'value'])
def test_news_article_unclassified_fields_are_detected(monkeypatch, field):
    _, result = actual_results(monkeypatch, 'short_1m')['news']
    result['findings']['instrument_news']['items'][0][field] = 'SENTINEL'
    assert f'instrument_news.items[].{field}' in unclassified(result['findings'], news)
    assert 'SENTINEL' not in render_analyst_findings('news', result)


def test_news_notes_deduplicate_after_normalization():
    result = {'status': 'available', 'findings': {
        'instrument_news': {'coverage_note': 'first\nsecond'},
        'sector_news': {'coverage_note': 'first second'},
    }}
    assert render_analyst_findings('news', result).count('Coverage note: first second') == 1


def test_news_coverage_notes_only_from_known_groups():
    result = {'status': 'partial', 'findings': {
        'instrument_news': {'coverage_note': 'Known\nsource', 'provider_metadata': 'HIDDEN'},
        'sector_news': {'coverage_note': 'Known\nsource'},
        'social_reaction': {'coverage_note': ['malformed']},
        'unknown_group': {'coverage_note': 'INJECTED'},
    }}
    text = render_analyst_findings('news', result)
    assert text.count('Coverage note: Known source') == 1
    assert 'INJECTED' not in text and 'HIDDEN' not in text and 'malformed' not in text


def test_news_coverage_notes_keep_original_group_order():
    data = {'status': 'available', 'findings': {
        'sector_news': {'coverage_note': 'Sector first'},
        'instrument_news': {'coverage_note': 'Instrument second'},
    }}
    text = render_analyst_findings('news', data)
    assert text.index('Sector first') < text.index('Instrument second')


@pytest.mark.parametrize('horizon', HORIZONS)
def test_missing_data_paths_have_explicit_decisions(monkeypatch, horizon):
    from finbotagents.dataflows.errors import NoMarketDataError

    state = {'company_of_interest': 'NVDA', 'trade_date': '2026-12-11',
             'analysis_horizon': horizon, 'asset_type': 'stock'}
    monkeypatch.setattr(market_evidence, 'load_prices', lambda *a, **k: (_ for _ in ()).throw(NoMarketDataError('NVDA')))
    results = {
        'market': (market, market_findings.run_market_findings(state)),
        'fundamentals': (fundamentals, build_fundamentals_findings(state, {'sources': {}, 'facts': {}, 'errors': {}})),
        'macro': (macro, macro_findings.build_macro_findings(state, macro_findings.calculate_macro({'series': {}}, state['trade_date'], horizon))),
        'news': (news, build_news_findings(state, {})),
    }
    for name, (contract, result) in results.items():
        assert not unclassified(result.get('findings', {}), contract), name
        assert all(contract.allowed_unavailable(path) for path in result.get('unavailable', {})), (name, result.get('unavailable'))


def test_explicit_inclusion_exclusion_and_nested_unknown_fields():
    data = {'status': 'available', 'findings': {'zones': {'status': 'available', 'items': [
        {'lower': 10, 'upper': 20, 'source_url': 'PRIVATE_URL', 'new_unknown_field': 'PRIVATE_FIELD'}]}, 'close': 15}}
    assert unclassified(data['findings'], market) == ['zones.items[].new_unknown_field']
    text = render_analyst_findings('market', data)
    assert 'lower: 10' in text and 'upper: 20' in text
    assert 'PRIVATE_URL' not in text and 'PRIVATE_FIELD' not in text


@pytest.mark.parametrize(('field', 'value', 'expected'), [
    ('headline', 'HEADLINE_PROBE', 'headline: HEADLINE_PROBE'),
    ('publisher', 'PUBLISHER_PROBE', 'publisher: PUBLISHER_PROBE'),
    ('published_at', '2030-01-02T00:00:00Z', 'published at: 2030-01-02T00:00:00Z'),
    ('updated_at', '2030-01-03T00:00:00Z', 'updated at: 2030-01-03T00:00:00Z'),
    ('provider_topics', ['TOPIC_PROBE'], 'provider topics: TOPIC_PROBE'),
    ('source_groups', ['GROUP_PROBE'], 'source groups: GROUP_PROBE'),
])
def test_included_article_fields_reach_context(field, value, expected):
    path = ('instrument_news', 'items', '[]', field)
    assert news.classify_field(path) == 'included'
    data = {'status': 'available', 'findings': {'instrument_news': {'items': [{field: value}]}}}
    assert expected in render_analyst_findings('news', data)


def test_article_exclusions_and_representation_exceptions():
    # Sources and raw article content are deliberately excluded, while the
    # enclosing source and coverage note are presented at group level.
    assert news.classify_field(('instrument_news', 'items', '[]', 'source_url')) == 'excluded'
    data = {'status': 'available', 'findings': {'instrument_news': {
        'source': 'GROUP_SOURCE', 'coverage_note': 'COVERAGE_PROBE',
        'items': [{'headline': 'VISIBLE_PROBE', 'source_url': 'HIDDEN_URL', 'summary': 'HIDDEN_TEXT'}],
    }}}
    text = render_analyst_findings('news', data)
    assert all(token in text for token in ('GROUP_SOURCE', 'COVERAGE_PROBE', 'VISIBLE_PROBE'))
    assert 'HIDDEN_URL' not in text and 'HIDDEN_TEXT' not in text


def test_dynamic_contract_definitions_are_authoritative(monkeypatch):
    assert market.contract_key('rsi_14') and market.allowed_unavailable('rsi_14_lag_1')
    monkeypatch.setattr(market, 'DYNAMIC_FIELDS', ())
    assert not market.contract_key('rsi_14')
    monkeypatch.setattr(market, 'UNAVAILABLE_DYNAMIC_FIELDS', ())
    assert not market.allowed_unavailable('rsi_14_lag_1')
    assert macro.contract_key('change_3m_bps')
    monkeypatch.setattr(macro, 'DYNAMIC_FIELDS', ())
    assert not macro.contract_key('change_3m_bps')
    assert fundamentals.contract_key('gross_margin_pct_yoy_change', parent='provenance')
    monkeypatch.setattr(fundamentals, 'DYNAMIC_FIELDS', ())
    assert not fundamentals.contract_key('gross_margin_pct_yoy_change', parent='provenance')


@pytest.mark.parametrize(('name', 'contract', 'findings', 'expected'), [
    ('market', market, {'close': 123.456, 'rsi_14': 54.321}, ['close: 123.456', 'rsi 14: 54.32']),
    ('fundamentals', fundamentals, {'growth': {'revenue': {'value': 123, 'unit': 'USD'}, 'revenue_growth_yoy_pct': 8.765}}, ['value: 123', 'unit: USD', 'revenue growth yoy (%): 8.77']),
    ('macro', macro, {'cpi': {'mom_pct': 1.236, 'reference_observations': {'mom_pct': [{'date': '2026-10-01', 'value_in_observation_unit': 101}]}}}, ['mom (%): 1.24', '101 on 2026-10-01']),
])
def test_representative_included_values_reach_context(name, contract, findings, expected):
    assert not unclassified(findings, contract)
    text = render_analyst_findings(name, {'status': 'available', 'findings': findings})
    assert all(value in text for value in expected)


def test_macro_reference_dates_are_compacted_into_reference_output():
    # The separate reference_dates field is intentionally merged with its
    # matching observation in the rendered metric, not emitted twice.
    findings = {'cpi': {'mom_pct': 1.25, 'reference_dates': {'mom_pct': ['2026-10-01']},
                        'reference_observations': {'mom_pct': [{'date': '2026-10-01', 'value_in_observation_unit': 101}]}}}
    assert not unclassified(findings, macro)
    text = render_analyst_findings('macro', {'status': 'available', 'findings': findings})
    assert '101 on 2026-10-01' in text and text.count('2026-10-01') == 1
    assert 'reference dates' not in text
