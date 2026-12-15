import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from dateutil.relativedelta import relativedelta
from langchain_core.messages import AIMessage
from typer.testing import CliRunner

from cli.main import app
from finbotagents.agents.analyst_support import macro_findings as m
from finbotagents.agents.analysts.macro_analyst import create_macro_analyst

DAY = '2026-12-11'
STATE = {'company_of_interest': 'NVDA', 'trade_date': DAY, 'analysis_horizon': 'medium_3m'}


def evidence():
    monthly = [{'date': str(date(2024, 9, 1) + relativedelta(months=i)), 'value': str(100 + i)} for i in range(27)]
    daily = [{'date': str(date.fromisoformat(DAY) - timedelta(days=i)), 'value': str(4 + i / 1000)} for i in range(450)]
    return {'series': {name: {'series_id': sid, 'vintage_date': DAY, 'observations': monthly if name in {'cpi', 'core_pce', 'fed_funds_rate', 'unemployment'} else daily} for name in m.MACRO_INDICATORS for sid in [m.resolve_series_id(name)]}, 'news': '## Global\n### Fed interest rate decision\nnews'}


def build(ev, horizon):
    return m.build_macro_findings({**STATE, 'analysis_horizon': horizon}, m.calculate_macro(ev, DAY, horizon))


@pytest.mark.parametrize('horizon,months', [('short_1m', 1), ('medium_3m', 3), ('long_12m', 12)])
def test_horizon_selection_and_precision(horizon, months):
    result = build(evidence(), horizon)
    assert result['status'] == 'available'
    f = result['findings']
    assert ('unemployment' in f) == (months != 1)
    assert ('mom_pct' in f['cpi']) == (months != 12)
    assert ('inverted' in f['yield_curve']) == (months == 12)
    assert f['cpi']['yoy_pct'] == pytest.approx((126 / 114 - 1) * 100)
    assert f['fed_funds_rate'][f'change_{months}m_bps'] == pytest.approx(months * 100)
    assert f['yield_curve'][f'change_{months}m_bps'] == pytest.approx(-months * 3.0, abs=0.6)
    assert f['cpi']['vintage_date'] == DAY
    json.dumps(result, allow_nan=False)


def test_missing_reference_and_bad_data_do_not_hide_other_values():
    ev = evidence()
    ev['series']['cpi']['observations'] = [r for r in ev['series']['cpi']['observations'] if r['date'] != '2025-11-01']
    ev['series']['core_pce']['observations'].append({'date': '2026-12-01', 'value': 'NaN'})
    result = build(ev, 'medium_3m')
    assert result['status'] == 'partial'
    assert 'mom_pct' in result['findings']['cpi']
    assert result['unavailable']['cpi.yoy_pct'] == 'reference_observation_missing'
    assert result['findings']['core_pce']['observation_date'] == '2026-11-01'


def test_zero_negative_and_daily_tolerance():
    ev = evidence()
    ev['series']['yield_curve']['observations'] = [
        {'date': '2026-12-10', 'value': '-0.1'}, {'date': '2025-12-03', 'value': '0'}]
    result = build(ev, 'long_12m')
    curve = result['findings']['yield_curve']
    assert curve['inverted'] is True and curve['spread_bps'] == -10
    assert curve['change_12m_bps'] == -10
    ev['series']['yield_curve']['observations'][1]['date'] = '2025-12-02'
    assert 'yield_curve.change_12m_bps' in build(ev, 'long_12m')['unavailable']


def test_all_unavailable():
    ev = {'series': {name: {'reason': 'provider_error'} for name in m.MACRO_INDICATORS}}
    assert build(ev, 'medium_3m')['status'] == 'unavailable'


def test_cli_all_and_normal_share_data_and_fetch_once(monkeypatch):
    ev = evidence()
    calls = []
    def fetch(name, day, days):
        calls.append(name)
        return ev['series'][name]
    monkeypatch.setattr(m, '_fetch', fetch)
    monkeypatch.setattr(m, 'fetch_evidence', lambda *a, **k: ev['news'])
    llm = Mock()
    llm.invoke.return_value = AIMessage(content='report')
    normal = create_macro_analyst(llm)(STATE)
    assert normal['macro_report'] == 'report'
    llm.invoke.assert_called_once()
    calls.clear()
    runner = CliRunner()
    result = runner.invoke(app, ['key-findings', '--ticker', 'NVDA', '--date', DAY, '--horizon', 'all', '--analysts', 'macro'])
    assert result.exit_code == 0, result.output
    all_results = json.loads(result.stdout)['macro']
    assert len(calls) == len(set(calls)) == 6
    assert all_results['medium_3m'] == normal['macro_key_findings']
    for horizon in all_results:
        single = runner.invoke(app, ['key-findings', '--ticker', 'NVDA', '--date', DAY, '--horizon', horizon, '--analysts', 'macro'])
        assert json.loads(single.stdout)['macro'][horizon] == all_results[horizon]


