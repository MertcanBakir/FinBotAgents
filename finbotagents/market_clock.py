"""Freeze the market calendar at analysis start across concurrent graph tasks."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

_NY = ZoneInfo("America/New_York")
_started: ContextVar[datetime | None] = ContextVar("analysis_started", default=None)
_asset = ContextVar("analysis_asset", default="stock")


def market_day(at: datetime, asset: str = "stock") -> date:
    return at.astimezone(UTC if asset == "crypto" else _NY).date()


def today() -> date:
    return market_day(_started.get() or datetime.now(UTC), _asset.get())


@contextmanager
def market_clock(asset: str, started: datetime | None = None):
    token = _started.set(started or _started.get() or datetime.now(UTC))
    kind = _asset.set(asset)
    try:
        yield
    finally:
        _asset.reset(kind)
        _started.reset(token)
