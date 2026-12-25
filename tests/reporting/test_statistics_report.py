from finbotagents.statistics_report import model, render_html, render_markdown


def example():
    item = {'provider': 'example', 'http_requests': 2, 'http_durations': [1.0, 3.0],
            'retries': 0, 'timeouts': 0, 'cache_hit': 1, 'cache_miss': 0,
            'fallback': False, 'duration_seconds': 20.0, 'status': 'success'}
    run = {'start_seconds': 1.0, 'end_seconds': 4.0, 'llm_seconds': 1.0,
           'llm_calls': 1, 'tokens_in': 10, 'tokens_out': 5,
           'analyst_performance': {'collection_seconds': 2.0, 'sources': {'fetch': item}}}
    row = {'agent': 'Market Analyst', 'duration_seconds': 3.0, 'llm_seconds': 1.0,
           'llm_calls': 1, 'tokens_in': 10, 'tokens_out': 5, 'usage_missing': 0,
           'status': 'completed', 'runs': [run]}
    return [row], {'total_seconds': 8.0, 'pre_analysis_seconds': 2.0}


def test_provider_uses_http_timings_not_source_duration():
    rows, meta = example()
    _, summary, _, tables, _ = model(rows, meta, 'en')
    assert tables[2][0][0][2:4] == ['2.00s', '3.00s']
    assert dict(summary)['Parallel analysis'] == '3.00s'
    rows[0]['runs'][0]['analyst_performance']['sources']['fetch']['http_durations'].pop()
    assert model(rows, meta, 'en')[3][2][0][0][2:4] == ['N/A', 'N/A']


def test_pre_analysis_has_three_operations_in_both_languages():
    rows, meta = example()
    meta['portfolio_seconds'] = 12.0  # Legacy reports may still carry the old field.
    for language in ('tr', 'en'):
        pre_rows = model(rows, meta, language)[3][0]
        assert len(pre_rows) == 3
        assert all('portfolio' not in row[0][0].lower() and 'portföy' not in row[0][0].lower()
                   for row in pre_rows)


def test_html_structure_and_escaping():
    rows, meta = example()
    rows[0]['agent'] = '<script>x</script>'
    html = render_html(rows, meta, 'tr')
    assert html.count('<table ') == 3
    assert html.count('<h3>') == 4
    assert '<script>' not in html and '&lt;script&gt;' in html
    assert 'class="stats-toggle" type="checkbox"' in html
    assert '<tr class="stats-detail"><td colspan="8">' in html
    assert ' checked' not in html
    assert 'class="gantt"' in html
    assert render_markdown(rows, meta, 'tr').count('### 5.') == 4


def test_ambiguous_fallback_not_attributed_to_one_provider():
    rows, meta = example()
    rows[0]['runs'][0]['analyst_performance']['sources']['fetch']['fallback'] = True
    values = model(rows, meta, 'en')[3][2][0][0]
    assert values[1:4] == ['N/A', 'N/A', 'N/A']


def test_vendor_errors_are_scrubbed_from_snapshot():
    from uuid import uuid4

    from finbotagents.agent_stats import AgentStatsHandler

    handler = AgentStatsHandler()
    run = uuid4()
    handler.on_chain_start({}, {}, run_id=run, metadata={'langgraph_node': 'Market Analyst'})
    handler.analyst_performance(run, {'sources': {'query': {'provider_failures': [
        {'reason': 'Timeout https://example.test/?token=secret'}]}}})
    handler.on_chain_end({}, run_id=run)
    assert 'secret' not in str(handler.snapshot())
    assert 'timeout' in str(handler.snapshot())


def test_provider_attempts_merge_yahoo_and_preserve_fallback_metrics():
    rows, meta = example()
    item = rows[0]['runs'][0]['analyst_performance']['sources']['fetch']
    item.pop('provider')
    item['http_requests'] = 3
    item['provider_attempts'] = [
        {'provider': 'yahoo', 'fallback': False, 'http_requests': 1, 'http_durations': [1.0], 'retries': 1, 'timeouts': 1, 'cache_hit': 0, 'cache_miss': 0},
        {'provider': 'fmp', 'fallback': True, 'http_requests': 2, 'http_durations': [2.0, 4.0], 'retries': 0, 'timeouts': 0, 'cache_hit': 0, 'cache_miss': 0},
    ]
    meta['sources'] = {'identity': {'provider': 'yfinance', 'http_requests': 1, 'http_durations': [2.0], 'retries': 0, 'timeouts': 0, 'cache_hit': 0, 'cache_miss': 0, 'fallback': False}}
    _, summary, _, tables, _ = model(rows, meta, 'en')
    by_name = {v[0]: v for v, _ in tables[2]}
    assert set(by_name) == {'yfinance', 'fmp'}
    assert by_name['yfinance'][1:6] == ['2', '1.50s', '2.00s', '1', '1']
    assert by_name['fmp'][1:6] == ['2', '3.00s', '4.00s', '0', '0']
    assert dict(summary)['HTTP'] == '4'


