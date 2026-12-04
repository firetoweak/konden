"""Upgrade the application vocabulary in existing session databases before workers start.

Only machine-owned protocol fields change. Event order, command identity, user text,
model output, and the outcome of interrupted work retain their original meaning.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

from konden.assistant.host.session_store import SessionStore
from konden.runtime.codec import decode_payload, delivery_fingerprint, encode_payload
from konden.runtime.events import EventDraft

_TOOLS = {
    "delegate": "start_subtask",
    "instruct_subagent": "instruct_subtask",
    "list_subagents": "list_subtasks",
    "reclaim": "stop_subtask",
}
_FACTS = {f"subagent.{name}": f"subtask.{name}" for name in (
    "task", "instruction", "reply", "closed", "return", "finish_requested",
    "finish_pause_requested", "finish_blocked", "bot_context", "worktree",
)}


def _upgrade_effect(effect: dict) -> bool:
    if effect["type"] != "invoke_tool" or effect["name"] not in _TOOLS:
        return False
    old = effect["name"]
    effect["name"] = _TOOLS[old]
    args = dict(effect["arguments"])
    if old == "delegate" and "handoff" not in args and isinstance(args.get("task"), str):
        # Before explicit handoffs, the task itself was the whole briefing.
        effect["arguments"].append(["handoff", args["task"]])
    return True


def _creation_position(store: SessionStore, task: dict) -> int:
    path = store.require(task["parent_session_id"])
    with closing(sqlite3.connect(path)) as parent:
        row = parent.execute(
            "SELECT e.sequence FROM commands c JOIN events e ON e.event_id=c.issued_event_id "
            "WHERE c.session_id=? AND c.command_id=?",
            (task["parent_session_id"], task["delegate_command_id"]),
        ).fetchone()
    if row is None:
        raise ValueError("子任务缺少对应的主线创建记录")
    return row[0]


def _upgraded_fields(store: SessionStore, row: sqlite3.Row) -> tuple | None:
    kind = row["event_type"]
    data = json.loads(row["payload_json"])
    source, identity = row["delivery_source"], row["delivery_id"]
    if kind == "step.committed":
        step = data["step"]
        changed = False
        for effect in (*step["decision"]["command_requests"], *(c["effect"] for c in step["commands"])):
            if _upgrade_effect(effect):
                changed = True
        if not changed:
            return None
    else:
        old = data["fact_type"]
        if old not in _FACTS or source not in {"subagent", "subagent.bot_context"}:
            return None
        data["fact_type"] = _FACTS[old]
        source = "subtask" if source == "subagent" else "subtask.bot_context"
        if identity.startswith(old + ":"):
            identity = _FACTS[old] + identity[len(old):]
        task = data["data"]
        if old == "subagent.task" and "handoff" not in task and "parent_upto" not in task:
            task.update(handoff=task["task"], parent_upto=_creation_position(store, task))
    payload = decode_payload(kind, row["schema_version"], json.dumps(data))
    _, encoded = encode_payload(payload)
    fingerprint = row["delivery_fingerprint"]
    if source is not None:
        fingerprint = delivery_fingerprint(EventDraft(
            row["event_id"], row["session_id"], payload, datetime.fromisoformat(row["occurred_at"]),
            row["causation_id"], row["correlation_id"], row["schema_version"],
            tuple(json.loads(row["artifact_refs_json"])),
        ))
    return encoded, source, identity, fingerprint, row["event_id"]


def _archive_original(db: sqlite3.Connection, path: Path) -> None:
    archive = path.with_name("journal.before-subtasks.sqlite")
    if archive.is_file():
        return
    staging = archive.with_suffix(".tmp")
    with closing(sqlite3.connect(staging)) as copy:
        db.backup(copy)
    staging.replace(archive)


def upgrade_subtask_journals(store: SessionStore) -> None:
    # The host holds the data-root lock. A crash before the marker retries only old names.
    marker = store.root / ".subtask-format-v1"
    if marker.exists():
        return
    for path in store.journals():
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT * FROM events WHERE (event_type='domain.fact.committed' "
                "AND delivery_source IN ('subagent','subagent.bot_context')) OR "
                "(event_type='step.committed' AND (payload_json LIKE '%delegate%' "
                "OR payload_json LIKE '%subagent%' OR payload_json LIKE '%reclaim%'))"
            )
            changed = False
            for row in rows:
                updated = _upgraded_fields(store, row)
                if updated is not None:
                    if not changed:
                        _archive_original(db, path)
                    changed = True
                    db.execute("UPDATE events SET payload_json=?, delivery_source=?, delivery_id=?, "
                               "delivery_fingerprint=? WHERE event_id=?", updated)
            if changed:
                db.execute("DELETE FROM checkpoints")
    marker.touch(exist_ok=False)
