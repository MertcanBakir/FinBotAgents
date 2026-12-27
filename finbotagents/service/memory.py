"""Bind a live analysis to the authenticated owner and its market cutoff."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from finbotagents.memory.central import Context, LiveReport


class LiveMemory(Protocol):
    report: LiveReport | None

    def read_live(self, state, *, user_id: UUID, as_of: datetime, max_chars: int) -> Context: ...


@dataclass(frozen=True)
class BoundMemory:
    repository: LiveMemory
    user_id: UUID
    ticker: str
    as_of: datetime
    max_chars: int
