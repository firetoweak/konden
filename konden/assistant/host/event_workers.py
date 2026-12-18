"""Event-driven worker session routing and archive registry.

Event workers live under ``main/evt-*`` so they inherit parent stop, failure
reporting, depth limits, and process reclamation, while starting cleanly without
copying main's active conversation prefix.
"""
from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

EVENT_WORKER_PREFIX = "main/evt-"
DEFAULT_MAX_ACTIVE_EVENT_WORKERS = 8


def is_event_worker(session_id: str) -> bool:
    if not session_id.startswith(EVENT_WORKER_PREFIX):
        return False
    suffix = session_id.removeprefix(EVENT_WORKER_PREFIX)
    return bool(suffix) and "/" not in suffix


def max_event_workers_from_env() -> int:
    raw = os.environ.get("KONDEN_MAX_EVENT_WORKERS")
    if raw is None:
        return DEFAULT_MAX_ACTIVE_EVENT_WORKERS
    value = int(raw)
    if value < 1:
        raise ValueError("KONDEN_MAX_EVENT_WORKERS must be positive")
    return value


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class EventWorkerCapacityError(RuntimeError):
    """Raised when creating another event worker would exceed the active cap."""


class EventWorkerStore:
    """Durable owner of (subscription, group_key) -> worker routes and archived sessions."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError(f"unsupported event worker schema version: {version}")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS worker_routes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    route_key TEXT NOT NULL,
                    subscription_id TEXT NOT NULL,
                    group_key TEXT NOT NULL,
                    session_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL CHECK (status IN ('active', 'archived')),
                    created_at TEXT NOT NULL,
                    archived_at TEXT,
                    archive_reason TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_worker_routes_active_key
                    ON worker_routes (route_key) WHERE status = 'active';
                CREATE TABLE IF NOT EXISTS archived_sessions (
                    session_id TEXT PRIMARY KEY,
                    archived_at TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    archived_by TEXT NOT NULL
                );
                """
            )
            db.execute("PRAGMA user_version = 1")
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def active_session(self, route_key: str) -> str | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT session_id FROM worker_routes WHERE route_key = ? AND status = 'active'",
                (route_key,),
            ).fetchone()
        return None if row is None else row["session_id"]

    def active_count(self, subscription_id: str | None = None) -> int:
        with closing(self._connect()) as db:
            if subscription_id is None:
                row = db.execute("SELECT COUNT(*) FROM worker_routes WHERE status = 'active'").fetchone()
            else:
                row = db.execute(
                    "SELECT COUNT(*) FROM worker_routes WHERE subscription_id = ? AND status = 'active'",
                    (subscription_id,),
                ).fetchone()
        return int(row[0])

    def reserve_or_get(
        self,
        *,
        route_key: str,
        subscription_id: str,
        group_key: str,
        max_active: int,
    ) -> tuple[str, bool]:
        """Atomically reuse an active worker identity or persist a new one before Session creation.

        Persisting the target identity first guarantees that a crash either before or
        after Session creation reconciles onto the exact same session_id without spawning
        a duplicate worker.
        """
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT session_id FROM worker_routes WHERE route_key = ? AND status = 'active'",
                (route_key,),
            ).fetchone()
            if existing is not None:
                return existing["session_id"], False
            active = int(db.execute("SELECT COUNT(*) FROM worker_routes WHERE status = 'active'").fetchone()[0])
            if active >= max_active:
                raise EventWorkerCapacityError(
                    f"活跃事件分身已达上限（{max_active}），请等待已有分身完成或归档。"
                )
            session_id = f"{EVENT_WORKER_PREFIX}{uuid4().hex[:16]}"
            db.execute(
                """
                INSERT INTO worker_routes (
                    route_key, subscription_id, group_key, session_id, status, created_at
                ) VALUES (?, ?, ?, ?, 'active', ?)
                """,
                (route_key, subscription_id, group_key, session_id, now),
            )
            return session_id, True

    def release_uncreated(self, session_id: str) -> None:
        """Remove a reserved route if Session creation was rejected before writing anything."""
        with closing(self._connect()) as db, db:
            db.execute(
                "DELETE FROM worker_routes WHERE session_id = ? AND status = 'active'",
                (session_id,),
            )

    def active_workers(self) -> list[dict[str, str]]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT session_id, subscription_id, group_key, created_at "
                "FROM worker_routes WHERE status = 'active' ORDER BY created_at, id"
            ).fetchall()
        return [dict(row) for row in rows]

    def archive(self, session_id: str, *, reason: str, archived_by: str) -> bool:
        now = _now_iso()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT 1 FROM archived_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if existing is not None:
                return False
            db.execute(
                "INSERT INTO archived_sessions (session_id, archived_at, reason, archived_by) "
                "VALUES (?, ?, ?, ?)",
                (session_id, now, reason, archived_by),
            )
            db.execute(
                "UPDATE worker_routes SET status = 'archived', archived_at = ?, archive_reason = ? "
                "WHERE session_id = ? AND status = 'active'",
                (now, reason, session_id),
            )
            return True

    def is_archived(self, session_id: str) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT 1 FROM archived_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return row is not None

    def archived_ids(self) -> frozenset[str]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT session_id FROM archived_sessions").fetchall()
        return frozenset(row["session_id"] for row in rows)