def test_fundamentals_provider_attempts_capture_http_and_safe_response_metadata():
    from datetime import timedelta
    from types import SimpleNamespace

    from finbotagents.analyst_metrics import http_attempt, provider_attempt
    from finbotagents.dataflows.fundamentals_runtime import runtime

    stats = {'http_requests': 0, 'retries': 0, 'timeouts': 0, 'cache_hit': 0, 'cache_miss': 0}
    token = runtime.set(stats)
    try:
        with provider_attempt('sec', False), http_attempt(stats) as observation:
            observation.response = SimpleNamespace(status_code=200, elapsed=timedelta(seconds=.4), headers={'Content-Length': '123', 'Authorization': 'secret'})
        attempt = stats['provider_attempts'][0]
        assert attempt['http_requests'] == 1
        assert attempt['http_details'][0]['ttfb_seconds'] == .4
        assert attempt['http_details'][0]['response_size_bytes'] == 123
        assert 'secret' not in str(stats)
    finally:
        runtime.reset(token)


def test_agent_details_format_yahoo_calls_and_provider_without_python_dicts():
    rows, meta = example()
    item = rows[0]['runs'][0]['analyst_performance']['sources']['fetch']
    item.pop('provider')
    item.update(providers={'fetch': {'provider': 'yahoo'}}, yahoo_calls=[1.2], status='partial', queries={'fetch:yahoo': 1.2})
    values, detail = model(rows, meta, 'tr')[3][1][0]
    assert 'kısmi' in values[-1]
    assert 'yfinance' in detail and 'Yahoo çağrısı' in detail
    assert "{'" not in detail


def test_yahoo_lock_wait_is_observed_without_changing_lock():
    import threading
    from types import SimpleNamespace

    from finbotagents.dataflows.vendors.yahoo.timing import observe_yahoo

    namespace = {'__name__': 'yfinance.data'}
    exec('def _get_cookie_and_crumb(self):\n    self._cookie_lock.acquire()\n    try:\n        return 1\n    finally:\n        self._cookie_lock.release()\n', namespace)
    owner = SimpleNamespace(_cookie_lock=threading.Lock())
    item = {}
    with observe_yahoo(item):
        assert namespace['_get_cookie_and_crumb'](owner) == 1
    assert item['yahoo_seconds']['session_lock_wait'] >= 0
    assert not owner._cookie_lock.locked()


def test_yahoo_curl_transport_timing_is_extracted():
    from types import SimpleNamespace

    from curl_cffi import CurlInfo

    from finbotagents.dataflows.vendors.yahoo.timing import observe_yahoo

    values = {CurlInfo.NAMELOOKUP_TIME: .01, CurlInfo.CONNECT_TIME: .03,
              CurlInfo.APPCONNECT_TIME: .06, CurlInfo.STARTTRANSFER_TIME: .2,
              CurlInfo.TOTAL_TIME: .5, CurlInfo.NUM_CONNECTS: 1, CurlInfo.SIZE_DOWNLOAD_T: 300}
    class Handle:
        def getinfo(self, key):
            return values[key]
    namespace = {'__name__': 'curl_cffi.requests.session'}
    exec('def _parse_response(c, response):\n    return response\ndef request(c, response):\n    return _parse_response(c, response)\n', namespace)
    response = SimpleNamespace(status_code=200, headers={})
    item = {}
    with observe_yahoo(item):
        namespace['request'](Handle(), response)
    detail = item['http_details'][0]
    assert detail['dns_seconds'] == .01
    assert round(detail['tcp_seconds'], 2) == .02
    assert round(detail['tls_seconds'], 2) == .03
    assert detail['ttfb_seconds'] == .2
    assert detail['download_seconds'] == .3
    assert detail['response_size_bytes'] == 300
    assert detail['connection_reused'] is False


def test_gantt_uses_one_origin_and_full_elapsed_duration():
    rows, meta = example()
    meta.update(pre_analysis_seconds=40.0, total_seconds=123.2)
    html = render_html(rows, meta, 'tr')
    assert 'Pre-analysis 0.00–40.00s' in html
    assert 'Market Analyst 41.00–44.00s · 3.00s' in html
    assert '123.20s' in html
    assert 'width:32.47%' in html


def test_identity_yahoo_timings_and_fallback_are_not_duplicated():
    rows, meta = example()
    meta['sources'] = {'identity': {'provider': 'yahoo', 'http_requests': 1,
        'http_durations': [.2], 'cache_hit': 0, 'cache_miss': 0, 'retries': 0,
        'timeouts': 0, 'yahoo_seconds': {'cookie': 2.0, 'crumb': 1.0, 'session': 3.0}}}
    _, _, _, tables, _ = model(rows, meta, 'tr')
    values, detail = next((v, d) for v, d in tables[2] if v[0] == 'yfinance')
    assert values[6] == '0'
    assert detail.count('cookie: 2.00s') == 1
    assert detail.count('crumb: 1.00s') == 1
    assert detail.count('session: 3.00s') == 1


