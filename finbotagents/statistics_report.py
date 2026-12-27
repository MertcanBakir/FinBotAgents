"""Compact, self-contained presentation of run measurements.

Only recorded observations are displayed. Source and HTTP timings are different
quantities and are never substituted for each other.
"""
from collections import defaultdict
from html import escape


def provider_name(name):
    return 'yfinance' if str(name).lower() in ('yahoo', 'yahoo finance', 'yfinance') else str(name)


def fmt(value, suffix=''):
    if value is None:
        return 'N/A'
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, float):
        return f'{value:.2f}{suffix}'
    return f'{value:,}{suffix}' if isinstance(value, int) else str(value)


def _sources(rows, meta):
    sources = []
    for row in rows:
        for run in row.get('runs', [row]):
            perf = run.get('analyst_performance') or run.get('fundamentals_performance') or {}
            for name, item in perf.get('sources', {}).items():
                sources.append((name, item))
    sources += list((meta.get('sources') or {}).items())
    return sources


def counter(items, key):
    return sum(i[key] for i in items) if items and all(key in i for i in items) else None


_PARALLEL = {'Market Analyst', 'Macro Analyst', 'News Analyst', 'Fundamentals Analyst', 'Central Memory'}


def _intervals(rows):
    for index, row in enumerate(rows):
        for number, run in enumerate(row.get('runs', [])):
            start, end = run.get('start_seconds'), run.get('end_seconds')
            if start is not None and end is not None and 0 <= start <= end:
                yield f'run_{index}_{number}', row['agent'], start, end


def _timeline(rows, meta):
    """Use analysis-relative seconds. Graph runs already share one clock."""
    offset = meta.get('pre_analysis_seconds') or 0
    timeline = []
    if offset > 0:
        timeline.append({'id': 'pre_analysis', 'label': 'Pre-analysis', 'start_seconds': 0,
                         'end_seconds': offset, 'duration_seconds': offset})
    for key, label, start, end in _intervals(rows):
        timeline.append({'id': key, 'label': label, 'start_seconds': offset + start,
                         'end_seconds': offset + end, 'duration_seconds': end - start})
    return timeline


def _summary(rows, meta, sources):
    intervals = [(start, end) for _, name, start, end in _intervals(rows) if name in _PARALLEL]
    parallel = None
    if intervals:
        parallel = max(end for _, end in intervals) - min(start for start, _ in intervals)

    partial = []
    if any(row.get('usage_missing') for row in rows):
        partial.extend(['input_tokens', 'output_tokens'])

    def observed(field, counts):
        known = [count for count in counts if count is not None]
        if not known:
            return None
        if len(known) < len(counts):
            partial.append(field)
        return sum(known)

    items = [item for _, item in sources]
    fallbacks = []
    for name, item in sources:
        if 'provider_attempts' in item:
            fallbacks.append(sum(bool(a.get('fallback')) for a in item['provider_attempts']))
        elif 'fallback' in item or name == 'identity':
            fallbacks.append(int(bool(item.get('fallback'))))
        else:
            fallbacks.append(None)

    return {
        'total_seconds': meta.get('total_seconds'),
        'pre_analysis_seconds': meta.get('pre_analysis_seconds'),
        'parallel_seconds': parallel,
        'llm_calls': sum(row.get('llm_calls', 0) for row in rows),
        'input_tokens': sum(row.get('tokens_in', 0) for row in rows),
        'output_tokens': sum(row.get('tokens_out', 0) for row in rows),
        'http_requests': observed('http_requests', [item.get('http_requests') for item in items]),
        'retries': counter(items, 'retries'),
        'timeouts': counter(items, 'timeouts'),
        'fallbacks': observed('fallbacks', fallbacks),
        'partial_fields': partial,
    }


def overview(rows, meta):
    """Only expose section 5.1, without per-source or call diagnostics."""
    return {'summary': _summary(rows, meta, _sources(rows, meta)), 'timeline': _timeline(rows, meta)}


