"""SQLite-backed virtual external world shared by Coordinator and MCP Server."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
from typing import Any

from scripts.simlab.clock import ensure_utc


@dataclass(frozen=True, slots=True)
class ToolObservation:
    seq: int
    sim_time: datetime
    tool_name: str
    arguments: dict[str, Any]
    ok: bool
    response: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolOverride:
    tool_name: str
    mode: str
    payload: dict[str, Any]
    remaining_calls: int | None


class VirtualWorld:
    """Time-gated external world state with dynamic actions, overrides, and audit logs."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS ci_runs (
                    run_id TEXT PRIMARY KEY,
                    repo TEXT NOT NULL,
                    branch TEXT NOT NULL,
                    commit_sha TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    log_text TEXT NOT NULL,
                    visible_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mail_messages (
                    mail_id TEXT PRIMARY KEY,
                    folder TEXT NOT NULL,
                    sender TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body TEXT NOT NULL,
                    visible_at TEXT NOT NULL,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kv_items (
                    namespace TEXT NOT NULL,
                    item_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    visible_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (namespace, item_key)
                );
                CREATE TABLE IF NOT EXISTS overrides (
                    tool_name TEXT PRIMARY KEY,
                    mode TEXT NOT NULL CHECK (mode IN ('error', 'replace')),
                    payload_json TEXT NOT NULL,
                    remaining_calls INTEGER
                );
                CREATE TABLE IF NOT EXISTS tool_observations (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    sim_time TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    response_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS world_actions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    sim_time TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        return connection

    @staticmethod
    def _encode(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _iso(value: datetime | str) -> str:
        return ensure_utc(value).isoformat()

    def apply_action(
        self,
        action_type: str,
        payload: Mapping[str, Any],
        *,
        sim_time: datetime | str,
        workspace_root: Path | None = None,
    ) -> dict[str, Any]:
        """Mutate virtual world state and record the action for replay/audit."""
        now_iso = self._iso(sim_time)
        data = dict(payload)
        with closing(self._connect()) as db, db:
            if action_type == "ci_upsert_run":
                run_id = str(data["run_id"])
                existing = db.execute(
                    "SELECT * FROM ci_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                repo = str(data.get("repo", existing["repo"] if existing else "acme/app"))
                branch = str(data.get("branch", existing["branch"] if existing else "main"))
                commit_sha = str(
                    data.get("commit_sha", existing["commit_sha"] if existing else "0000000")
                )
                status = str(data.get("status", existing["status"] if existing else "queued"))
                summary = str(data.get("summary", existing["summary"] if existing else ""))
                log_text = str(data.get("log_text", existing["log_text"] if existing else ""))
                visible_at = (
                    self._iso(data["visible_at"])
                    if "visible_at" in data
                    else (existing["visible_at"] if existing else now_iso)
                )
                base_meta = json.loads(existing["metadata_json"]) if existing else {}
                metadata = {**base_meta, **dict(data.get("metadata", {}))}
                db.execute(
                    """
                    INSERT INTO ci_runs (
                        run_id, repo, branch, commit_sha, status, summary,
                        log_text, visible_at, updated_at, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        repo = excluded.repo,
                        branch = excluded.branch,
                        commit_sha = excluded.commit_sha,
                        status = excluded.status,
                        summary = excluded.summary,
                        log_text = excluded.log_text,
                        visible_at = excluded.visible_at,
                        updated_at = excluded.updated_at,
                        metadata_json = excluded.metadata_json
                    """,
                    (
                        run_id,
                        repo,
                        branch,
                        commit_sha,
                        status,
                        summary,
                        log_text,
                        visible_at,
                        now_iso,
                        self._encode(metadata),
                    ),
                )
                result: dict[str, Any] = {"run_id": run_id, "status": status, "updated_at": now_iso}
            elif action_type == "mail_deliver":
                mail_id = str(data["mail_id"])
                folder = str(data.get("folder", "inbox"))
                sender = str(data["sender"])
                subject = str(data["subject"])
                body = str(data["body"])
                visible_at = self._iso(data["visible_at"]) if "visible_at" in data else now_iso
                is_read = 1 if data.get("is_read", False) else 0
                metadata = dict(data.get("metadata", {}))
                db.execute(
                    """
                    INSERT INTO mail_messages (
                        mail_id, folder, sender, subject, body,
                        visible_at, is_read, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(mail_id) DO UPDATE SET
                        folder = excluded.folder,
                        sender = excluded.sender,
                        subject = excluded.subject,
                        body = excluded.body,
                        visible_at = excluded.visible_at,
                        is_read = excluded.is_read,
                        metadata_json = excluded.metadata_json
                    """,
                    (
                        mail_id,
                        folder,
                        sender,
                        subject,
                        body,
                        visible_at,
                        is_read,
                        self._encode(metadata),
                    ),
                )
                result = {"mail_id": mail_id, "folder": folder, "visible_at": visible_at}
            elif action_type == "kv_set":
                namespace = str(data["namespace"])
                item_key = str(data["key"])
                value = data["value"]
                visible_at = self._iso(data["visible_at"]) if "visible_at" in data else now_iso
                db.execute(
                    """
                    INSERT INTO kv_items (namespace, item_key, value_json, visible_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(namespace, item_key) DO UPDATE SET
                        value_json = excluded.value_json,
                        visible_at = excluded.visible_at,
                        updated_at = excluded.updated_at
                    """,
                    (namespace, item_key, self._encode(value), visible_at, now_iso),
                )
                result = {"namespace": namespace, "key": item_key, "updated_at": now_iso}
            elif action_type == "kv_delete":
                namespace = str(data["namespace"])
                item_key = str(data["key"])
                db.execute(
                    "DELETE FROM kv_items WHERE namespace = ? AND item_key = ?",
                    (namespace, item_key),
                )
                result = {"namespace": namespace, "key": item_key, "deleted": True}
            elif action_type == "workspace_write_file":
                if workspace_root is None:
                    raise ValueError("workspace_write_file requires workspace_root")
                rel_path = Path(str(data["path"]))
                if rel_path.is_absolute() or ".." in rel_path.parts:
                    raise ValueError(f"unsafe relative workspace path: {rel_path}")
                target = (workspace_root / rel_path).resolve()
                if not target.is_relative_to(workspace_root.resolve()):
                    raise ValueError(f"path escapes workspace_root: {rel_path}")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(str(data["content"]), encoding="utf-8")
                result = {"path": rel_path.as_posix(), "written": True}
            else:
                raise ValueError(f"unsupported world action_type: {action_type!r}")
            db.execute(
                "INSERT INTO world_actions (sim_time, action_type, payload_json) VALUES (?, ?, ?)",
                (now_iso, action_type, self._encode(data)),
            )
            return result

    # --- Time-gated read APIs ---

    def ci_list_runs(
        self,
        sim_now: datetime | str,
        *,
        repo: str | None = None,
        branch: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        cutoff = self._iso(sim_now)
        clauses = ["visible_at <= ?"]
        params: list[object] = [cutoff]
        if repo:
            clauses.append("repo = ?")
            params.append(repo)
        if branch:
            clauses.append("branch = ?")
            params.append(branch)
        sql = (
            "SELECT run_id, repo, branch, commit_sha, status, summary, visible_at, updated_at, metadata_json "
            "FROM ci_runs WHERE " + " AND ".join(clauses) + " ORDER BY updated_at DESC, run_id DESC LIMIT ?"
        )
        params.append(max(1, min(limit, 100)))
        with closing(self._connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [
            {
                "run_id": row["run_id"],
                "repo": row["repo"],
                "branch": row["branch"],
                "commit_sha": row["commit_sha"],
                "status": row["status"],
                "summary": row["summary"],
                "created_at": row["visible_at"],
                "updated_at": row["updated_at"],
                "metadata": json.loads(row["metadata_json"]),
            }
            for row in rows
        ]

    def ci_get_run(self, sim_now: datetime | str, run_id: str) -> dict[str, Any] | None:
        cutoff = self._iso(sim_now)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM ci_runs WHERE run_id = ? AND visible_at <= ?",
                (run_id, cutoff),
            ).fetchone()
        if row is None:
            return None
        return {
            "run_id": row["run_id"],
            "repo": row["repo"],
            "branch": row["branch"],
            "commit_sha": row["commit_sha"],
            "status": row["status"],
            "summary": row["summary"],
            "log": row["log_text"],
            "created_at": row["visible_at"],
            "updated_at": row["updated_at"],
            "metadata": json.loads(row["metadata_json"]),
        }

    def mail_list(
        self,
        sim_now: datetime | str,
        *,
        folder: str | None = None,
        unread_only: bool = False,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        cutoff = self._iso(sim_now)
        clauses = ["visible_at <= ?"]
        params: list[object] = [cutoff]
        if folder:
            clauses.append("folder = ?")
            params.append(folder)
        if unread_only:
            clauses.append("is_read = 0")
        sql = (
            "SELECT mail_id, folder, sender, subject, visible_at, is_read, metadata_json "
            "FROM mail_messages WHERE " + " AND ".join(clauses) + " ORDER BY visible_at DESC, mail_id DESC LIMIT ?"
        )
        params.append(max(1, min(limit, 100)))
        with closing(self._connect()) as db:
            rows = db.execute(sql, params).fetchall()
        return [
            {
                "mail_id": row["mail_id"],
                "folder": row["folder"],
                "sender": row["sender"],
                "subject": row["subject"],
                "received_at": row["visible_at"],
                "is_read": bool(row["is_read"]),
                "metadata": json.loads(row["metadata_json"]),
            }
            for row in rows
        ]

    def mail_read(self, sim_now: datetime | str, mail_id: str) -> dict[str, Any] | None:
        cutoff = self._iso(sim_now)
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT * FROM mail_messages WHERE mail_id = ? AND visible_at <= ?",
                (mail_id, cutoff),
            ).fetchone()
            if row is None:
                return None
            db.execute("UPDATE mail_messages SET is_read = 1 WHERE mail_id = ?", (mail_id,))
        return {
            "mail_id": row["mail_id"],
            "folder": row["folder"],
            "sender": row["sender"],
            "subject": row["subject"],
            "body": row["body"],
            "received_at": row["visible_at"],
            "is_read": True,
            "metadata": json.loads(row["metadata_json"]),
        }

    def kv_list(self, sim_now: datetime | str, namespace: str) -> list[dict[str, Any]]:
        cutoff = self._iso(sim_now)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT item_key, value_json, visible_at, updated_at FROM kv_items "
                "WHERE namespace = ? AND visible_at <= ? ORDER BY item_key",
                (namespace, cutoff),
            ).fetchall()
        return [
            {
                "key": row["item_key"],
                "value": json.loads(row["value_json"]),
                "created_at": row["visible_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def kv_get(self, sim_now: datetime | str, namespace: str, key: str) -> dict[str, Any] | None:
        cutoff = self._iso(sim_now)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT item_key, value_json, visible_at, updated_at FROM kv_items "
                "WHERE namespace = ? AND item_key = ? AND visible_at <= ?",
                (namespace, key, cutoff),
            ).fetchone()
        if row is None:
            return None
        return {
            "key": row["item_key"],
            "value": json.loads(row["value_json"]),
            "created_at": row["visible_at"],
            "updated_at": row["updated_at"],
        }

    # --- scenario-sim style dynamic overrides ---

    def set_override(
        self,
        tool_name: str,
        *,
        mode: str,
        payload: Mapping[str, Any],
        remaining_calls: int | None = None,
    ) -> ToolOverride:
        if mode not in {"error", "replace"}:
            raise ValueError(f"override mode must be 'error' or 'replace', got {mode!r}")
        if remaining_calls is not None and remaining_calls < 1:
            raise ValueError("remaining_calls must be positive or None")
        with closing(self._connect()) as db, db:
            db.execute(
                """
                INSERT INTO overrides (tool_name, mode, payload_json, remaining_calls)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(tool_name) DO UPDATE SET
                    mode = excluded.mode,
                    payload_json = excluded.payload_json,
                    remaining_calls = excluded.remaining_calls
                """,
                (tool_name, mode, self._encode(dict(payload)), remaining_calls),
            )
        return ToolOverride(tool_name, mode, dict(payload), remaining_calls)

    def clear_override(self, tool_name: str | None = None) -> None:
        with closing(self._connect()) as db, db:
            if tool_name is None:
                db.execute("DELETE FROM overrides")
            else:
                db.execute("DELETE FROM overrides WHERE tool_name = ?", (tool_name,))

    def list_overrides(self) -> list[ToolOverride]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM overrides ORDER BY tool_name").fetchall()
        return [
            ToolOverride(
                row["tool_name"],
                row["mode"],
                json.loads(row["payload_json"]),
                row["remaining_calls"],
            )
            for row in rows
        ]

    def consume_override(self, tool_name: str) -> ToolOverride | None:
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM overrides WHERE tool_name = ?", (tool_name,)
            ).fetchone()
            if row is None:
                return None
            remaining = row["remaining_calls"]
            if remaining is not None:
                if remaining <= 1:
                    db.execute("DELETE FROM overrides WHERE tool_name = ?", (tool_name,))
                else:
                    db.execute(
                        "UPDATE overrides SET remaining_calls = ? WHERE tool_name = ?",
                        (remaining - 1, tool_name),
                    )
            return ToolOverride(
                row["tool_name"],
                row["mode"],
                json.loads(row["payload_json"]),
                remaining,
            )

    # --- Tool observation log (drives behavior triggers & analysis) ---

    def record_observation(
        self,
        sim_time: datetime | str,
        tool_name: str,
        arguments: Mapping[str, Any],
        *,
        ok: bool,
        response: Mapping[str, Any],
    ) -> int:
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                """
                INSERT INTO tool_observations (sim_time, tool_name, arguments_json, ok, response_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    self._iso(sim_time),
                    tool_name,
                    self._encode(dict(arguments)),
                    1 if ok else 0,
                    self._encode(dict(response)),
                ),
            )
            return int(cursor.lastrowid)

    def observations(self, *, after_seq: int = 0) -> list[ToolObservation]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT * FROM tool_observations WHERE seq > ? ORDER BY seq",
                (after_seq,),
            ).fetchall()
        return [
            ToolObservation(
                seq=int(row["seq"]),
                sim_time=datetime.fromisoformat(row["sim_time"]).astimezone(UTC),
                tool_name=row["tool_name"],
                arguments=json.loads(row["arguments_json"]),
                ok=bool(row["ok"]),
                response=json.loads(row["response_json"]),
            )
            for row in rows
        ]

    def actions(self) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM world_actions ORDER BY seq").fetchall()
        return [
            {
                "seq": int(row["seq"]),
                "sim_time": row["sim_time"],
                "action_type": row["action_type"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    # --- Snapshot / Reset ---

    def export_state(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            return {
                "ci_runs": [dict(r) for r in db.execute("SELECT * FROM ci_runs ORDER BY run_id")],
                "mail_messages": [dict(r) for r in db.execute("SELECT * FROM mail_messages ORDER BY mail_id")],
                "kv_items": [dict(r) for r in db.execute("SELECT * FROM kv_items ORDER BY namespace, item_key")],
                "overrides": [dict(r) for r in db.execute("SELECT * FROM overrides ORDER BY tool_name")],
            }

    def restore_state(self, state: Mapping[str, Any]) -> None:
        with closing(self._connect()) as db, db:
            for table in ("ci_runs", "mail_messages", "kv_items", "overrides", "tool_observations", "world_actions"):
                db.execute(f"DELETE FROM {table}")
            for row in state.get("ci_runs", ()):
                db.execute(
                    "INSERT INTO ci_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row["run_id"], row["repo"], row["branch"], row["commit_sha"],
                        row["status"], row["summary"], row["log_text"], row["visible_at"],
                        row["updated_at"], row["metadata_json"],
                    ),
                )
            for row in state.get("mail_messages", ()):
                db.execute(
                    "INSERT INTO mail_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row["mail_id"], row["folder"], row["sender"], row["subject"],
                        row["body"], row["visible_at"], row["is_read"], row["metadata_json"],
                    ),
                )
            for row in state.get("kv_items", ()):
                db.execute(
                    "INSERT INTO kv_items VALUES (?, ?, ?, ?, ?)",
                    (
                        row["namespace"], row["item_key"], row["value_json"],
                        row["visible_at"], row["updated_at"],
                    ),
                )
            for row in state.get("overrides", ()):
                db.execute(
                    "INSERT INTO overrides VALUES (?, ?, ?, ?)",
                    (
                        row["tool_name"], row["mode"], row["payload_json"], row["remaining_calls"],
                    ),
                )
