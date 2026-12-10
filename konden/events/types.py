"""Observable source events and the delivery boundary."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

EVENT_FACT = "event.received"
SOURCE = "events"


@dataclass(frozen=True, slots=True)
class ExternalEvent:
    source: str
    source_key: str
    event_id: str
    kind: str
    occurred_at: datetime
    fields: dict
    payload: dict


class TargetDeleted(Exception):
    """The destination no longer exists."""


class DeliveryUnavailable(Exception):
    """The transport cannot currently confirm delivery; retry the same identity."""


class SourceUnavailable(Exception):
    def __init__(self, kind: str, message: str, *, retry: bool):
        super().__init__(message)
        self.kind, self.retry = kind, retry
