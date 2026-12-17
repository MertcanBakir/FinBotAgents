"""Run-local analyst timings. Never store request arguments, URLs or responses."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock
from time import monotonic
from types import SimpleNamespace

_run = ContextVar("analyst_run_metrics", default=None)
_source = ContextVar("analyst_source_metrics", default=None)


@contextmanager
def standalone_measurements(report):
    """Collect source measurements outside an analyst, without request payloads."""
    token = _run.set((report, Lock()))
    try:
        yield
    finally:
        _run.reset(token)


def measured_analyst(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        from finbotagents.agent_stats import record_analyst_performance

        report = {"collection_seconds": 0.0, "llm_seconds": 0.0, "sources": {}}
        token = _run.set((report, Lock()))
        try:
            return fn(*args, **kwargs)
        finally:
            _run.reset(token)
            record_analyst_performance(report)
    return wrapped


def timed_call(field, fn, *args, **kwargs):
    run = _run.get()
    if run is None:
        return fn(*args, **kwargs)
    start = monotonic()
    try:
        return fn(*args, **kwargs)
    finally:
        run[0][field] += monotonic() - start


def increment(key):
    item = _source.get()
    if item is not None:
        item[key] += 1


def current_source():
    return _source.get()


def _status(result):
    if result is None:
        return "empty"
    if isinstance(result, str):
        text = result.lower().strip()
        if text.startswith("skipped:") or "transactions are withheld" in text:
            return "skipped"
        if text.startswith(("data_unavailable:", "data could not be retrieved", "<stocktwits unavailable",
                            "<yahoo finance news unavailable")):
            return "unavailable"
        if not text or text.startswith(("no ", "no_data_available:")):
            return "empty"
        if "partial coverage" in text:
            return "partial"
    if isinstance(result, dict):
        if result.get("reason") or result.get("unavailable"):
            return "unavailable"
        if "observations" in result and not result["observations"]:
            return "empty"
    return "success"


def measure_source(name, fn, *args, **kwargs):
    run = _run.get()
    if run is None:
        return fn(*args, **kwargs)
    report, lock = run
    if name == "vendor_router":
        name = args[0] if args else kwargs["method"]
        if name == "get_macro_observations":
            indicator = args[1] if len(args) > 1 else kwargs.get("indicator")
            if indicator:
                name += f".{indicator}"
    item = {"retries": 0, "timeouts": 0, "http_requests": 0, "cache_hit": 0, "cache_miss": 0,
            "queries": {}, "status": "error"}
    if name == "stocktwits":
        item.update(provider="stocktwits", fallback=False)
    token = _source.set(item)
    start = monotonic()
    try:
        result = fn(*args, **kwargs)
        item["status"] = _status(result)
        if name == "market_price_history" and getattr(result, "source", None):
            item.update(provider=result.source, fallback=result.source == "tiingo")
        return result
    finally:
        _source.reset(token)
        item["duration_seconds"] = monotonic() - start
        if item.pop("unmeasured_http", False):
            item.pop("http_requests", None)
        if item["timeouts"] and item["status"] in ("error", "unavailable"):
            item["status"] = "timeout"
        with lock:
            sources = report["sources"]
            key = name
            index = 1
            while key in sources:
                index += 1
                key = f"{name} #{index}"
            sources[key] = item


@contextmanager
def provider_attempt(provider, fallback):
    from finbotagents.dataflows.fundamentals_runtime import runtime
    item = runtime.get() or _source.get()
    if item is None:
        yield
        return
    start = monotonic()
    if item is _source.get():
        item.update(provider=provider, fallback=fallback)
    before = {key: item.get(key, 0) for key in ('http_requests', 'retries', 'timeouts', 'cache_hit', 'cache_miss')}
    duration_offset = len(item.get('http_durations', ()))
    detail_offset = len(item.get('http_details', ()))
    failed = False
    try:
        yield
    except Exception as exc:
        failed = True
        item.setdefault("provider_failures", []).append(
            {"method": "request", "provider": provider, "reason": type(exc).__name__})
        raise
    finally:
        item.setdefault("queries", {})[provider] = monotonic() - start
        attempt = {'provider': provider, 'fallback': fallback, 'status': 'error' if failed else 'completed'}
        attempt.update({key: item.get(key, 0) - value for key, value in before.items()})
        if item.get('unmeasured_http'):
            attempt.pop('http_requests', None)
        attempt['http_durations'] = list(item.get('http_durations', ())[duration_offset:])
        attempt['http_details'] = list(item.get('http_details', ())[detail_offset:])
        item.setdefault('provider_attempts', []).append(attempt)


def call_provider(provider, fallback, fn, *args, **kwargs):
    with provider_attempt(provider, fallback):
        return fn(*args, **kwargs)


@contextmanager
def http_attempt(item=None, *, count=True):
    """Count one outgoing request before the vendor normalizes exceptions."""
    item = item if item is not None else _source.get()
    if item is not None and count:
        item['http_requests'] = item.get('http_requests', 0) + 1
    started = monotonic()
    observation = SimpleNamespace(response=None)
    try:
        yield observation
    except Exception as exc:
        if (isinstance(getattr(exc, "reason", exc), TimeoutError) or "Timeout" in type(exc).__name__) and item is not None and item is _source.get():
            item['timeouts'] += 1
        raise
    finally:
        if item is not None:
            duration = monotonic() - started
            item.setdefault("http_durations", []).append(duration)
            item.setdefault("http_details", []).append(response_details(observation.response, duration))


def response_details(response, duration):
    """Keep only transport measurements; never record headers, URLs or bodies."""
    detail = {'duration_seconds': duration}
    if response is None:
        return detail
    status = getattr(response, 'status_code', None)
    if type(status) is int:
        detail['status'] = status
    elapsed = getattr(response, 'elapsed', None)
    if hasattr(elapsed, 'total_seconds'):
        seconds = elapsed.total_seconds()
        if type(seconds) in (int, float) and seconds >= 0:
            detail['ttfb_seconds'] = seconds
    elif type(elapsed) in (int, float) and elapsed >= 0:
        detail['ttfb_seconds'] = elapsed
    try:
        length = response.headers.get('Content-Length')
        if length is not None and str(length).isdigit():
            detail['response_size_bytes'] = int(length)
    except (AttributeError, TypeError, ValueError):
        pass
    return detail
