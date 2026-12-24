"""Freeze the market calendar at analysis start across concurrent graph tasks."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

ISTANBUL = ZoneInfo("Europe/Istanbul")
_NY = ZoneInfo("America/New_York")
_started: ContextVar[datetime | None] = ContextVar("analysis_started", default=None)
_requested: ContextVar[date | None] = ContextVar("requested_day", default=None)
_asset = ContextVar("analysis_asset", default="stock")


def market_day(at: datetime, asset: str = "stock") -> date:
    return at.astimezone(UTC if asset == "crypto" else _NY).date()


def application_day(at: datetime | None = None) -> date:
    """Public API and CLI calendar, frozen during an analysis."""
    return (at or _started.get() or datetime.now(UTC)).astimezone(ISTANBUL).date()


def analysis_market_day(requested: date, at: datetime, asset: str = "stock") -> date:
    """Historical dates are explicit. Only today's request follows the market clock."""
    return market_day(at, asset) if requested == application_day(at) else requested


def historical_request() -> bool:
    """Yesterday in Istanbul may still be today in New York."""
    requested = _requested.get()
    return requested is not None and requested < application_day()


def today() -> date:
    return market_day(_started.get() or datetime.now(UTC), _asset.get())


@contextmanager
def market_clock(asset: str, started: datetime | None = None, *, requested: date | None = None):
    token = _started.set(started or _started.get() or datetime.now(UTC))
    day = _requested.set(requested or _requested.get())
    kind = _asset.set(asset)
    try:
        yield
    finally:
        _asset.reset(kind)
        _requested.reset(day)
        _started.reset(token)
