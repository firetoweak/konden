"""Recorded model exchanges shared by decision making and execution trace."""

from __future__ import annotations

from contextlib import closing
from hashlib import sha256
from itertools import batched
import json
from pathlib import Path
import re
import sqlite3
from typing import Protocol
from uuid import uuid4
import zlib

from konden.assistant.context.tool_view import public_arguments, public_extensions
from konden.runtime.clock import utc_now
from konden.runtime.events import DeliveryIdentity, DomainFactCommitted, EventDraft

MODEL_RESPONSE_REJECTED = "assistant.model_response_rejected"
TRACE_SCHEMA = "decision-replay-manifest/v3"
KEYFRAME_INTERVAL = 64
_SQL_BATCH = 500
_ZLIB_LEVEL = 6
_TRACE_ID_PATTERN = re.compile(r"^trc_[0-9a-f]{32}$")


class ModelTraceNotFoundError(LookupError):
    pass


def is_valid_trace_id(value: object) -> bool:
    return type(value) is str and _TRACE_ID_PATTERN.fullmatch(value) is not None


def _require_trace_id(trace_id: str) -> None:
    if not is_valid_trace_id(trace_id):
        raise ValueError("trace_id 格式无效")


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _common_prefix_len(left: list[str], right: list[str]) -> int:
    limit = min(len(left), len(right))
    index = 0
    while index < limit and left[index] == right[index]:
        index += 1
    return index


class ModelTraceStore(Protocol):
    def save(self, manifest: dict[str, object]) -> str:
        ...

    def load(self, trace_id: str) -> dict[str, object]:
        ...

    def load_response(self, trace_id: str) -> dict[str, object]:
        ...


class ModelTraceGateway(Protocol):
    def for_session(self, session_id: str) -> ModelTraceStore:
        ...


