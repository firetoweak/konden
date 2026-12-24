from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

from konden.runtime.clock import sim_utc_now

MAX_DELAY_SECONDS = 365 * 24 * 60 * 60
TIME_REACHED = "automation.time_reached"
SOURCE = "automation"


def _now_utc() -> datetime:
    simulated = sim_utc_now()
    return datetime.now(UTC) if simulated is None else simulated


class ScheduleDeliveryUnavailable(Exception):
    """The Session Worker could not accept a due fact yet."""


@dataclass(frozen=True, slots=True)
class ScheduledCheck:
    schedule_id: str
    session_id: str
    delay_seconds: int
    purpose: str
    due_at: datetime
    fired_at: datetime | None = None


class OneShotSchedules:
    """Durable clock entries. The Session Journal owns the delivered fact."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = FULL")
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError(f"unsupported automation schema version: {version}")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schedules (
                    schedule_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    delay_seconds INTEGER NOT NULL,
                    purpose TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    fired_at TEXT,
                    delivered_at TEXT
                )
                """
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS schedule_cancellations (
                    command_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    schedule_id TEXT NOT NULL,
                    code TEXT NOT NULL CHECK (code IN ('CANCELLED', 'ALREADY_FIRED', 'NOT_FOUND'))
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS schedule_postponements (
                    id INTEGER PRIMARY KEY,
                    schedule_id TEXT NOT NULL REFERENCES schedules(schedule_id),
                    checked_at TEXT NOT NULL,
                    next_due TEXT NOT NULL
                )"""
            )
            connection.execute("PRAGMA user_version = 1")
            connection.commit()

    def register(
        self,
        schedule_id: str,
        session_id: str,
        delay_seconds: int,
        purpose: str,
        *,
        started_at: datetime | None = None,
    ) -> ScheduledCheck:
        if type(schedule_id) is not str or not schedule_id:
            raise ValueError("schedule_id must be a non-empty string")
        if type(session_id) is not str or not session_id:
            raise ValueError("session_id must be a non-empty string")
        if type(delay_seconds) is not int or not 1 <= delay_seconds <= MAX_DELAY_SECONDS:
            raise ValueError("delay_seconds must be between 1 and 31536000")
        if type(purpose) is not str or not purpose.strip():
            raise ValueError("purpose must be a non-empty string")
        if started_at is not None and started_at.tzinfo is not UTC:
            raise ValueError("schedule started_at must use UTC")
        due_at = (started_at or _now_utc()) + timedelta(
            seconds=delay_seconds
        )
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(
                    """INSERT OR IGNORE INTO schedules
                    (schedule_id, session_id, delay_seconds, purpose, due_at, fired_at, delivered_at)
                    VALUES (?, ?, ?, ?, ?, NULL, NULL)""",
                    (schedule_id, session_id, delay_seconds, purpose, due_at.isoformat()),
                )
                row = connection.execute(
                    "SELECT * FROM schedules WHERE schedule_id = ?", (schedule_id,)
                ).fetchone()
        schedule = self._from_row(row)
        if (
            schedule.session_id != session_id
            or schedule.delay_seconds != delay_seconds
            or schedule.purpose != purpose
        ):
            raise ValueError("schedule_id already belongs to another request")
        return schedule

    def next_pending(self, session_id: str | None = None, *, exclude_prefix: str | None = None) -> ScheduledCheck | None:
        checks = self._pending(session_id, exclude_prefix, limit=1)
        return checks[0] if checks else None

    def pending(self, session_id: str, *, exclude_prefix: str) -> tuple[ScheduledCheck, ...]:
        return self._pending(session_id, exclude_prefix, limit=-1)

    def _pending(self, session_id: str | None, exclude_prefix: str | None, *, limit: int) -> tuple[ScheduledCheck, ...]:
        sql = """SELECT * FROM schedules WHERE delivered_at IS NULL
            AND NOT EXISTS (
                SELECT 1 FROM schedule_cancellations AS cancellation
                WHERE cancellation.schedule_id = schedules.schedule_id
                AND cancellation.code = 'CANCELLED'
            )"""
        values: tuple[str, ...] = ()
        if session_id is not None:
            sql += " AND session_id = ?"
            values = (session_id,)
        if exclude_prefix is not None:
            sql += " AND instr(schedule_id, ?) != 1"
            values += (exclude_prefix,)
        sql += " ORDER BY due_at, schedule_id LIMIT ?"
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            return tuple(self._from_row(row) for row in connection.execute(sql, (*values, limit)))

    def registered(self, schedule_id: str) -> bool:
        with closing(sqlite3.connect(self.path)) as connection:
            return connection.execute("SELECT 1 FROM schedules WHERE schedule_id = ?", (schedule_id,)).fetchone() is not None

    def cancel(self, command_id: str, session_id: str, schedule_id: str) -> str:
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                previous = connection.execute(
                    "SELECT session_id, schedule_id, code FROM schedule_cancellations "
                    "WHERE command_id = ?", (command_id,),
                ).fetchone()
                if previous is not None:
                    if previous[:2] != (session_id, schedule_id):
                        raise ValueError("cancellation command_id belongs to another request")
                    return previous[2]
                row = connection.execute(
                    "SELECT fired_at FROM schedules WHERE schedule_id = ? AND session_id = ?",
                    (schedule_id, session_id),
                ).fetchone()
                if row is None:
                    code = "NOT_FOUND"
                elif row[0] is not None:
                    code = "ALREADY_FIRED"
                else:
                    code = "CANCELLED"
                connection.execute(
                    "INSERT INTO schedule_cancellations VALUES (?, ?, ?, ?)",
                    (command_id, session_id, schedule_id, code),
                )
        return code

    def cancel_session(self, session_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO schedule_cancellations "
                    "SELECT 'deleted:' || schedule_id, session_id, schedule_id, 'CANCELLED' "
                    "FROM schedules WHERE session_id = ? AND delivered_at IS NULL", (session_id,))

    def postpone(self, schedule: ScheduledCheck, *, max_delay_seconds: int | None = None) -> None:
        checked = _now_utc()
        delay = schedule.delay_seconds if max_delay_seconds is None else min(schedule.delay_seconds, max_delay_seconds)
        due = checked + timedelta(seconds=delay)
        with closing(sqlite3.connect(self.path)) as connection, connection:
            updated = connection.execute(
                """UPDATE schedules SET due_at = ?
                   WHERE schedule_id = ? AND due_at = ? AND fired_at IS NULL AND delivered_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM schedule_cancellations c
                                   WHERE c.schedule_id = schedules.schedule_id AND c.code = 'CANCELLED')""",
                (due.isoformat(), schedule.schedule_id, schedule.due_at.isoformat()),
            )
            if updated.rowcount:
                connection.execute(
                    "INSERT INTO schedule_postponements(schedule_id, checked_at, next_due) VALUES (?, ?, ?)",
                    (schedule.schedule_id, checked.isoformat(), due.isoformat()),
                )

    def postponements(self, session_id: str, before: int = 2**63 - 1) -> list[dict]:
        with closing(sqlite3.connect(self.path)) as connection:
            connection.row_factory = sqlite3.Row
            return [dict(row) for row in connection.execute(
                """SELECT p.id, p.checked_at, p.next_due, s.purpose FROM schedule_postponements p
                   JOIN schedules s USING(schedule_id)
                   WHERE s.session_id = ? AND p.id < ? ORDER BY p.id DESC LIMIT 10""",
                (session_id, before),
            )]

    def delivered(self, schedule_id: str) -> None:
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    "UPDATE schedules SET delivered_at = ? "
                    "WHERE schedule_id = ? AND delivered_at IS NULL",
                    (_now_utc().isoformat(), schedule_id),
                )

    def firing_time(self, schedule_id: str) -> datetime | None:
        now = _now_utc()
        with closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute(
                    "UPDATE schedules SET fired_at = ? "
                    "WHERE schedule_id = ? AND fired_at IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM schedule_cancellations AS cancellation "
                    "WHERE cancellation.schedule_id = schedules.schedule_id "
                    "AND cancellation.code = 'CANCELLED')",
                    (now.isoformat(), schedule_id),
                )
                row = connection.execute(
                    "SELECT fired_at FROM schedules WHERE schedule_id = ?",
                    (schedule_id,),
                ).fetchone()
        if row[0] is None:
            return None
        fired_at = datetime.fromisoformat(row[0])
        if fired_at.tzinfo is not UTC:
            raise ValueError("schedule fired_at must use UTC")
        return fired_at

    @staticmethod
    def _from_row(row: sqlite3.Row) -> ScheduledCheck:
        due_at = datetime.fromisoformat(row["due_at"])
        if due_at.tzinfo is not UTC:
            raise ValueError("schedule due_at must use UTC")
        return ScheduledCheck(
            row["schedule_id"],
            row["session_id"],
            row["delay_seconds"],
            row["purpose"],
            due_at,
            datetime.fromisoformat(row["fired_at"]) if row["fired_at"] else None,
        )


class OneShotClock:
    def __init__(self, schedules: OneShotSchedules) -> None:
        self.schedules = schedules
        self.changed = asyncio.Event()

    def register(
        self,
        schedule_id: str,
        session_id: str,
        delay_seconds: int,
        purpose: str,
        *,
        started_at: datetime | None = None,
    ) -> ScheduledCheck:
        schedule = self.schedules.register(
            schedule_id,
            session_id,
            delay_seconds,
            purpose,
            started_at=started_at,
        )
        self.changed.set()
        return schedule

    def cancel(self, command_id: str, session_id: str, schedule_id: str) -> str:
        code = self.schedules.cancel(command_id, session_id, schedule_id)
        if code == "CANCELLED":
            self.changed.set()
        return code

    async def run(
        self,
        deliver: Callable[[ScheduledCheck, datetime], Awaitable[None]],
        changed: Callable[[str], Awaitable[None]] | None = None,
        *,
        postpone_if: Callable[[ScheduledCheck], Awaitable[bool]] | None = None,
        max_postpone_seconds: int | None = None,
    ) -> None:
        while True:
            schedule = self.schedules.next_pending()
            self.changed.clear()
            if schedule is None:
                await self.changed.wait()
                continue
            seconds = (schedule.due_at - _now_utc()).total_seconds()
            if seconds > 0:
                try:
                    await asyncio.wait_for(self.changed.wait(), timeout=seconds)
                except TimeoutError:
                    pass
                else:
                    continue
            # Once claimed, retry the original delivery even if the experience was read meanwhile.
            if schedule.fired_at is None and postpone_if is not None and await postpone_if(schedule):
                self.schedules.postpone(schedule, max_delay_seconds=max_postpone_seconds)
                continue
            fired_at = self.schedules.firing_time(schedule.schedule_id)
            if fired_at is None:
                continue
            try:
                await deliver(schedule, fired_at)
            except ScheduleDeliveryUnavailable:
                await asyncio.sleep(30)
                continue
            self.schedules.delivered(schedule.schedule_id)
            if changed is not None:
                await changed(schedule.session_id)
