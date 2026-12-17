"""Observe only the calling thread during a Yahoo operation, without replacing its session."""
import sys
from contextlib import contextmanager
from time import monotonic

from finbotagents.analyst_metrics import response_details

# Nested functions may reuse a cookie. Only time a cookie/crumb download if
# the transport actually runs. Session time also includes waiting on the lock.
_PHASES = {
    "_get_cookie_basic": "cookie", "_get_cookie_csrf": "cookie",
    "_get_crumb_basic": "crumb", "_get_crumb_csrf": "crumb",
}
_TRANSPORTS = {"curl_cffi.requests.session", "requests.sessions"}


@contextmanager
def observe_yahoo(item):
    if item is None:
        yield
        return
    started = monotonic()
    calls = item.setdefault("yahoo_calls", [])
    if sys.getprofile() is not None:
        # Never displace an application profiler or record unobserved requests as zero.
        item["unmeasured_http"] = True
        try:
            yield
        finally:
            calls.append(monotonic() - started)
        return

    before = item.get("http_requests", 0)
    phases = ["data"]
    active = {}
    curl_details = {}
    lock_started = {}
    timings = item.setdefault("yahoo_seconds", {})

    def observe(frame, event, arg):
        if frame.f_code.co_name == '_get_cookie_and_crumb' and frame.f_globals.get('__name__') == 'yfinance.data' and event in ('c_call', 'c_return', 'c_exception'):
            owner = frame.f_locals.get('self')
            if getattr(arg, '__self__', None) is getattr(owner, '_cookie_lock', None) and getattr(arg, '__name__', '') in ('__enter__', 'acquire'):
                if event == 'c_call':
                    lock_started[id(frame)] = monotonic()
                elif (begin := lock_started.pop(id(frame), None)) is not None:
                    timings['session_lock_wait'] = timings.get('session_lock_wait', 0.0) + monotonic() - begin
            return
        if event not in ("call", "return"):
            return
        name = frame.f_code.co_name
        module = frame.f_globals.get("__name__")
        if event == 'return' and name == '_parse_response' and module == 'curl_cffi.requests.session' and arg is not None:
            # libcurl exposes timings before the handle is returned to its pool.
            try:
                from curl_cffi import CurlInfo
                handle = frame.f_locals['c']
                dns = float(handle.getinfo(CurlInfo.NAMELOOKUP_TIME))
                connect = float(handle.getinfo(CurlInfo.CONNECT_TIME))
                tls = float(handle.getinfo(CurlInfo.APPCONNECT_TIME))
                first = float(handle.getinfo(CurlInfo.STARTTRANSFER_TIME))
                total = float(handle.getinfo(CurlInfo.TOTAL_TIME))
                curl_details[id(arg)] = {'dns_seconds': dns, 'tcp_seconds': max(0., connect - dns),
                    'tls_seconds': max(0., tls - connect) if tls else None,
                    'ttfb_seconds': first, 'download_seconds': max(0., total - first),
                    'connection_reused': handle.getinfo(CurlInfo.NUM_CONNECTS) == 0,
                    'response_size_bytes': int(handle.getinfo(CurlInfo.SIZE_DOWNLOAD_T))}
            except Exception:
                pass
            return
        if name not in _PHASES and name not in ("request", "_get_cookie_and_crumb"):
            return
        if module == "yfinance.data" and name in _PHASES:
            if event == "call":
                phases.append(_PHASES[name])
            elif len(phases) > 1:
                phases.pop()
            return
        if module == "yfinance.data" and name == "_get_cookie_and_crumb":
            phase = "session"
        elif module in _TRANSPORTS and name == "request":
            phase = phases[-1]
            if event == "call":
                item["http_requests"] = item.get("http_requests", 0) + 1
        else:
            return
        if event == "call":
            active[id(frame)] = monotonic()
        elif (begin := active.pop(id(frame), None)) is not None:
            duration = monotonic() - begin
            timings[phase] = timings.get(phase, 0.0) + duration
            if module in _TRANSPORTS and name == "request":
                item.setdefault("http_durations", []).append(duration)
                detail = response_details(arg, duration)
                if module != 'requests.sessions':
                    detail.pop('ttfb_seconds', None)
                    detail.update(curl_details.pop(id(arg), {}))
                item.setdefault("http_details", []).append(detail)

    try:
        sys.setprofile(observe)
    except (PermissionError, RuntimeError):
        item["unmeasured_http"] = True
    try:
        yield
    finally:
        if sys.getprofile() is observe:
            sys.setprofile(None)
        if item.get("http_requests", 0) == before:
            # The transport may be opaque or the result served internally.
            item["unmeasured_http"] = True
        calls.append(monotonic() - started)