class SqliteModelTraceStore:
    """Content-addressed, prefix-delta model trace store for one session."""

    def __init__(self, path: Path, *, create: bool = True) -> None:
        self._path = path.resolve()
        self._last: tuple[str, list[str], int] | None = None
        if not create:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=5.0)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS blobs (
                    sha256 TEXT PRIMARY KEY,
                    data   BLOB NOT NULL
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS exchanges (
                    seq            INTEGER PRIMARY KEY AUTOINCREMENT,
                    id             TEXT NOT NULL UNIQUE,
                    base_id        TEXT,
                    prefix_len     INTEGER NOT NULL,
                    appended_refs  TEXT NOT NULL,
                    tools_ref      TEXT,
                    model          TEXT NOT NULL,
                    tool_choice    TEXT NOT NULL,
                    projector      TEXT NOT NULL,
                    decision_basis TEXT NOT NULL,
                    response_json  TEXT NOT NULL,
                    usage_json     TEXT NOT NULL
                );
            """)

    def save(self, manifest: dict[str, object]) -> str:
        request = manifest["request"]
        if not isinstance(request, dict):
            raise TypeError("manifest request 必须是 dict")
        messages = request["messages"]
        if not isinstance(messages, list):
            raise TypeError("manifest request.messages 必须是 list")
        tools = request["tools"]

        cur_refs: list[str] = []
        raw_by_hash: dict[str, bytes] = {}
        for message in messages:
            raw = _canonical_bytes(message)
            digest = sha256(raw).hexdigest()
            cur_refs.append(digest)
            raw_by_hash.setdefault(digest, raw)

        tools_ref: str | None = None
        if tools is not None:
            raw_tools = _canonical_bytes(tools)
            tools_ref = sha256(raw_tools).hexdigest()
            raw_by_hash.setdefault(tools_ref, raw_tools)

        trace_id = f"trc_{uuid4().hex}"
        with closing(sqlite3.connect(self._path, timeout=5.0)) as db, db:
            latest = db.execute("SELECT id FROM exchanges ORDER BY seq DESC LIMIT 1").fetchone()
            if latest is None:
                prev_state = None
            elif self._last is not None and self._last[0] == latest[0]:
                prev_state = self._last
            else:
                refs, depth = self._resolve_refs_with_depth(db, latest[0])
                prev_state = (latest[0], refs, depth)

            if prev_state is not None:
                prev_id, prev_refs, prev_depth = prev_state
                prefix_len = _common_prefix_len(prev_refs, cur_refs)
                if prefix_len > 0 and prev_depth + 1 < KEYFRAME_INTERVAL:
                    base_id: str | None = prev_id
                    appended_refs = cur_refs[prefix_len:]
                    chain_depth = prev_depth + 1
                else:
                    base_id = None
                    prefix_len = 0
                    appended_refs = cur_refs
                    chain_depth = 0
            else:
                base_id = None
                prefix_len = 0
                appended_refs = cur_refs
                chain_depth = 0

            needed = set(appended_refs)
            if tools_ref is not None:
                needed.add(tools_ref)
            existing = self._existing_hashes(db, needed)
            missing = needed - existing
            if missing:
                db.executemany(
                    "INSERT OR IGNORE INTO blobs (sha256, data) VALUES (?, ?)",
                    ((digest, zlib.compress(raw_by_hash[digest], _ZLIB_LEVEL)) for digest in missing),
                )

            db.execute(
                """
                INSERT INTO exchanges (
                    id, base_id, prefix_len, appended_refs, tools_ref,
                    model, tool_choice, projector, decision_basis, response_json, usage_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    base_id,
                    prefix_len,
                    json.dumps(appended_refs, separators=(",", ":")),
                    tools_ref,
                    request["model"],
                    request["tool_choice"],
                    request["projector"],
                    json.dumps(manifest["decision_basis"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    json.dumps(manifest["response"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    json.dumps(manifest["usage"], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                ),
            )
        self._last = (trace_id, cur_refs, chain_depth)
        return trace_id

    def load(self, trace_id: str) -> dict[str, object]:
        _require_trace_id(trace_id)
        if not self._path.is_file():
            raise ModelTraceNotFoundError(trace_id)
        with closing(sqlite3.connect(f"{self._path.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute(
                """
                SELECT tools_ref, model, tool_choice, projector, decision_basis, response_json, usage_json
                FROM exchanges WHERE id=?
                """,
                (trace_id,),
            ).fetchone()
            if row is None:
                raise ModelTraceNotFoundError(trace_id)
            tools_ref, model, tool_choice, projector, basis_json, response_json, usage_json = row
            message_refs, _ = self._resolve_refs_with_depth(db, trace_id)
            hashes = set(message_refs)
            if tools_ref is not None:
                hashes.add(tools_ref)
            raw_blobs = self._fetch_blobs(db, hashes)

        decoded = {digest: json.loads(zlib.decompress(blob).decode("utf-8")) for digest, blob in raw_blobs.items()}
        return {
            "schema": TRACE_SCHEMA,
            "decision_basis": json.loads(basis_json),
            "request": {
                "projector": projector,
                "model": model,
                "messages": [decoded[digest] for digest in message_refs],
                "tools": None if tools_ref is None else decoded[tools_ref],
                "tool_choice": tool_choice,
            },
            "response": json.loads(response_json),
            "usage": json.loads(usage_json),
        }

    def load_response(self, trace_id: str) -> dict[str, object]:
        _require_trace_id(trace_id)
        if not self._path.is_file():
            raise ModelTraceNotFoundError(trace_id)
        with closing(sqlite3.connect(f"{self._path.as_uri()}?mode=ro", uri=True)) as db:
            row = db.execute("SELECT response_json FROM exchanges WHERE id=?", (trace_id,)).fetchone()
        if row is None:
            raise ModelTraceNotFoundError(trace_id)
        return json.loads(row[0])

    def _existing_hashes(self, db: sqlite3.Connection, hashes: set[str]) -> set[str]:
        found: set[str] = set()
        for chunk in batched(hashes, _SQL_BATCH, strict=False):
            placeholders = ",".join("?" * len(chunk))
            rows = db.execute(f"SELECT sha256 FROM blobs WHERE sha256 IN ({placeholders})", chunk)
            found.update(row[0] for row in rows)
        return found

    def _fetch_blobs(self, db: sqlite3.Connection, hashes: set[str]) -> dict[str, bytes]:
        blobs: dict[str, bytes] = {}
        for chunk in batched(hashes, _SQL_BATCH, strict=False):
            placeholders = ",".join("?" * len(chunk))
            rows = db.execute(f"SELECT sha256, data FROM blobs WHERE sha256 IN ({placeholders})", chunk)
            blobs.update(rows)
        if len(blobs) != len(hashes):
            raise ValueError("incomplete model trace blobs")
        return blobs

    def _resolve_refs_with_depth(self, db: sqlite3.Connection, exchange_id: str) -> tuple[list[str], int]:
        chain: list[tuple[int, list[str]]] = []
        seen: set[str] = set()
        current: str | None = exchange_id
        while current is not None:
            if current in seen:
                raise ValueError("corrupt model trace chain: cycle detected")
            seen.add(current)
            row = db.execute(
                "SELECT base_id, prefix_len, appended_refs FROM exchanges WHERE id=?",
                (current,),
            ).fetchone()
            if row is None:
                if current == exchange_id:
                    raise ModelTraceNotFoundError(exchange_id)
                raise ValueError(f"incomplete model trace chain: missing {current}")
            base_id, prefix_len, appended_json = row
            appended = json.loads(appended_json)
            if type(prefix_len) is not int or prefix_len < 0 or (base_id is None and prefix_len != 0):
                raise ValueError("corrupt model trace prefix_len")
            if not isinstance(appended, list):
                raise ValueError("corrupt model trace appended_refs")
            chain.append((prefix_len, appended))
            current = base_id

        refs: list[str] = []
        for prefix_len, appended in reversed(chain):
            if prefix_len > len(refs):
                raise ValueError("corrupt model trace: prefix_len exceeds base")
            refs = refs[:prefix_len] + appended
        return refs, len(chain) - 1


class SqliteModelTraceGateway:
    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        self._stores: dict[str, SqliteModelTraceStore] = {}

    def for_session(self, session_id: str) -> SqliteModelTraceStore:
        store = self._stores.get(session_id)
        if store is None:
            store = SqliteModelTraceStore(self._session_path(session_id))
            self._stores[session_id] = store
        return store

    def existing_session(self, session_id: str) -> SqliteModelTraceStore:
        return SqliteModelTraceStore(self._session_path(session_id), create=False)

    def _session_path(self, session_id: str) -> Path:
        drawer = sha256(session_id.encode("utf-8")).hexdigest()
        return self._root / drawer / "model_trace.sqlite"


def model_manifest(frame, model, messages, tools, tool_choice, result):
    usage = result.usage
    response = result.response
    return {
        "schema": TRACE_SCHEMA,
        "decision_basis": {
            "trigger_event_ids": list(frame.trigger_event_ids),
            "decision_cursor": frame.decision_cursor,
            "basis_state_version": frame.basis_state_version,
            "observed_journal_position": frame.observed_journal_position,
        },
        "request": {
            "projector": "model-context/v1",
            "model": model,
            "messages": messages,
            "tools": tools,
            "tool_choice": tool_choice,
        },
        "response": {
            "content": response.content,
            "calls": [
                {"id": call.id, "name": call.name, "arguments": public_arguments(call.name, call.arguments)}
                for call in response.calls
            ],
            "message_extensions": public_extensions(response.message_extensions),
        },
        "usage": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_input_tokens": usage.cached_input_tokens,
            "cache_write_input_tokens": usage.cache_write_input_tokens,
        },
    }


def save_model_manifest(gateway: ModelTraceGateway, session_id: str, manifest: dict[str, object]) -> str:
    return gateway.for_session(session_id).save(manifest)


async def record_rejected_response(
    journal,
    gateway: ModelTraceGateway,
    frame,
    manifest: dict[str, object],
    *,
    correcting: bool,
) -> None:
    session_id = frame.state.session_id
    ref = save_model_manifest(gateway, session_id, manifest)
    exchange_id = uuid4().hex
    await journal.accept_delivery(EventDraft(
        event_id=f"event_{exchange_id}",
        session_id=session_id,
        payload=DomainFactCommitted(MODEL_RESPONSE_REJECTED, {
            "usage": manifest["usage"],
            "correcting": correcting,
        }),
        occurred_at=utc_now(),
        causation_id=frame.trigger_event.event_id,
        artifact_refs=(ref,),
        delivery=DeliveryIdentity(MODEL_RESPONSE_REJECTED, exchange_id),
    ))
