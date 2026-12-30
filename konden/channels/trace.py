"""Bounded, read-only projections of committed session events for the local inspector."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import sqlite3
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from konden.assistant.artifacts import FileArtifactStore
from konden.assistant.attachments import AttachmentGateway, is_image_attachment_id
from konden.assistant.host.dreams import WAKE_LABELS
from konden.assistant.host.session_store import journal_path
from konden.assistant.model_trace import (
    MODEL_RESPONSE_REJECTED,
    ModelTraceNotFoundError,
    SqliteModelTraceStore,
    is_valid_trace_id,
)
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.paths import KondenHome

_PAGE = 96
_MAX = 2**63 - 1
Position = Annotated[int, Query(gt=0, le=_MAX)]
Trail = Annotated[str, Query(max_length=320, pattern=r"^((self|[1-9][0-9]{0,17})(\.[1-9][0-9]{0,17})*)?$")]


def _open(root, session):
    path = journal_path(root, session)
    if not path.parent.exists():
        raise HTTPException(404, "未找到这条会话")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def _event(db, session, seq):
    row = db.execute("SELECT * FROM events WHERE session_id=? AND sequence=?", (session, seq)).fetchone()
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
    if value.get("code") == "DELEGATED" and value["data"]["address"] == f"{row['session_id']}/{command}":
        return value["data"]["address"]
    return None


def _session(root, trail):
    segments = trail.split(".") if trail else []
    session = segments.pop(0) if segments and segments[0] == "self" else MAIN_SESSION_ID
    for seq in segments:
        with _open(root, session) as db:
            row = _event(db, session, int(seq))
            session = _child(row, json.loads(row["payload_json"]))
            if session is None:
                raise HTTPException(404, "没有对应的子轨迹")
    return session


def _time(row):
    return datetime.fromisoformat(row["occurred_at"]).timestamp()


def _preview(value):
    return " ".join(value[:160].split()) if isinstance(value, str) else ""


def _argument_preview(arguments):
    for key in (
        "text",
        "brief",
        "task",
        "purpose",
        "command",
        "query",
        "path",
        "url",
        "pattern",
        "target",
        "toolset_id",
        "skill_id",
    ):
        if text := _preview(arguments.get(key)):
            return text
    return ""


def _external_agent(outcome):
    if not outcome or outcome["status"] != "succeeded":
        return None
    value = outcome["value"]
    if not isinstance(value, dict) or value.get("code") != "EXTERNAL_ACCEPTED":
        return None
    data = value.get("data")
    return _preview(data.get("agent")) if isinstance(data, dict) else None


def _result_preview(outcome):
    if not outcome:
        return ""
    value = outcome["value"]
    if outcome["error_message"] or not isinstance(value, dict):
        return _preview(outcome["error_message"] or value)
    data = value.get("data")
    if isinstance(data, dict):
        for name in ("stderr", "stdout", "content", "preview", "path"):
            item = data.get(name)
            if text := _preview(item.get("content") if isinstance(item, dict) else item):
                return text
    return _preview(value.get("error")) or _preview(value.get("code"))


def _call(db, command, issued, *, detail=False):
    # The canonical outcome may be on another page. Never pair by adjacency.
    key = command["command_id"]
    row = db.execute(
        """
        SELECT e.* FROM commands c JOIN events e ON e.event_id=c.canonical_outcome_event_id
        WHERE c.command_id=?
    """,
        (key,),
    ).fetchone()
    payload = json.loads(row["payload_json"]) if row else None
    outcome = payload["outcome"] if row else None
    attempts = db.execute(
        """
        SELECT a.attempt_id, a.attempt_number, d.occurred_at, t.event_type
        FROM attempts a JOIN events d ON d.event_id=a.dispatch_event_id
        LEFT JOIN events t ON t.event_id=a.terminal_event_id
        WHERE a.command_id=? ORDER BY a.attempt_number
    """,
        (key,),
    ).fetchall()
    dispatch = (
        next((a for a in attempts if a["attempt_id"] == payload["attempt_id"]), None)
        if row
        else (attempts[-1] if attempts else None)
    )
    start = _time(dispatch) if dispatch else None
    end = _time(row) if row else None
    args = dict(command["effect"]["arguments"])
    if detail:
        return {
            "kind": "tool",
            "arguments": args,
            "outcome": outcome,
            "issued_at": issued,
            "dispatched_at": start,
            "received_at": end,
            "attempts": [
                {
                    "number": a["attempt_number"],
                    "at": _time(a),
                    "phase": "orphaned"
                    if a["event_type"] == "command.attempt.orphaned"
                    else "terminal"
                    if a["event_type"]
                    else "unknown",
                }
                for a in attempts
            ],
        }
    status = "unknown" if attempts else "pending"
    if outcome:
        status = outcome["status"]
        if status == "rejected":
            status = "failed"
        elif status == "succeeded":
            value = outcome["value"]
            status = "failed" if isinstance(value, dict) and value.get("ok") is False else "passed"
    branch = str(row["sequence"]) if row and _child(row, payload) else None
    external = _external_agent(outcome)
    return {
        "start": start or issued,
        "end": end if dispatch else None,
        "status": status,
        "preview": _argument_preview(args),
        "result": _result_preview(outcome),
    }, branch, external


def _triggers(db, step, *, include_text=False):
    columns = "sequence, occurred_at, event_type" + (", payload_json" if include_text else "")
    return [
        db.execute(
            f"SELECT {columns} FROM events WHERE event_id=?",
            (key,),
        ).fetchone()
        for key in step["trigger_event_ids"]
    ]


def _entries(db, row, payload):
    seq = row["sequence"]
    at = _time(row)

    def entry(kind, title, *, start=at, suffix="", **fields):
        return dict(
            id=f"{kind}:{seq}{suffix}",
            sequence=seq,
            kind=kind,
            title=title,
            at=at,
            start=start,
            **fields,
        )

    fact = payload.get("fact_type")
    if row["event_type"] == "user.message.received":
        yield entry("user", "用户消息", preview=_preview(payload["content"]), on_axis=True)
    elif row["event_type"] == "step.committed":
        step = payload["step"]
        triggers = _triggers(db, step)
        users = [r["sequence"] for r in triggers if r["event_type"] == "user.message.received"]
        yield entry(
            "input",
            "模型输入",
            start=max(map(_time, triggers)),
            user=bool(users),
            users=users,
        )
        meta = payload["decision_metadata"] or {}
        preview = _preview(step["decision"]["content"]) or (
            "仅工具调用" if step["commands"] else "无文本内容"
        )
        yield entry("model", "模型决策", preview=preview, usage=meta.get("model_usage"))
        for i, command in enumerate(step["commands"]):
            call, branch, external = _call(db, command, at)
            name = command["effect"]["name"]
            yield entry("tool", name, command=i, suffix=f":{i}", **call)
            if branch:
                yield entry(
                    "subtask",
                    "分身",
                    start=call["start"],
                    suffix=f":{i}",
                    branch=branch,
                    preview=call["preview"],
                )
            elif external:
                yield entry(
                    "subtask",
                    external,
                    start=call["start"],
                    suffix=f":{i}",
                    target=f"tool:{seq}:{i}",
                    preview=call["preview"],
                )
    elif fact == MODEL_RESPONSE_REJECTED:
        data = payload["data"]
        title = "缺少工具调用 · 将纠正一次" if data["correcting"] else "缺少工具调用"
        yield entry("input", title)
        yield entry(
            "model",
            title,
            status="failed",
            preview="模型只返回正文",
            usage=data["usage"],
        )
    elif fact == "assistant.catalog":
        yield entry(
            "catalog",
            "工具目录",
            preview=f"{len(payload['data']['toolsets'])} 个工具集",
        )
    elif fact in ("compact.handoff_created", "compact.window_rolled_over"):
        data = payload["data"]
        yield entry(
            "compact",
            "摘要归档" if "reader" in data else "窗口切换",
            preview=f"整理至 #{data['upto']}",
        )
    elif fact not in (
        "session.directory",
        "session.workspace",
        "agent.memory",
        "bot.proactive_records",
        "external.execution.catalog",
    ):
        data = payload["data"]
        label = {
            **WAKE_LABELS,
            "session.delegated": "分身委派",
            "bot.user_message_sent": "发送消息",
            "clarification.question_sent": "向用户提问",
            "attention.note": "便签",
            "external.execution.delegated": "外部派单",
            "external.execution.input": "外部指令",
            "external.execution.started": "外部已启动",
            "external.execution.permission": "外部权限请求",
            "external.execution.decision": "外部权限决定",
            "external.execution.expired": "外部审批过期",
            "external.execution.stop": "停止外部任务",
            "external.execution.finished": "外部任务完成",
            "external.execution.unknown": "外部任务结果未知",
            "external.execution.unavailable": "外部助手不可用",
        }
        yield entry(
            "fact",
            label.get(fact, fact),
            preview=_preview(
                data.get("text")
                or data.get("brief")
                or data.get("agent_name")
                or data.get("task")
                or data.get("purpose")
            ),
        )


def _page(root, session, before, anchor):
    with _open(root, session) as db:
        db.execute("BEGIN")
        last = (
            db.execute("SELECT max(sequence) FROM events WHERE session_id=?", (session,)).fetchone()[0] or 0
        )
        end = min(before - 1, last) if before else last
        focus = None
        if anchor:
            row = db.execute(
                "SELECT sequence FROM events WHERE event_id=? AND session_id=?",
                (anchor, session),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "未找到这条消息")
            focus = row[0]
            end = min(focus + _PAGE // 2, last)
        first = max(1, end - _PAGE + 1)
        rows = db.execute(
            """
            SELECT sequence, occurred_at, event_type, payload_json FROM events
            WHERE session_id=? AND sequence BETWEEN ? AND ?
            AND event_type IN ('user.message.received','step.committed','domain.fact.committed')
            ORDER BY sequence
        """,
            (session, first, end),
        )
        entries = [item for row in rows for item in _entries(db, row, json.loads(row["payload_json"]))]
    return {
        "entries": entries,
        "first": first,
        "end": end,
        "last": last,
        "focus": focus,
    }


def _trace_store(root, session):
    return SqliteModelTraceStore(journal_path(root, session).parent / "model_trace.sqlite", create=False)


def _trace_ref(refs):
    return next((ref for ref in refs if is_valid_trace_id(ref)), None)


def _detail(root, session, seq, command=None, *, archive=False):
    with _open(root, session) as db:
        row = _event(db, session, seq)
        refs = json.loads(row["artifact_refs_json"])
        payload = json.loads(row["payload_json"])
        fact = payload.get("fact_type")
        step = payload.get("step")
        if archive:
            if fact == "compact.handoff_created":
                ref = payload["data"]["artifact"]
                return ("artifact", FileArtifactStore(journal_path(root, session).parent / "artifacts", create=False), ref)
            if step or fact == MODEL_RESPONSE_REJECTED:
                ref = _trace_ref(refs)
                if ref is None:
                    raise HTTPException(404, "此记录没有模型请求存档")
                try:
                    return ("manifest", _trace_store(root, session).load(ref))
                except ModelTraceNotFoundError:
                    raise HTTPException(404, "此记录没有模型请求存档") from None
            raise HTTPException(404, "此记录没有模型请求存档")
        if command is not None:
            if not step or command >= len(step["commands"]):
                raise HTTPException(404, "未找到这次调用")
            return _call(db, step["commands"][command], _time(row), detail=True)
        if step or fact == MODEL_RESPONSE_REJECTED:
            ref = _trace_ref(refs)
            response = _trace_store(root, session).load_response(ref) if ref is not None else None
            triggers = (
                []
                if ref is not None or not step
                else [
                    {
                        "sequence": t["sequence"],
                        "kind": t["event_type"],
                        "text": json.loads(t["payload_json"]).get("content"),
                    }
                    for t in _triggers(db, step, include_text=True)
                ]
            )
            return {
                "archive": ref is not None,
                "response": response,
                "triggers": triggers,
                "decision": step["decision"] if step and ref is None else None,
            }
        if row["event_type"] == "user.message.received":
            return {
                "kind": "user",
                "text": payload["content"],
                "images": [r for r in refs if is_image_attachment_id(r)],
            }
        if fact == "assistant.catalog":
            return {"kind": "catalog", "catalog": payload["data"]}
        if fact in ("compact.handoff_created", "compact.window_rolled_over"):
            data = payload["data"]
            return {
                "kind": "compact",
                "upto": data["upto"],
                "published": "reader" not in data,
            }
        source = db.execute(
            "SELECT issued.sequence FROM commands JOIN events issued ON issued.event_id=commands.issued_event_id "
            "WHERE commands.command_id=?",
            (row["causation_id"] or row["delivery_id"],),
        ).fetchone()
        return {
            "kind": "fact",
            "data": payload["data"],
            "model": source[0] if source else None,
        }


def _image(root, session, ref):
    store = AttachmentGateway(root).for_session(session)
    if not is_image_attachment_id(ref) or not store.owns(ref):
        raise HTTPException(404, "未找到图片")
    return FileResponse(store.path(ref), media_type=store.inspect(ref).mime)


def mount_trace(app: FastAPI, home: KondenHome):
    # The executor starts its only thread on demand. Keep JSON encoding off the host loop.
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace")

    async def query(reader, trail, *args, archive=False):
        def read():
            root = home.runtime_sessions_root.resolve()
            session = _session(root, trail)
            if archive:
                return reader(root, session, *args, archive=True)
            result = reader(root, session, *args)
            return result if isinstance(result, FileResponse) else JSONResponse(result)

        return await asyncio.get_running_loop().run_in_executor(pool, read)

    @app.get("/api/trace")
    async def page(
        trail: Trail = "",
        before: Position | None = None,
        anchor: Annotated[str | None, Query(max_length=256)] = None,
    ):
        return await query(_page, trail, before, anchor)

    @app.get("/api/trace/detail")
    async def detail(
        seq: Position,
        trail: Trail = "",
        command: Annotated[int | None, Query(ge=0)] = None,
    ):
        return await query(_detail, trail, seq, command)

    @app.get("/api/trace/image")
    async def image(ref: Annotated[str, Query(max_length=80)], trail: Trail = ""):
        return await query(_image, trail, ref)

    @app.get("/api/trace/archive")
    async def archive(seq: Position, trail: Trail = ""):
        loaded = await query(_detail, trail, seq, archive=True)
        if loaded[0] == "manifest":
            return JSONResponse(loaded[1])
        _, artifacts, ref = loaded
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