def test_recovered_market_data_and_single_llm_call_are_not_duplicated():
    rows, meta = example()
    item = rows[0]['runs'][0]['analyst_performance']['sources']['fetch']
    item.update(provider='tiingo', fallback=True, status='success', timeouts=1)
    rows[0]['runs'][0]['llm_details'] = [{'duration_seconds': 1., 'tokens_in': 10, 'tokens_out': 5, 'status': 'completed'}]
    values, detail = model(rows, meta, 'tr')[3][1][0]
    assert 'alternatif sağlayıcı' in values[-1]
    assert 'LLM 1:' not in detail
    rows[0]['runs'][0]['llm_details'].append({'duration_seconds': .5, 'status': 'completed'})
    assert 'LLM 1:' in model(rows, meta, 'tr')[3][1][0][1]


def test_unsuccessful_alternative_does_not_mark_recovered():
    rows, meta = example()
    item = rows[0]['runs'][0]['analyst_performance']['sources']['fetch']
    item.update(fallback=False, status='success', provider_attempts=[
        {'provider': 'yfinance', 'fallback': False, 'status': 'completed'},
        {'provider': 'tiingo', 'fallback': True, 'status': 'error'}])
    assert 'alternatif sağlayıcı' not in model(rows, meta, 'tr')[3][1][0][0][-1]


def test_implicit_lock_reports_only_observable_wait():
    """Some CPython versions omit C profiler events for implicit __enter__."""
    import sys
    import threading
    from types import SimpleNamespace

    from finbotagents.dataflows.vendors.yahoo.timing import observe_yahoo

    namespace = {'__name__': 'yfinance.data'}
    exec('def _get_cookie_and_crumb(self):\n    with self._cookie_lock:\n        return 1\n', namespace)
    owner = SimpleNamespace(_cookie_lock=threading.Lock())
    observed = []
    def probe(frame, event, arg):
        if event == 'c_return' and getattr(arg, '__self__', None) is owner._cookie_lock:
            observed.append(arg.__name__)
    previous = sys.getprofile()
    try:
        sys.setprofile(probe)
        namespace['_get_cookie_and_crumb'](owner)
    finally:
        sys.setprofile(previous)
    item = {"provider": "yfinance"}
    with observe_yahoo(item):
        namespace['_get_cookie_and_crumb'](owner)
    assert not owner._cookie_lock.locked()
    assert item["yahoo_seconds"]["session"] >= 0
    if "__enter__" in observed or "acquire" in observed:
        assert item["yahoo_seconds"]["session_lock_wait"] >= 0
    else:
        assert "session_lock_wait" not in item["yahoo_seconds"]
        assert "Session Lock Wait: N/A" in render_html([], {"sources": {"identity": item}}, "en")


def test_unmeasured_requests_and_incomplete_runs():
    rows, meta = example()
    run = rows[0]["runs"][0]
    run.pop("end_seconds")
    run["llm_details"] = [{"duration_seconds": 1.0}, {"duration_seconds": 2.0}]
    run["analyst_performance"]["sources"]["unknown"] = {"status": "unavailable"}
    html = render_html(rows, meta, "tr")
    assert "2 + ?" in html and "0 + ?" in html
    assert "LLM 2: 2.00s" in html
    assert "veri: kısmi" in html
    assert "Market Analyst 3.00" not in html


def test_report_quality_for_missing_and_skipped_sources():
    for status, tone in (("empty", "partial"), ("skipped", "skipped"), ("timeout", "failed")):
        rows, meta = example()
        run = rows[0]["runs"][0]
        run["analyst_performance"]["sources"]["fetch"]["status"] = status
        assert f'stats-status {tone}' in render_html(rows, meta, "en")


def test_stats_keep_cache_provenance_and_fallback_reasons():
    from finbotagents.agent_stats import append_agent_stats, render_agent_stats
    assert append_agent_stats("decision",[])=="decision"
    assert "No measurements" in render_agent_stats([])
    item={"cache_hit":1,"cache_miss":0,"duration_seconds":1,"status":"partial","retries":1,"timeouts":0,
          "provider":"yfinance","fallback":True,"yahoo_calls":[.1],"yahoo_seconds":{"session":.05},
          "profile_cache":{"source":"Yahoo","observed_on":"2026-01-01"},
          "provider_failures":[{"method":"fetch","provider":"primary","reason":"timeout"}]}
    row={"agent":"Market Analyst","duration_seconds":2,"llm_calls":1,"tokens_in":5,"tokens_out":3,
         "data_accesses":{"fetch":1},"usage_missing":False,"errors":0,"status":"partial",
         "analyst_performance":{"collection_seconds":1,"sources":{"fetch":item}}}
    result=append_agent_stats("decision",[row])
    for text in ("Collection and calculations","Cached profile: Yahoo (2026-01-01)","primary: timeout","fallback: True","0.050s"):
        assert text in result