def model(rows, meta, language):
    tr = language == 'tr'
    labels = (["Genel Performans Özeti", "Pre-analysis", "Agent Performansları", "Veri Sağlayıcı Performansları"] if tr else
              ["Performance Overview", "Pre-analysis", "Agent Performance", "Data Provider Performance"])
    sources = _sources(rows, meta)
    providers = defaultdict(list)
    for source_name, item in sources:
        attempts = item.get('provider_attempts') or []
        if attempts:
            for attempt in attempts:
                providers[provider_name(attempt['provider'])].append({**attempt, '_attributed': True})
            continue
        provider = item.get('provider')
        if provider:
            providers[provider_name(provider)].append({**item, 'fallback': False} if source_name == 'identity' and 'fallback' not in item else item)
        else:
            mapped = {v.get('provider') for v in item.get('providers', {}).values() if v.get('provider')}
            for candidate in mapped:
                providers[provider_name(candidate)].append(item if len(mapped) == 1 else {**item, 'ambiguous_provider': True})
    def cache(items):
        a, b = counter(items, 'cache_hit'), counter(items, 'cache_miss')
        return f'{fmt(a)}/{fmt(b)}'
    provider_rows = []
    for name, items in sorted(providers.items()):
        durations = [x for item in items for x in item.get('http_durations', [])]
        # Attempts spanning providers cannot safely be attributed to the final provider.
        ambiguous = any(i.get('ambiguous_provider') or (not i.get('_attributed') and (i.get('fallback') or i.get('provider_failures'))) for i in items)
        count = counter(items, 'http_requests') if not ambiguous else None
        # Averages are valid only when every counted HTTP request was timed.
        complete = count is not None and len(durations) == count and count > 0
        fallbacks = sum(bool(i.get('fallback')) for i in items) if all('fallback' in i for i in items) else None
        values = [name, fmt(count), fmt(sum(durations) / len(durations), 's') if complete else 'N/A',
                  fmt(max(durations), 's') if complete else 'N/A', fmt(counter(items, 'retries') if not ambiguous else None),
                  fmt(counter(items, 'timeouts') if not ambiguous else None), fmt(fallbacks), cache(items) if not ambiguous else 'N/A']
        details = []
        for item in items:
            for detail in item.get('http_details', []):
                details.append(f'HTTP {fmt(detail.get("status"))}; TTFB: {fmt(detail.get("ttfb_seconds"), "s")}; '
                               f'DNS: {fmt(detail.get("dns_seconds"), "s")}; TCP: {fmt(detail.get("tcp_seconds"), "s")}; '
                               f'TLS: {fmt(detail.get("tls_seconds"), "s")}; '
                               f'{"İndirme" if tr else "Download"}: {fmt(detail.get("download_seconds"), "s")}; '
                               f'{"Bağlantı yeniden kullanımı" if tr else "Connection reuse"}: {fmt(detail.get("connection_reused"))}; '
                               f'{"Yanıt boyutu" if tr else "Response size"}: {fmt(detail.get("response_size_bytes"), " B")}')
        for _, item in sources:
            if name == 'yfinance' and (provider_name(item.get('provider', '')) == name or any(provider_name(a.get('provider', '')) == name for a in item.get('provider_attempts', []))):
                y = item.get('yahoo_seconds') or {}
                for k in ('cookie', 'crumb', 'session', 'session_lock_wait'):
                    if k in y:
                        details.append(f'{k}: {fmt(y[k], "s")}')
        if not any(item.get('http_details') for item in items):
            details.append('DNS / TCP / TLS / TTFB / Download / HTTP Status / Response Size: N/A')
        if name == 'yfinance' and not any('session_lock_wait' in (item.get('yahoo_seconds') or {}) for _, item in sources):
            details.append('Oturum kilidi bekleme: N/A' if tr else 'Session Lock Wait: N/A')
        provider_rows.append((values, ' | '.join(details)))
    agent_rows = []
    for row in rows:
        runs = row.get('runs') or [row]
        perfs = [r.get('analyst_performance') or r.get('fundamentals_performance') or {} for r in runs]
        collection = sum(p['collection_seconds'] for p in perfs) if all('collection_seconds' in p for p in perfs) else None
        llm = row.get('llm_seconds')
        suffix = ' + ?' if row.get('usage_missing') else ''
        outcomes = [v for r in runs for v in r.get('data_outcomes', {}).values()]
        outcomes += [item.get('status') for p in perfs for item in p.get('sources', {}).values()]
        has_data = any(v in ('success', 'received', 'partial') for v in outcomes)
        missing_data = any(v in ('partial', 'empty', 'unavailable', 'error', 'timeout') for v in outcomes)
        quality = ('partial' if has_data and missing_data else 'success' if has_data else
                   'unavailable' if any(v in ('unavailable', 'error', 'timeout') for v in outcomes) else
                   'empty' if 'empty' in outcomes else 'skipped' if 'skipped' in outcomes else None)
        recovered = any((item.get('fallback') or any(v.get('fallback') for v in item.get('providers', {}).values()) or
                         ('fallback' not in item and not item.get('providers') and
                          any(a.get('fallback') and a.get('status') == 'completed' for a in item.get('provider_attempts', [])))) and
                        item.get('status') in ('success', 'received')
                        for p in perfs for item in p.get('sources', {}).values())
        if recovered and quality == 'success':
            quality = 'recovered'
        status = row.get('status', 'N/A')
        if tr:
            status = {'completed': 'tamamlandı', 'running': 'çalışıyor', 'error': 'hata'}.get(status, status)
        if quality:
            status += (' / veri: ' if tr else ' / data: ') + ({'partial': 'kısmi', 'success': 'başarılı', 'recovered': 'alternatif sağlayıcı', 'unavailable': 'başarısız', 'empty': 'veri yok', 'skipped': 'atlandı'}.get(quality, quality) if tr else quality)
        values = [row.get('agent', ''), fmt(collection, 's'), fmt(llm, 's'), fmt(row.get('duration_seconds'), 's'),
                  fmt(row.get('llm_calls')), fmt(row.get('tokens_in')) + suffix, fmt(row.get('tokens_out')) + suffix, row.get('status', 'N/A')]
        values[-1] = status
        details = []
        for p in perfs:
            for name, item in p.get('sources', {}).items():
                names = {provider_name(a['provider']) for a in item.get('provider_attempts', [])}
                names.update(provider_name(v['provider']) for v in item.get('providers', {}).values() if v.get('provider'))
                if item.get('provider'):
                    names.add(provider_name(item['provider']))
                source_status = item.get('status', 'N/A')
                if tr:
                    source_status = {'success': 'başarılı', 'partial': 'kısmi', 'empty': 'boş', 'unavailable': 'erişilemedi', 'error': 'hata', 'timeout': 'zaman aşımı', 'skipped': 'atlandı'}.get(source_status, source_status)
                desc = f'{name}: {fmt(item.get("duration_seconds"), "s")}; {source_status}; {"sağlayıcı" if tr else "provider"}: {", ".join(sorted(names)) or "N/A"}; HTTP: {fmt(item.get("http_requests"))}; cache: {fmt(item.get("cache_hit"))}/{fmt(item.get("cache_miss"))}'
                for key in ('retries', 'timeouts', 'fallback'):
                    if item.get(key):
                        label = {'retries': 'yeniden deneme', 'timeouts': 'zaman aşımı', 'fallback': 'alternatif sağlayıcı'}.get(key, key) if tr else key
                        desc += f'; {label}: {item[key]}'
                for failure in item.get('provider_failures', []):
                    desc += f'; {provider_name(failure.get("provider", "N/A"))}: {failure.get("reason", "N/A")}'
                details.append(desc)
                queries = item.get('queries', {})
                qualified = {name.rsplit(':', 1)[-1] for name in queries if ':' in name}
                for query, seconds in queries.items():
                    if query in qualified:
                        continue
                    details.append(f'{query}: {fmt(seconds, "s")}')
                if item.get('yahoo_calls'):
                    details.extend(f'{"Yahoo çağrısı" if tr else "Yahoo call"} {n}: {fmt(v, "s")}' for n, v in enumerate(item['yahoo_calls'], 1))
        for name, status in row.get('data_outcomes', {}).items():
            if status != 'received':
                details.append(f'{name}: {status}')
        for index, run in enumerate(runs, 1):
            run_status = run.get('status', 'N/A')
            if tr:
                run_status = {'completed': 'Tamamlandı', 'running': 'Çalışıyor', 'error': 'Başarısız'}.get(run_status, run_status)
            details.append(f'{"Çalıştırma" if tr else "Run"} {index} · LLM {fmt(run.get("llm_seconds"), "s")} · Input {fmt(run.get("tokens_in"))} · Output {fmt(run.get("tokens_out"))} · {run_status}')
            calls = run.get('llm_details', [])
            for number, call in enumerate(calls if len(calls) > 1 else [], 1):
                details.append(f'LLM {number}: {fmt(call.get("duration_seconds"), "s")}; {call.get("status", "N/A")}; tokens {fmt(call.get("tokens_in"))}/{fmt(call.get("tokens_out"))}')
        agent_rows.append((values, ' | '.join(details)))
    identity = (meta.get('sources') or {}).get('identity', {})
    pre_rows = []
    operations = ([('Graph başlatma', 'initialization_seconds'), ('Enstrüman kimliği / şirket profili', 'identity_seconds'), ('Başlangıç durumunun oluşturulması', 'state_seconds')] if tr else [('Graph initialization', 'initialization_seconds'), ('Instrument identity / company profile', 'identity_seconds'), ('Initial state creation', 'state_seconds')])
    for name, key in operations:
        item = identity if key == 'identity_seconds' else {}
        pre_rows.append(([name, fmt(meta.get(key), 's'), fmt(item.get('http_requests')), f'{fmt(item.get("cache_hit"))}/{fmt(item.get("cache_miss"))}' if item else 'N/A', item.get('status', 'completed' if meta.get(key) is not None else 'N/A')], ''))
    values = _summary(rows, meta, sources)

    def display(key):
        return fmt(values[key]) + (' + ?' if key in values['partial_fields'] else '')

    summary = [
        ('Toplam süre' if tr else 'Total', fmt(values['total_seconds'], 's')),
        ('Pre-analysis', fmt(values['pre_analysis_seconds'], 's')),
        ('Paralel analiz' if tr else 'Parallel analysis', fmt(values['parallel_seconds'], 's')),
        ('LLM', display('llm_calls')),
        ('Input token' if tr else 'Input tokens', display('input_tokens')),
        ('Output token' if tr else 'Output tokens', display('output_tokens')),
        ('HTTP', display('http_requests')), ('Retry', display('retries')),
        ('Timeout', display('timeouts')), ('Fallback', display('fallbacks')),
    ]
    heads = ([['İşlem', 'Süre', 'HTTP', 'Cache Hit/Miss', 'Durum'], ['Agent', 'Veri (sn)', 'LLM (sn)', 'Toplam (sn)', 'Çağrı', 'Input', 'Output', 'Durum'], ['Provider', 'HTTP', 'Ort. (sn)', 'Maks. (sn)', 'Retry', 'Timeout', 'Fallback', 'Cache']] if tr else
             [['Operation', 'Duration', 'HTTP', 'Cache Hit/Miss', 'Status'], ['Agent', 'Data (s)', 'LLM (s)', 'Total (s)', 'Calls', 'Input', 'Output', 'Status'], ['Provider', 'HTTP', 'Avg. (s)', 'Max. (s)', 'Retry', 'Timeout', 'Fallback', 'Cache']])
    totals = (values['llm_calls'], display('input_tokens'), display('output_tokens'))
    return labels, summary, heads, [pre_rows, agent_rows, provider_rows], totals


