"""Request policy and measurements scoped to a fundamentals collection task."""
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import time
from threading import Lock

import requests

runtime = ContextVar("fundamentals_runtime", default=None)
RETRY_STATUS = {429, 500, 502, 503, 504}
_sec_lock = Lock()
_sec_next_request = 0.0


def sec_rate_limit():
    global _sec_next_request
    with _sec_lock:
        delay = _sec_next_request - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        _sec_next_request = time.monotonic() + 0.11


def retry_after(response):
    value = response.headers.get("Retry-After") if response is not None else None
    if not value:
        return 0
    try:
        return max(0, float(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def remaining_timeout():
    stats = runtime.get()
    if stats is None or "deadline" not in stats:
        return 10
    remaining = stats["deadline"] - time.monotonic()
    if remaining <= 0:
        raise requests.Timeout("Fundamentals task deadline exceeded")
    return min(10, remaining)


def request_with_retry(fn):
    """Retry transient transport errors only, with a bounded retry sleep budget."""
    stats = runtime.get()
    if stats is None:
        return fn()
    for attempt in range(4):
        response = None
        error = None
        try:
            remaining_timeout()
            response = fn()
            if response.status_code not in RETRY_STATUS:
                return response
        except (requests.Timeout, requests.ConnectionError) as exc:
            error = exc
            if isinstance(exc, requests.Timeout):
                stats["timeouts"] += 1
        if attempt == 3:
            if response is not None:
                return response
            raise error
        delay = max(2 ** (attempt + 1), retry_after(response))
        if delay > stats.get("retry_budget", 14.0) or ("deadline" in stats and delay >= stats["deadline"] - time.monotonic()):
            if response is not None:
                return response
            raise error
        stats["retry_budget"] = stats.get("retry_budget", 14.0) - delay
        stats["retries"] += 1
        time.sleep(delay)
