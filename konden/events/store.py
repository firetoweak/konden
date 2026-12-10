"""The sole owner of subscriptions, source progress and undelivered batches."""
from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3

from .types import ExternalEvent


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class EventStore:
    def __init__(self, state_root: Path):
        state_root.mkdir(parents=True, exist_ok=True)
        self.path = state_root / "event_ingress.db"
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS subscriptions (
                    subscription_id TEXT PRIMARY KEY, bot_session_id TEXT NOT NULL,
                    owner_session_id TEXT NOT NULL, created_by TEXT NOT NULL CHECK(created_by IN ('bot','user')),
                    source TEXT NOT NULL, source_key TEXT NOT NULL, filters_json TEXT NOT NULL,
                    note TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN
                        ('active','paused_by_user','paused_for_absence','expired','cancelled')),
                    effective_after TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS source_cursors (
                    source_key TEXT PRIMARY KEY, cursor_json TEXT,
                    last_error TEXT, error_kind TEXT, error_at TEXT, updated_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS source_batches (
                    batch_id INTEGER PRIMARY KEY AUTOINCREMENT, source_key TEXT NOT NULL,
                    source_event_id TEXT NOT NULL UNIQUE, next_cursor_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS pending_deliveries (
                    delivery_id TEXT PRIMARY KEY, batch_id INTEGER NOT NULL REFERENCES source_batches(batch_id),
                    source_key TEXT NOT NULL, bot_session_id TEXT NOT NULL, fact_json TEXT NOT NULL,
                    source_event_id TEXT NOT NULL, next_cursor_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS delivery_log (
                    delivery_id TEXT PRIMARY KEY, bot_session_id TEXT NOT NULL, source TEXT NOT NULL,
                    source_key TEXT NOT NULL, event_kind TEXT NOT NULL, summary TEXT NOT NULL, delivered_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tool_results (
                    session_id TEXT NOT NULL, command_id TEXT NOT NULL, result_json TEXT NOT NULL,
                    PRIMARY KEY(session_id, command_id));
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
        self._migrate(state_root / "event_ingress.json")

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _migrate(self, old: Path) -> None:
        with closing(self._connect()) as db, db:
            if db.execute("SELECT 1 FROM metadata WHERE key='legacy_checked'").fetchone():
                return
            if old.exists():
                legacy = json.loads(old.read_text(encoding="utf-8"))
                # This is the retired experiment's only supported on-disk format.
                if not isinstance(legacy, dict) or not isinstance(legacy["subscriptions"], dict):
                    raise ValueError("invalid legacy event ingress")
                for identity, item in legacy["subscriptions"].items():
                    key, owner = item["key"], item["session_id"]
                    if key[0] in {"git", "localgit"}:
                        continue
                    if key[0] != "github":
                        raise ValueError("unknown legacy event source")
                    # GitHub is delivered in slice 2; retain the definition visibly, retired.
                    now = now_iso()
                    db.execute("INSERT INTO subscriptions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                               (identity, owner, owner, "bot", "github", f"github:{key[1]}",
                                encode({"repo": key[1], "pr": item["pr"], "kinds": item["kinds"]}),
                                item["note"], "expired", now, now, now))
                if "pending" in legacy:
                    pending = legacy["pending"]
                    key = json.loads(pending["key"])
                    source_key = ":".join(key)
                    cursor = encode({"last_created_at": now_iso(), "message_ids": {}})
                    batch = db.execute("INSERT INTO source_batches(source_key,source_event_id,next_cursor_json) VALUES (?,?,?)",
                                       (source_key, "legacy:" + pending["key"], cursor)).lastrowid
                    for bot, fact in pending["deliveries"]:
                        db.execute("INSERT INTO pending_deliveries(delivery_id,batch_id,source_key,bot_session_id,fact_json,source_event_id,next_cursor_json,created_at) VALUES (?,?,?,?,?,?,?,?)",
                                   (fact["delivery_id"], batch, source_key, bot, encode(fact),
                                    fact["delivery_id"], cursor, now_iso()))
            db.execute("INSERT INTO metadata VALUES ('legacy_checked','1')")
        if old.exists():
            old.rename(old.with_suffix(".json.migrated"))

    @staticmethod
    def _subscription(row) -> dict:
        item = dict(row)
        item["filters"] = json.loads(item.pop("filters_json"))
        item["owner"] = "main" if item["owner_session_id"] == item["bot_session_id"] else item["owner_session_id"]
        return item

    def subscriptions(self, bot: str | None = None, *, owner: str | None = None, status: str | None = None) -> list[dict]:
        terms, values = [], []
        for column, value in (("bot_session_id", bot), ("owner_session_id", owner), ("status", status)):
            if value is not None:
                terms.append(f"{column}=?")
                values.append(value)
        where = " WHERE " + " AND ".join(terms) if terms else ""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM subscriptions" + where + " ORDER BY created_at,subscription_id", values).fetchall()
        return [self._subscription(row) for row in rows]

    def get(self, identity: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM subscriptions WHERE subscription_id=?", (identity,)).fetchone()
        return None if row is None else self._subscription(row)

    def result(self, session: str, command: str) -> dict | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT result_json FROM tool_results WHERE session_id=? AND command_id=?", (session, command)).fetchone()
        return None if row is None else json.loads(row[0])

    def create(self, item: dict, *, command: tuple[str, str] | None = None) -> dict:
        result = {"ok": True, "code": "SUBSCRIBED", "data": item}
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO subscriptions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
                item["subscription_id"], item["bot_session_id"], item["owner_session_id"], item["created_by"],
                item["source"], item["source_key"], encode(item["filters"]), item["note"], item["status"],
                item["effective_after"], item["created_at"], item["updated_at"]))
            if command is not None:
                db.execute("INSERT INTO tool_results VALUES (?,?,?)", (*command, encode(result)))
        return result

    def transition(self, identity: str, status: str, *, now: str | None = None,
                   command: tuple[str, str] | None = None, result: dict | None = None) -> None:
        now = now or now_iso()
        with closing(self._connect()) as db, db:
            db.execute("UPDATE subscriptions SET status=?,updated_at=?,effective_after=CASE WHEN ?='active' THEN ? ELSE effective_after END WHERE subscription_id=?",
                       (status, now, status, now, identity))
            if command is not None:
                db.execute("INSERT INTO tool_results VALUES (?,?,?)", (*command, encode(result)))

    def source_state(self, key: str) -> dict:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM source_cursors WHERE source_key=?", (key,)).fetchone()
        return {} if row is None else dict(row)

    def resume_absence(self, bot: str, now: str, eligible: set[str], *, command: str | None = None,
                       targets: list[str] | None = None) -> list[str]:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if command is not None:
                original = db.execute("SELECT result_json FROM tool_results WHERE session_id=? AND command_id=?",
                                      (bot, command)).fetchone()
                if original is not None:
                    return json.loads(original[0])
            restored = []
            for row in db.execute("SELECT subscription_id FROM subscriptions WHERE bot_session_id=? AND status='paused_for_absence'", (bot,)).fetchall():
                identity = row["subscription_id"]
                if targets is not None and identity not in targets:
                    continue
                status = "active" if identity in eligible else "expired"
                db.execute("UPDATE subscriptions SET status=?,updated_at=?,effective_after=CASE WHEN ?='active' THEN ? ELSE effective_after END WHERE subscription_id=?",
                           (status, now, status, now, identity))
                if status == "active":
                    restored.append(identity)
            if command is not None:
                db.execute("INSERT INTO tool_results VALUES (?,?,?)", (bot, command, encode(restored)))
            return restored

    def cursor(self, key: str) -> dict | None:
        value = self.source_state(key).get("cursor_json")
        return None if value is None else json.loads(value)

    def baseline(self, key: str, now: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO source_cursors(source_key,cursor_json,updated_at) VALUES (?,?,?) ON CONFLICT(source_key) DO UPDATE SET cursor_json=excluded.cursor_json,updated_at=excluded.updated_at",
                       (key, encode({"last_created_at": now, "message_ids": {}}), now))

    def error(self, key: str, message: str | None, kind: str | None = None) -> None:
        now = now_iso()
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO source_cursors(source_key,last_error,error_kind,error_at,updated_at) VALUES (?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET last_error=excluded.last_error,error_kind=excluded.error_kind,error_at=excluded.error_at,updated_at=excluded.updated_at",
                       (key, message, kind, now if message else None, now))

    def stage(self, event: ExternalEvent, deliveries: list[tuple[str, dict]]) -> bool:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT next_cursor_json FROM source_batches WHERE source_key=? ORDER BY batch_id DESC LIMIT 1", (event.source_key,)).fetchone()
            if previous is None:
                previous = db.execute("SELECT cursor_json FROM source_cursors WHERE source_key=?", (event.source_key,)).fetchone()
            cursor = json.loads(previous[0]) if previous is not None and previous[0] else {"last_created_at": event.occurred_at.isoformat(), "message_ids": {}}
            watermark = datetime.fromisoformat(cursor["last_created_at"])
            if event.event_id in cursor["message_ids"] or event.occurred_at < watermark - timedelta(seconds=60):
                return False
            if db.execute("SELECT 1 FROM source_batches WHERE source_event_id=?", (event.event_id,)).fetchone():
                return False
            watermark = max(watermark, event.occurred_at)
            ids = {key: time for key, time in cursor["message_ids"].items() if datetime.fromisoformat(time) >= watermark - timedelta(seconds=60)}
            ids[event.event_id] = event.occurred_at.isoformat()
            next_cursor = encode({"last_created_at": watermark.isoformat(), "message_ids": ids})
            batch = db.execute("INSERT INTO source_batches(source_key,source_event_id,next_cursor_json) VALUES (?,?,?)", (event.source_key, event.event_id, next_cursor)).lastrowid
            for bot, fact in deliveries:
                db.execute("INSERT INTO pending_deliveries(delivery_id,batch_id,source_key,bot_session_id,fact_json,source_event_id,next_cursor_json,created_at) VALUES (?,?,?,?,?,?,?,?)",
                           (fact["delivery_id"], batch, event.source_key, bot, encode(fact), event.event_id, next_cursor, now_iso()))
            self._advance(db, event.source_key)
        return True

    @staticmethod
    def _advance(db, key: str) -> None:
        for row in db.execute("SELECT * FROM source_batches WHERE source_key=? ORDER BY batch_id", (key,)).fetchall():
            if db.execute("SELECT 1 FROM pending_deliveries WHERE batch_id=?", (row["batch_id"],)).fetchone():
                break
            existing = db.execute("SELECT cursor_json FROM source_cursors WHERE source_key=?", (key,)).fetchone()
            next_cursor = row["next_cursor_json"]
            if existing and existing[0] and json.loads(existing[0])["last_created_at"] > json.loads(next_cursor)["last_created_at"]:
                next_cursor = existing[0]
            db.execute("INSERT INTO source_cursors(source_key,cursor_json,updated_at) VALUES (?,?,?) ON CONFLICT(source_key) DO UPDATE SET cursor_json=excluded.cursor_json,updated_at=excluded.updated_at", (key, next_cursor, now_iso()))
            db.execute("DELETE FROM source_batches WHERE batch_id=?", (row["batch_id"],))

    def pending(self) -> list[dict]:
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM pending_deliveries ORDER BY batch_id,delivery_id")]

    def failed(self, identity: str, message: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE pending_deliveries SET attempts=attempts+1,last_error=? WHERE delivery_id=?", (message, identity))

    def complete(self, row: dict, *, skipped: bool = False) -> None:
        with closing(self._connect()) as db, db:
            if not skipped:
                data = json.loads(row["fact_json"])["data"]
                fields = data.get("fields", data)  # The archived experiment stored mail/PR fields at the top level.
                db.execute("INSERT OR IGNORE INTO delivery_log VALUES (?,?,?,?,?,?,?)", (
                    row["delivery_id"], row["bot_session_id"], data.get("source", row["source_key"].split(":")[0]),
                    row["source_key"], data["kind"], str(fields.get("subject", fields.get("title", "")))[:200]
                    + " · " + str(fields.get("sender", ""))[:200], now_iso()))
                db.execute("DELETE FROM delivery_log WHERE bot_session_id=? AND delivery_id NOT IN (SELECT delivery_id FROM delivery_log WHERE bot_session_id=? ORDER BY delivered_at DESC LIMIT 50)", (row["bot_session_id"], row["bot_session_id"]))
            db.execute("DELETE FROM pending_deliveries WHERE delivery_id=?", (row["delivery_id"],))
            self._advance(db, row["source_key"])

    def recent(self, bot: str) -> list[dict]:
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM delivery_log WHERE bot_session_id=? ORDER BY delivered_at DESC LIMIT 50", (bot,))]
