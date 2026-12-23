"""Observable source events and the delivery boundary."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
import re

EVENT_FACT = "event.received"
SOURCE = "events"
BUILTIN_SOURCES = frozenset({"mail", "github"})
# From least to most direct. The subscription decides, never the source.
NORMAL, URGENT, AS_USER = DELIVERIES = ("normal", "urgent", "user")

_SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
_ALLOWED_ENVELOPE_KEYS = frozenset({
    "source", "source_key", "event_id", "kind", "occurred_at", "group_key", "fields", "payload",
})
_FORBIDDEN_FIELDS = frozenset({"target", "urgent", "urgency", "preempt", "delivery_target", "session_id"})
MAX_EVENT_FIELDS = 32


@dataclass(frozen=True, slots=True)
class ExternalEvent:
    source: str
    source_key: str
    event_id: str
    kind: str
    occurred_at: datetime
    fields: dict
    payload: dict
    group_key: str | None = None


def parse_external_event(raw: object) -> ExternalEvent:
    """Validate an untrusted external event envelope strictly at the ingress boundary.

    External adapters may report only objective facts; they may never specify a
    target session, urgency level, or preemption instruction.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("外部事件必须是 JSON 对象。")
    extra = set(raw) - _ALLOWED_ENVELOPE_KEYS
    if extra:
        bad = ", ".join(sorted(extra))
        raise ValueError(f"外部事件包含不允许的字段：{bad}")
    for key in ("source", "source_key", "event_id", "kind", "occurred_at"):
        value = raw.get(key)
        if type(value) is not str or not value.strip():
            raise ValueError(f"外部事件缺少有效的 {key}。")
    source = raw["source"].strip().lower()
    if not _SOURCE_NAME.fullmatch(source):
        raise ValueError("source 格式无效，须为小写字母开头的短标识。")
    source_key = raw["source_key"].strip()
    prefix = f"{source}:"
    if not source_key.startswith(prefix) or not source_key[len(prefix):] or "*" in source_key:
        raise ValueError(f"source_key 必须以 '{prefix}' 开头且包含非空具体标识，不能含通配符。")
    event_id = raw["event_id"].strip()
    kind = raw["kind"].strip()
    try:
        occurred = datetime.fromisoformat(raw["occurred_at"])
    except ValueError as error:
        raise ValueError("occurred_at 必须是带时区的 ISO 8601 时间。") from error
    if occurred.tzinfo is None:
        raise ValueError("occurred_at 必须包含时区。")
    group_key = raw.get("group_key")
    if group_key is not None and (type(group_key) is not str or not group_key.strip() or len(group_key) > 256):
        raise ValueError("group_key 必须是非空字符串且不超过 256 字符。")
    fields = raw.get("fields", {})
    if not isinstance(fields, Mapping) or len(fields) > MAX_EVENT_FIELDS:
        raise ValueError("fields 必须是扁平映射对象。")
    clean_fields: dict[str, object] = {}
    for key, value in fields.items():
        if type(key) is not str or not key or key in _FORBIDDEN_FIELDS:
            raise ValueError(f"fields 包含无效键：{key}")
        if value is not None and type(value) not in (str, int, float, bool):
            raise ValueError(f"fields.{key} 只允许标量值。")
        clean_fields[key] = value
    payload = raw.get("payload", {})
    if not isinstance(payload, Mapping):
        raise ValueError("payload 必须是对象。")
    return ExternalEvent(
        source=source,
        source_key=source_key,
        event_id=event_id,
        kind=kind,
        occurred_at=occurred.astimezone(UTC),
        fields=clean_fields,
        payload=dict(payload),
        group_key=group_key.strip() if isinstance(group_key, str) else None,
    )


@dataclass(frozen=True, slots=True)
class PollResult:
    events: tuple[ExternalEvent, ...]
    cursor: dict


class TargetDeleted(Exception):
    """The destination no longer exists."""


class DeliveryUnavailable(Exception):
    """The transport cannot currently confirm delivery; retry the same identity."""


class SourceUnavailable(Exception):
    def __init__(self, kind: str, message: str, *, retry: bool, retry_after: float | None = None):
        super().__init__(message)
        self.kind, self.retry = kind, retry
        self.retry_after = retry_after
