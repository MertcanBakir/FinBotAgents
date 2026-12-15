"""Deduplicate exact news records while preserving distinct reporting."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def canonical_news_url(value):
    """Normalize known tracking fields without accepting unsafe URLs."""
    if not isinstance(value, str):
        return None
    try:
        url = urlsplit(value)
        if url.scheme.lower() not in ('http', 'https') or not url.netloc or url.username or url.password:
            return None
        query = [(key, val) for key, val in parse_qsl(url.query, keep_blank_values=True)
                 if not key.lower().startswith('utm_')
                 and key.lower() not in {'guccounter', 'guce_referrer', 'guce_referrer_sig'}]
        return urlunsplit((url.scheme.lower(), url.netloc.lower(), url.path.rstrip('/'), urlencode(query), ''))
    except ValueError:
        return None


def deduplicate_news_records(groups):
    """Merge connected exact matches independently of record order.

    URL and publisher/title/day are equivalent keys only within the same
    publication day and revision. Connected components preserve every key,
    including aliases belonging to records that are themselves duplicates.
    """
    import json

    entries = []
    group_order = {group: index for index, group in enumerate(groups)}
    output = {group: None if records is None else [] for group, records in groups.items()}
    counts = {group: 0 for group, records in groups.items() if records is not None}
    for group, records in groups.items():
        for original in records or []:
            record = dict(original)
            url = canonical_news_url(record.get('source_url'))
            if not url:
                record['source_url'] = None
            entries.append((group, record, url))

    parent = list(range(len(entries)))

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left, right):
        parent[root(left)] = root(right)

    seen = {}
    for index, (_, record, url) in enumerate(entries):
        day = (record.get('published_at') or '')[:10]
        revision = record.get('updated_at')
        title = ' '.join((record.get('headline') or '').casefold().split())
        publisher = ' '.join((record.get('publisher') or '').casefold().split())
        keys = []
        if url:
            keys.append(('url', day, revision, url))
        if title and publisher and day:
            keys.append(('title', day, revision, publisher, title))
        for key in keys:
            if key in seen:
                union(index, seen[key])
            else:
                seen[key] = index

    components = {}
    for index in range(len(entries)):
        components.setdefault(root(index), []).append(entries[index])

    def order_key(entry):
        group, record, _ = entry
        return group_order[group], json.dumps(record, sort_keys=True, ensure_ascii=False, default=str)

    for members in sorted(components.values(), key=lambda part: min(order_key(item) for item in part)):
        members.sort(key=order_key)
        owner, first, _ = members[0]
        combined = dict(first)
        combined['source_groups'] = sorted({item[0] for item in members}, key=group_order.get)
        for group, record, _ in members[1:]:
            counts[group] += 1
            alternate = record.get('headline')
            if alternate and alternate != combined.get('headline'):
                titles = combined.setdefault('alternate_headlines', [])
                if alternate not in titles:
                    titles.append(alternate)
            for field in ('summary', 'publisher', 'source_url'):
                if not combined.get(field) and record.get(field):
                    combined[field] = record[field]
            summary = record.get('summary')
            if summary and summary != combined.get('summary'):
                extras = combined.setdefault('additional_summaries', [])
                if summary not in extras:
                    extras.append(summary)
            url = record.get('source_url')
            if url and canonical_news_url(url) != canonical_news_url(combined.get('source_url')):
                urls = combined.setdefault('alternate_source_urls', [])
                if url not in urls:
                    urls.append(url)
        output[owner].append(combined)
    return output, counts
