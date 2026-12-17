"""Bounded, read-only projections of committed session events for the local inspector."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse

from konden.assistant.artifacts import FileArtifactStore
from konden.assistant.host.session_store import journal_path
from konden.assistant.model_trace import MODEL_RESPONSE_REJECTED
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.paths import KondenHome

_PAGE = 48
_MAX = 2**63 - 1
Position = Annotated[int, Query(gt=0, le=_MAX)]
Trail = Annotated[str, Query(max_length=320, pattern=r"^([1-9][0-9]{0,17}(\.[1-9][0-9]{0,17})*)?$")]


def _open(root, session):
    path = journal_path(root, session)
    if not path.parent.exists():
        raise HTTPException(404, "未找到这条会话")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def _event(db, session, seq):
    row = db.execute(
        "SELECT * FROM events WHERE session_id=? AND sequence=?", (session, seq)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "未找到这条执行记录")
    return row


def _child(row, payload):
    if row["event_type"] != "command.outcome.received":
        return None
    outcome = payload["outcome"]
    value = outcome["value"]
    if outcome["status"] != "succeeded" or not isinstance(value, dict):
        return None
    command = payload["command_id"]
    if value.get("code") == "FORKED" and value["data"]["address"] == f"{row['session_id']}/{command}":
        return value["data"]["address"]
    if value.get("code") == "DREAM_STARTED" and value["data"]["session"] == f"dream/{command}":
        return value["data"]["session"]
    return None


def _session(root, trail):
    session = MAIN_SESSION_ID
    for seq in trail.split(".") if trail else ():
        with _open(root, session) as db:
            row = _event(db, session, int(seq))
            session = _child(row, json.loads(row["payload_json"]))
            if session is None:
                raise HTTPException(404, "没有对应的子轨迹")
    return session


# Seek by the existing (session_id, sequence) index. Only return compact labels.
# A dispatch and its outcome may be on different pages. Resolve the issuing step by ID.
_ROWS = """
WITH page AS MATERIALIZED (
    SELECT event_id, sequence AS seq, occurred_at AS at, event_type AS kind,
           json_extract(payload_json,'$.fact_type') AS fact,
           json_extract(payload_json,'$.command_id') AS command,
           json_extract(payload_json,'$.outcome.status') AS status,
           substr(coalesce(json_extract(payload_json,'$.content'),
                           json_extract(payload_json,'$.data.text'),
                           json_extract(payload_json,'$.step.commands[0].effect.name')),1,80) AS preview
    FROM events WHERE session_id=? AND sequence<=? ORDER BY sequence DESC LIMIT ?
)
SELECT page.*, issued.sequence AS model, started.occurred_at AS started,
       (SELECT json_extract(value,'$.effect.name') FROM json_each(issued.payload_json,'$.step.commands')
        WHERE json_extract(value,'$.command_id')=page.command) AS tool
FROM page LEFT JOIN commands ON commands.command_id=page.command
LEFT JOIN events issued ON issued.event_id=commands.issued_event_id
LEFT JOIN attempts ON attempts.terminal_event_id=page.event_id
LEFT JOIN events started ON started.event_id=attempts.dispatch_event_id
ORDER BY seq
"""


def _page(root, session, before, anchor):
    with _open(root, session) as db:
        end = before - 1 if before else _MAX
        focus = None
        if anchor:
            row = db.execute("SELECT sequence FROM events WHERE event_id=? AND session_id=?",
                             (anchor, session)).fetchone()
            if row is None:
                raise HTTPException(404, "未找到这条消息")
            focus = row[0]
            end = focus + _PAGE // 2
        rows = [dict(row) for row in db.execute(_ROWS, (session, end, _PAGE))]
        last = db.execute("SELECT max(sequence) FROM events WHERE session_id=?", (session,)).fetchone()[0]
    return {"rows": rows, "last": last, "focus": focus, "session": session}


def _detail(root, session, seq, *, archive=False):
    with _open(root, session) as db:
        row = _event(db, session, seq)
        refs = json.loads(row["artifact_refs_json"])
        payload = json.loads(row["payload_json"])
        model = row["event_type"] == "step.committed" or payload.get("fact_type") == MODEL_RESPONSE_REJECTED
        if archive:
            if not model or not refs:
                raise HTTPException(404, "此记录没有模型请求存档")
            return FileArtifactStore(journal_path(root, session).parent / "artifacts", create=False), refs[0]
        source = db.execute(
            "SELECT issued.sequence FROM commands JOIN events issued ON issued.event_id=commands.issued_event_id "
            "WHERE commands.command_id=?", (row["causation_id"] or row["delivery_id"],)
        ).fetchone()
    return {"payload": payload, "archive": model and bool(refs), "child": _child(row, payload),
            "model": source[0] if source else None, "id": row["event_id"]}


def mount_trace(app: FastAPI, home: KondenHome):
    # The executor starts its only thread on demand. Keep JSON encoding off the host loop.
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace")

    async def query(reader, trail, *args, archive=False):
        def read():
            root = home.runtime_sessions_root.resolve()
            session = _session(root, trail)
            if archive:
                return reader(root, session, *args, archive=True)
            return JSONResponse(reader(root, session, *args))

        return await asyncio.get_running_loop().run_in_executor(pool, read)

    @app.get("/api/trace")
    async def page(trail: Trail = "", before: Position | None = None,
                   anchor: Annotated[str | None, Query(max_length=256)] = None):
        return await query(_page, trail, before, anchor)

    @app.get("/api/trace/detail")
    async def detail(seq: Position, trail: Trail = ""):
        return await query(_detail, trail, seq)

    @app.get("/api/trace/archive")
    async def archive(seq: Position, trail: Trail = ""):
        artifacts, ref = await query(_detail, trail, seq, archive=True)
        loop = asyncio.get_running_loop()

        def block(offset):
            part = artifacts.read(ref, offset, 131072)
            return part.content.encode(), part.next_offset

        async def chunks():
            # Release the database before sending each chunk. Never reconstruct or re-encode JSON.
            offset = 0
            while offset is not None:
                data, offset = await loop.run_in_executor(pool, block, offset)
                yield data

        return StreamingResponse(chunks(), media_type="application/json")

    return pool