def test_structured_fred_cache_preserves_full_data_and_vintage(monkeypatch, tmp_path):
    from finbotagents.dataflows.vendors import fred
    monkeypatch.setattr(fred, 'get_config', lambda: {'data_cache_dir': str(tmp_path)})
    monkeypatch.setattr(fred, '_fred_today', lambda: '2026-12-10')
    rows = [{'date': '2026-12-01', 'value': '123.456789'}]
    calls = []
    def request(path, params):
        calls.append((path, params))
        return {'seriess': [{'title': 'CPI'}]} if path == 'series' else {'observations': rows}
    monkeypatch.setattr(fred, '_request', request)
    first = fred.get_macro_observations('cpi', DAY, 100)
    second = fred.get_macro_observations('CPIAUCSL', DAY, 100)
    assert first == second and len(calls) == 2
    assert first['vintage_date'] == '2026-12-10'
    assert first['observations'][0]['value'] == '123.456789'
    assert all(p['realtime_start'] == p['realtime_end'] == '2026-12-10' for _, p in calls)


def test_zero_base_and_future_observations():
    ev = evidence()
    rows = ev['series']['cpi']['observations']
    next(row for row in rows if row['date'] == '2025-11-01')['value'] = '0'
    rows.append({'date': '2027-01-01', 'value': '999'})
    result = build(ev, 'medium_3m')
    assert result['findings']['cpi']['observation_date'] == '2026-11-01'
    assert result['unavailable']['cpi.yoy_pct'] == 'zero_base'


def test_api_key_missing_is_identified(monkeypatch):
    from finbotagents.dataflows.vendors.fred import FredNotConfiguredError
    monkeypatch.setattr(m, 'route_to_vendor', Mock(side_effect=FredNotConfiguredError('missing')))
    assert m._fetch('cpi', DAY, 100)['reason'] == 'api_key_missing'


def test_collection_parallel_and_context_is_preserved(monkeypatch):
    from contextvars import ContextVar
    from threading import Barrier
    context = ContextVar('test_macro_context', default='missing')
    context.set('analysis')
    barrier = Barrier(6, timeout=3)
    seen = []
    def fetch(name, day, days):
        seen.append((name, context.get()))
        barrier.wait()
        return {'reason': 'provider_error'}
    monkeypatch.setattr(m, '_fetch', fetch)
    result = m.collect_macro_evidence(STATE, ['medium_3m'])
    assert len(seen) == 6 and all(value == 'analysis' for _, value in seen)
    assert result['news'] is None


def test_one_failed_series_remains_partial_and_multianalyst_cli(monkeypatch):
    from finbotagents.agents.analyst_support import fundamentals, fundamentals_findings, market
    ev = evidence()
    ev['series']['cpi'] = {'reason': 'provider_error'}
    monkeypatch.setattr(m, '_fetch', lambda name, day, days: ev['series'][name])
    monkeypatch.setattr(market, 'run_market_findings', lambda state: {'status': 'available'})
    monkeypatch.setattr(fundamentals, 'collect_fundamentals_evidence', lambda state: {})
    monkeypatch.setattr(fundamentals_findings, 'build_fundamentals_findings', lambda state, data: {'status': 'available'})
    result = CliRunner().invoke(app, ['key-findings', '--ticker', 'NVDA', '--date', DAY, '--horizon', 'medium_3m', '--analysts', 'market,fundamentals,macro'])
    assert result.exit_code == 0, result.output
    output = json.loads(result.stdout)
    assert set(output) == {'market', 'fundamentals', 'macro'}
    macro = output['macro']['medium_3m']
    assert macro['status'] == 'partial' and macro['unavailable']['cpi'] == 'provider_error'
    assert 'core_pce' in macro['findings']


@pytest.mark.parametrize('field,bad', [
    ('series_id', 'DGS10'), ('vintage_date', '2027-01-01'),
    ('window_start', '2020-01-01'), ('window_end', '2026-12-10'),
    ('observations', [{'date': 'bad', 'value': '1'}]),
    ('observations', [{'date': '2027-01-01', 'value': '1'}]),
    ('observations', [{'date': '2026-12-01'}]),
    ('observations', ['bad']), ('metadata', []),
])
def test_corrupt_structured_cache_is_refetched(monkeypatch, tmp_path, field, bad):
    from finbotagents.dataflows.vendors import fred
    monkeypatch.setattr(fred, 'get_config', lambda: {'data_cache_dir': str(tmp_path)})
    monkeypatch.setattr(fred, '_fred_today', lambda: DAY)
    calls = []
    def request(path, params):
        calls.append(path)
        return {'seriess': [{'title': 'CPI'}]} if path == 'series' else {'observations': [{'date': '2026-12-01', 'value': '101'}]}
    monkeypatch.setattr(fred, '_request', request)
    original = fred.get_macro_observations('cpi', DAY, 100)
    path, = (tmp_path / 'fred').glob('*.json')
    corrupted = dict(original, **{field: bad})
    path.write_text(json.dumps(corrupted))
    assert fred.get_macro_observations('cpi', DAY, 100) == original
    assert calls == ['series', 'series/observations'] * 2