def render_markdown(rows, meta, language):
    labels, summary, heads, tables, totals = model(rows, meta, language)
    out = ['### 5.1. ' + labels[0], '', ' · '.join(f'**{k}:** {v}' for k, v in summary)]
    for index in range(3):
        out += ['', f'### 5.{index + 2}. {labels[index + 1]}', '', '| ' + ' | '.join(heads[index]) + ' |', '| ' + ' | '.join('---' for _ in heads[index]) + ' |']
        for vals, _ in tables[index]:
            out.append('| ' + ' | '.join(str(x).replace('|', '\\|').replace('\n', ' ') for x in vals) + ' |')
        if index == 1:
            out += ['', f'LLM: {totals[0]} · Input: {totals[1]} · Output: {totals[2]}']
        for vals, detail in tables[index]:
            if detail:
                out += ['', f'**{vals[0]}:** {detail}']
    return '\n'.join(out)


def render_html(rows, meta, language):
    labels, summary, heads, tables, totals = model(rows, meta, language)
    def e(value):
        return escape(str(value))
    out = [f'<h3>5.1. {e(labels[0])}</h3><div class="stats-cards">']
    out += [f'<div><small>{e(k)}</small><strong>{e(v)}</strong></div>' for k, v in summary]
    out.append('</div><div class="gantt" aria-label="Agent timeline">')
    timeline = _timeline(rows, meta)
    end = max([meta.get('total_seconds') or 0] + [item['end_seconds'] for item in timeline])
    for item in timeline if end else []:
        start, stop = item['start_seconds'], item['end_seconds']
        label = e(item['label'])
        duration = '' if item['id'] == 'pre_analysis' else f' · {stop-start:.2f}s'
        out.append(f'<div class="gantt-row"><span>{label} {start:.2f}–{stop:.2f}s{duration}</span>'
                   f'<div><i style="margin-left:{100*start/end:.2f}%;width:{100*(stop-start)/end:.2f}%"></i></div></div>')
    if not end:
        out.append('N/A')
    out.append('</div>')
    for index in range(3):
        out.append(f'<h3>5.{index + 2}. {e(labels[index + 1])}</h3><div class="table stats-table"><table class="stats-table-{index}"><thead><tr>')
        out.extend(f'<th>{e(h)}</th>' for h in heads[index])
        out.append('</tr></thead><tbody>')
        for row_index, (vals, detail) in enumerate(tables[index]):
            out.append('<tr class="stats-main">')
            for n, val in enumerate(vals):
                if n == 0 and detail:
                    control = f'stats-{index}-{row_index}'
                    out.append(f'<td><input class="stats-toggle" type="checkbox" id="{control}"><label for="{control}">{e(val)}</label></td>')
                elif index == 1 and n == len(vals) - 1:
                    parts = str(val).split(' / ', 1)
                    tags = []
                    for part in parts:
                        key = part.lower()
                        tone = ('recovered' if 'alternatif' in key or 'recovered' in key else 'partial' if 'kısmi' in key or 'partial' in key or 'veri yok' in key or 'empty' in key else 'failed' if 'hata' in key or 'error' in key or 'başarısız' in key or 'unavailable' in key else 'skipped' if 'atlandı' in key or 'skipped' in key else 'success')
                        tags.append(f'<span class="stats-status {tone}">{e(part)}</span>')
                    out.append(f'<td>{" ".join(tags)}</td>')
                else:
                    out.append(f'<td>{e(val)}</td>')
            out.append('</tr>')
            if detail:
                lines = ''.join(f'<li>{e(line)}</li>' for line in detail.split(' | ') if line)
                out.append(f'<tr class="stats-detail"><td colspan="{len(vals)}"><ul>{lines}</ul></td></tr>')
        out.append('</tbody></table></div>')
        if index == 1:
            out.append(f'<p>LLM: {totals[0]} · Input: {e(totals[1])} · Output: {e(totals[2])}</p>')
    return ''.join(out)
