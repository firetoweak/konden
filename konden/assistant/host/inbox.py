"""Host-side deferred inbox and main-session quiet-window wake gate.

External facts remain searchable independently of their notification.
- Before release, a deferred normal delivery is owned solely by PendingInboxStore.
- On release, a batch is atomically sealed with a stable batch_id, committed to the
  target Session Journal via DeliveryIdentity, and then marked delivered.
- Urgent deliveries, human inputs, and passive facts bypass this store completely.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from konden.runtime import DeliveryConflictError, utc_now

MAIN_SESSION_ID = "main"
INBOX_BATCH_FACT = "inbox.batch"
INBOX_SOURCE = "inbox"
DEFAULT_QUIET_WINDOW_SECONDS = 180.0
MAX_QUIET_WAIT = timedelta(minutes=10)
DEFAULT_TYPING_LEASE_SECONDS = 10.0
DEFAULT_WEB_ACTIVE_SECONDS = 15.0
MAX_INLINE_ITEMS_PER_SOURCE = 8


def _now_iso() -> str:
    return utc_now().isoformat()


def _encode(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _quiet_window_from_env() -> float:
    raw = os.environ.get("KONDEN_QUIET_WINDOW_SECONDS")
    if raw is None:
        return DEFAULT_QUIET_WINDOW_SECONDS
    value = float(raw)
    if not math.isfinite(value) or value < 0:
        raise ValueError("KONDEN_QUIET_WINDOW_SECONDS must be finite and non-negative")
    return value


@dataclass(frozen=True, slots=True)
class InboxItem:
    delivery_id: str
    target_session_id: str
    source: str
    fact_type: str
    data: dict
    causation_id: str | None
    artifact_refs: tuple[str, ...]
    summary: str
    deadline_at: datetime | None
    status: str
    batch_id: str | None
    created_at: datetime

    def for_web(self) -> dict[str, object]:
        return {
            "id": self.delivery_id,
            "source": self.source,
            "fact_type": self.fact_type,
            "summary": self.summary,
            "created_at": self.created_at.isoformat(),
            "deadline_at": None if self.deadline_at is None else self.deadline_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class SealedBatch:
    batch_id: str
    target_session_id: str
    items: tuple[InboxItem, ...]


def summarize_delivery(fact_type: str, source: str, data: dict) -> str:
    if fact_type == "session.message":
        sender = str(data.get("sender", source))
        text = str(data.get("text", "")).strip().replace("\n", " ")
        return f"助手 {sender}：{text[:120]}" if text else f"助手 {sender} 发来消息"
    if fact_type == "event.received":
        fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
        title = fields.get("subject") or fields.get("title") or fields.get("text") or data.get("kind", "")
        origin = fields.get("sender") or fields.get("repo") or data.get("source", source)
        parts = [str(part).strip().replace("\n", " ")[:100] for part in (origin, title) if part]
        return " · ".join(parts) or f"外部事件（{data.get('source', source)}）"
    if fact_type == "automation.routine_due":
        name = str(data.get("name", "")).strip()
        return f"例行任务：{name}" if name else "例行任务到点"
    return f"{source} · {fact_type}"


class PendingInboxStore:
    """Durable store for deferred normal deliveries awaiting release to a Journal."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError(f"unsupported inbox schema version: {version}")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS inbox_items (
                    delivery_id TEXT PRIMARY KEY,
                    target_session_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    fact_type TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    causation_id TEXT,
                    artifact_refs_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    deadline_at TEXT,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'sealed', 'delivered', 'dismissed')),
                    batch_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_inbox_target_status "
                "ON inbox_items (target_session_id, status, created_at)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS idx_inbox_batch ON inbox_items (batch_id, created_at)")
            db.execute("PRAGMA user_version = 1")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def enqueue(
        self,
        *,
        delivery_id: str,
        target_session_id: str,
        source: str,
        fact_type: str,
        data: dict,
        causation_id: str | None = None,
        artifact_refs: tuple[str, ...] = (),
        summary: str | None = None,
        deadline_at: datetime | None = None,
    ) -> bool:
        if deadline_at is not None and deadline_at.tzinfo is not UTC:
            raise ValueError("deadline_at must use UTC")
        encoded_data = _encode(data)
        encoded_refs = _encode(list(artifact_refs))
        deadline_iso = None if deadline_at is None else deadline_at.isoformat()
        text_summary = (summary or summarize_delivery(fact_type, source, data))[:240]
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT target_session_id, source, fact_type, data_json, causation_id, artifact_refs_json "
                "FROM inbox_items WHERE delivery_id = ?",
                (delivery_id,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["target_session_id"] != target_session_id
                    or existing["source"] != source
                    or existing["fact_type"] != fact_type
                    or existing["data_json"] != encoded_data
                    or existing["causation_id"] != causation_id
                    or existing["artifact_refs_json"] != encoded_refs
                ):
                    raise DeliveryConflictError(f"inbox delivery conflict: {delivery_id}")
                return False
            db.execute(
                """
                INSERT INTO inbox_items (
                    delivery_id, target_session_id, source, fact_type, data_json,
                    causation_id, artifact_refs_json, summary, deadline_at,
                    status, batch_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
                """,
                (
                    delivery_id, target_session_id, source, fact_type, encoded_data,
                    causation_id, encoded_refs, text_summary, deadline_iso, now, now,
                ),
            )
            return True

    def list_pending(self, target_session_id: str = MAIN_SESSION_ID) -> list[InboxItem]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM inbox_items WHERE target_session_id = ? "
                "AND status IN ('pending', 'sealed') ORDER BY created_at, rowid",
                (target_session_id,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def has_delivery(self, delivery_id: str, *, source: str | None = None) -> bool:
        with closing(self._connect()) as db:
            if source is None:
                row = db.execute(
                    "SELECT 1 FROM inbox_items WHERE delivery_id = ? LIMIT 1",
                    (delivery_id,),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT 1 FROM inbox_items WHERE delivery_id = ? AND source = ? LIMIT 1",
                    (delivery_id, source),
                ).fetchone()
        return row is not None

    def pending_forks(self) -> list[str]:
        with closing(self._connect()) as db:
            return [row[0] for row in db.execute(
                "SELECT DISTINCT target_session_id FROM inbox_items "
                "WHERE target_session_id != ? AND status IN ('pending','sealed')", (MAIN_SESSION_ID,),
            )]

    def has_pending(self, target_session_id: str = MAIN_SESSION_ID) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT 1 FROM inbox_items WHERE target_session_id = ? "
                "AND status IN ('pending', 'sealed') LIMIT 1",
                (target_session_id,),
            ).fetchone()
        return row is not None

    def next_deadline(self, target_session_id: str = MAIN_SESSION_ID) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT MIN(deadline_at) FROM inbox_items WHERE target_session_id = ? "
                "AND status = 'pending' AND deadline_at IS NOT NULL",
                (target_session_id,),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return datetime.fromisoformat(row[0])

    def dismiss(self, delivery_id: str) -> bool:
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "UPDATE inbox_items SET status = 'dismissed', updated_at = ? "
                "WHERE delivery_id = ? AND target_session_id = ? AND status = 'pending'",
                (now, delivery_id, MAIN_SESSION_ID),
            )
            return cursor.rowcount == 1

    def seal_batch(
        self,
        target_session_id: str,
        *,
        delivery_ids: tuple[str, ...] | None = None,
        due_before: datetime | None = None,
    ) -> SealedBatch | None:
        """Freeze a deterministic batch_id before writing to the target Journal.

        If a previously sealed batch was interrupted before confirmation, always
        return that exact batch first so recovery replays the original identity.
        """
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            sealed_row = db.execute(
                "SELECT batch_id FROM inbox_items WHERE target_session_id = ? "
                "AND status = 'sealed' ORDER BY rowid LIMIT 1",
                (target_session_id,),
            ).fetchone()
            if sealed_row is not None:
                batch_id = sealed_row["batch_id"]
                rows = db.execute(
                    "SELECT * FROM inbox_items WHERE batch_id = ? ORDER BY created_at, rowid",
                    (batch_id,),
                ).fetchall()
                return SealedBatch(batch_id, target_session_id, tuple(self._from_row(r) for r in rows))

            sql = "SELECT * FROM inbox_items WHERE target_session_id = ? AND status = 'pending'"
            params: list[object] = [target_session_id]
            if delivery_ids is not None:
                if not delivery_ids:
                    return None
                placeholders = ",".join("?" for _ in delivery_ids)
                sql += f" AND delivery_id IN ({placeholders})"
                params.extend(delivery_ids)
            elif due_before is not None:
                if due_before.tzinfo is not UTC:
                    raise ValueError("due_before must use UTC")
                sql += " AND deadline_at IS NOT NULL AND deadline_at <= ?"
                params.append(due_before.isoformat())
            sql += " ORDER BY created_at, rowid"
            rows = db.execute(sql, params).fetchall()
            if not rows:
                return None
            batch_id = f"inbox-batch:{uuid4().hex}"
            ids = [row["delivery_id"] for row in rows]
            placeholders = ",".join("?" for _ in ids)
            db.execute(
                f"UPDATE inbox_items SET status = 'sealed', batch_id = ?, updated_at = ? "
                f"WHERE delivery_id IN ({placeholders})",
                (batch_id, now, *ids),
            )
            sealed = db.execute(
                "SELECT * FROM inbox_items WHERE batch_id = ? ORDER BY created_at, rowid",
                (batch_id,),
            ).fetchall()
            return SealedBatch(batch_id, target_session_id, tuple(self._from_row(r) for r in sealed))

    def external_items(self, target: str, batch_id: str):
        """Search accepted facts independently of notification progress."""
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT data_json FROM inbox_items WHERE target_session_id = ? AND status != 'dismissed' "
                "AND fact_type = 'event.received' AND (? = '' OR batch_id = ?) ORDER BY rowid",
                (target, batch_id, batch_id),
            )
            for row in rows:
                yield json.loads(row["data_json"])

    def mark_delivered(self, batch_id: str) -> None:
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE inbox_items SET status = 'delivered', updated_at = ? "
                "WHERE batch_id = ? AND status = 'sealed'",
                (now, batch_id),
            )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> InboxItem:
        return InboxItem(
            delivery_id=row["delivery_id"],
            target_session_id=row["target_session_id"],
            source=row["source"],
            fact_type=row["fact_type"],
            data=json.loads(row["data_json"]),
            causation_id=row["causation_id"],
            artifact_refs=tuple(json.loads(row["artifact_refs_json"])),
            summary=row["summary"],
            deadline_at=None if row["deadline_at"] is None else datetime.fromisoformat(row["deadline_at"]),
            status=row["status"],
            batch_id=row["batch_id"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )


def _single_item_fact(item: InboxItem) -> dict[str, object]:
    return {
        "fact_type": item.fact_type,
        "data": item.data,
        "source": item.source,
        "delivery_id": item.delivery_id,
        "causation_id": item.causation_id,
        "artifact_refs": item.artifact_refs,
    }


def delivered_now(fact_type: str, data: dict) -> bool:
    """The subscription asked for this event to skip the quiet window."""
    return fact_type == "event.received" and data.get("delivery", "normal") != "normal"


def _is_foldable(item: InboxItem) -> bool:
    """Only attachment-free external events without causal topic ownership may fold."""
    return (item.fact_type == "event.received" and not item.artifact_refs and item.causation_id is None
            and not delivered_now(item.fact_type, item.data))


def batch_to_facts(batch: SealedBatch) -> list[dict[str, object]]:
    """Build deterministic Journal fact payloads for a sealed inbox batch.

    Messages carrying attachments, causal links (e.g. session.message), or non-external
    facts are emitted individually with their original identity and metadata intact.
    Multiple plain external events fold per (source, fact_type) into one bounded batch.
    """
    preserved: list[dict[str, object]] = []
    foldable: list[InboxItem] = []
    for item in batch.items:
        if _is_foldable(item):
            foldable.append(item)
        else:
            preserved.append(_single_item_fact(item))

    if len(foldable) == 1:
        preserved.append(_single_item_fact(foldable[0]))
        return preserved
    if not foldable:
        return preserved

    grouped: dict[tuple[str, str], list[InboxItem]] = {}
    for item in foldable:
        grouped.setdefault((item.source, item.fact_type), []).append(item)

    entries: list[dict[str, object]] = []
    for (source, fact_type), items in grouped.items():
        kept = items[-MAX_INLINE_ITEMS_PER_SOURCE:]
        omitted = len(items) - len(kept)
        entry: dict[str, object] = {
            "source": source,
            "fact_type": fact_type,
            "total": len(items),
            "items": [
                {
                    "delivery_id": item.delivery_id,
                    "received_at": item.created_at.isoformat(),
                    "summary": item.summary,
                    "data": item.data,
                }
                for item in kept
            ],
        }
        if omitted > 0:
            entry["omitted"] = omitted
        entries.append(entry)

    preserved.append({
        "fact_type": INBOX_BATCH_FACT,
        "data": {
            "batch_id": batch.batch_id,
            "count": len(foldable),
            "has_external": True,
            "groups": entries,
        },
        "source": INBOX_SOURCE,
        "delivery_id": batch.batch_id,
        "causation_id": None,
        "artifact_refs": (),
    })
    return preserved


class WakeGate:
    """Host-side mechanical gate deciding when main may accept deferred normal items."""

    def __init__(
        self,
        *,
        quiet_window_seconds: float | None = None,
        typing_lease_seconds: float = DEFAULT_TYPING_LEASE_SECONDS,
        web_active_seconds: float = DEFAULT_WEB_ACTIVE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.quiet_window_seconds = (
            _quiet_window_from_env() if quiet_window_seconds is None else float(quiet_window_seconds)
        )
        self.typing_lease_seconds = typing_lease_seconds
        self.web_active_seconds = web_active_seconds
        self._clock = clock
        self._last_web_poll: float | None = None
        self._last_user_activity: float | None = None
        self._talking_until: float = 0.0
        self.changed = asyncio.Event()

    def note_web_poll(self) -> None:
        self._last_web_poll = self._clock()

    def note_user_activity(self) -> None:
        now = self._clock()
        self._last_user_activity = now
        self._talking_until = 0.0
        self.changed.set()

    def note_typing(self) -> None:
        now = self._clock()
        self._last_web_poll = now
        self._talking_until = max(self._talking_until, now + self.typing_lease_seconds)
        self.changed.set()

    def note_message_elsewhere(self) -> None:
        """The user spoke in a connected app, where an open page is no sign of presence."""
        self._talking_until = self._clock() + self.quiet_window_seconds
        self.changed.set()

    def should_defer(self, target_session_id: str, *, worker_busy: bool) -> bool:
        if target_session_id != MAIN_SESSION_ID:
            return False
        if worker_busy:
            return True
        if self.quiet_window_seconds <= 0:
            return False
        now = self._clock()
        if now < self._talking_until:
            return True
        web_live = self._last_web_poll is not None and (now - self._last_web_poll) <= self.web_active_seconds
        if not web_live or self._last_user_activity is None:
            return False
        return (now - self._last_user_activity) < self.quiet_window_seconds

    def seconds_until_open(self, *, worker_busy: bool) -> float | None:
        if worker_busy:
            return None
        if self.quiet_window_seconds <= 0:
            return 0.0
        now = self._clock()
        waits: list[float] = []
        if now < self._talking_until:
            waits.append(self._talking_until - now)
        web_live = self._last_web_poll is not None and (now - self._last_web_poll) <= self.web_active_seconds
        if web_live and self._last_user_activity is not None:
            remaining_quiet = self.quiet_window_seconds - (now - self._last_user_activity)
            remaining_web = self.web_active_seconds - (now - self._last_web_poll)
            if remaining_quiet > 0:
                waits.append(min(remaining_quiet, remaining_web))
        return max(waits) if waits else 0.0