@pytest.mark.parametrize('field,value,reason', [
    ('series_id', 'DGS10', 'series_id_mismatch'),
    ('series_id', None, 'series_id_mismatch'),
    ('vintage_date', '2027-01-01', 'vintage_after_analysis_date'),
    ('vintage_date', None, 'invalid_vintage_date'),
    ('vintage_date', 'nonsense', 'invalid_vintage_date'),
])
def test_calculation_rejects_invalid_identity_without_affecting_others(field, value, reason):
    ev = evidence()
    ev['series']['cpi'][field] = value
    result = build(ev, 'medium_3m')
    assert result['status'] == 'partial' and result['unavailable']['cpi'] == reason
    assert 'cpi' not in result['findings'] and 'core_pce' in result['findings']


@pytest.mark.parametrize('bad', ['NaN', 'Infinity', '-Infinity', 'broken'])
def test_invalid_latest_is_flagged_but_older_invalid_and_missing_are_not(bad):
    ev = evidence()
    rows = ev['series']['cpi']['observations']
    rows.append({'date': '2026-12-01', 'value': bad})
    result = build(ev, 'medium_3m')
    assert result['status'] == 'partial'
    assert result['unavailable']['cpi.latest_observation'] == 'invalid_numeric_value'
    assert result['findings']['cpi']['observation_date'] == '2026-11-01'
    assert 'yoy_pct' in result['findings']['cpi']
    rows[-1] = {'date': '2026-12-01', 'value': '.'}
    rows.append({'date': '2024-10-01', 'value': bad})
    result = build(ev, 'medium_3m')
    assert 'cpi.latest_observation' not in result['unavailable']


@pytest.mark.parametrize('horizon,forbidden', [
    ('short_1m', ('change_3m_', 'change_12m_')),
    ('medium_3m', ('change_12m_',)),
])
def test_render_omits_out_of_horizon_errors_and_keeps_required_errors(horizon, forbidden):
    ev = evidence()
    rows = ev['series']['fed_funds_rate']['observations']
    latest = date(2026, 11, 1)
    target = str(latest - relativedelta(months=1 if horizon == 'short_1m' else 3))
    rows[:] = [r for r in rows if r['date'] != target]
    entries = m.calculate_macro(ev, DAY, horizon)
    rendered = '\n'.join(m.render_macro(entry) for entry in entries.values())
    for token in forbidden:
        assert token not in rendered
    assert f'change_{1 if horizon == "short_1m" else 3}m_bps: unavailable' in rendered


def test_local_short_only_fetches_required_series(monkeypatch):
    calls = []
    monkeypatch.setattr(m, '_fetch', lambda name, day, days: calls.append(name) or {'reason': 'provider_error'})
    m.collect_macro_evidence(STATE, ['short_1m'])
    assert len(calls) == 5 and 'unemployment' not in calls
    calls.clear()
    m.collect_macro_evidence(STATE, ['short_1m', 'medium_3m', 'long_12m'])
    assert len(calls) == 6 and 'unemployment' in calls
    calls.clear()
    monkeypatch.setattr(m, 'fetch_evidence', lambda *a, **k: 'news')
    m.collect_macro_evidence(STATE, ['short_1m'], include_news=True)
    assert len(calls) == 6 and 'unemployment' in calls


def test_manager_macro_context_keeps_observation_units_and_reference_dates():
    from finbotagents.agents.managers.research_context import build_research_context
    ev = evidence()
    ev['series']['yield_curve']['metadata'] = {'frequency': 'Daily', 'units': 'Percent'}
    ev['series']['cpi']['metadata'] = {'frequency': 'Monthly', 'units': 'Index 1982-1984=100'}
    findings = build(ev, 'medium_3m')
    text, _ = build_research_context({'macro_key_findings': findings})
    for item in ('Daily', 'Monthly', 'Percent', 'Index 1982-1984=100', '2026-12-11',
                 '2026-11-01', '2025-11-01', '2026-09-11', 'basis points', 'percentage points'):
        assert item in text
    assert 'observation unit' in text and 'reference:' in text
