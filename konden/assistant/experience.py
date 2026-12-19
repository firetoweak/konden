"""Read-only windows into the original Session journals."""
import json

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.clarification import QUESTION_SENT, question_text, questions_by_id
from konden.assistant.context.memory import MEMORY_FACTS
from konden.assistant.context.projection import visible_fact
from konden.assistant.control import project_control
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.event_workers import is_event_worker
from konden.assistant.host.inbox import INBOX_BATCH_FACT
from konden.assistant.host.session_store import SessionStore
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    ToolBinding,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value

DREAM = "dream/"
REVIEW = "dream.review"
READ = "read_experience"
ARCHIVE_SESSION = "archive_session"

ARCHIVE_SESSION_SCHEMA = {"type": "function", "function": {
    "name": ARCHIVE_SESSION,
    "description": (
        "归档已经了结的事件工作分身（main/evt-*）。归档后该分身不再参与日常启动扫描与事件复用，"
        "后续新事件会另起干净分身；原历史记录仍可用 read_experience 回查。"
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "required": ["session", "reason"],
        "properties": {
            "session": {"type": "string", "minLength": 1, "description": "要归档的事件分身地址（如 main/evt-...）。"},
            "reason": {"type": "string", "minLength": 1, "description": "简要说明为何已了结并适合归档。"},
        },
    },
}}


def archive_session_binding(transport):
    async def handle(context, arguments):
        session = arguments.get("session")
        reason = arguments.get("reason")
        if (set(arguments) != {"session", "reason"}
                or type(session) is not str or not session.strip()
                or type(reason) is not str or not reason.strip()):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请填写非空的 session 和 reason。"}
        return await transport(ARCHIVE_SESSION, context.session_id, {
            "session": session.strip(), "reason": reason.strip(),
        })

    return ToolBinding(handle)


class ExperienceQuery(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    ref: str | None = Field(default=None, description="文档的 ref，如 D2。定位到此次修订的交流。")
    session: str | None = Field(default=None, description="目录或回查结果中的会话地址。与 ref 二选一。")
    start: int | None = Field(default=None, ge=1, description="从哪个序号开始，省略时从本次范围的开头读取。")
    end: int | None = Field(default=None, ge=1, description="截至哪个序号，包含该条。")
    resume: str | None = Field(default=None, description="全局关键词查询续读时使用 next 中的 resume。")
    query: str = Field(default="", description="可选的原文字面关键词。")
    offset: int = Field(default=0, ge=0, description="续读一条长记录时使用返回的 offset。")


def is_dream(identity):
    return identity == "self" or identity.startswith(DREAM)


def _record(event, questions, controls, inbox):
    p = event.payload
    if isinstance(p, UserMessageReceived):
        return "用户", p.content
    if isinstance(p, StepCommitted):
        calls = [{"tool": c.effect.name, "arguments": c.effect.argument_dict()} for c in p.step.commands]
        return "助手", json.dumps([p.step.decision.content, *calls], ensure_ascii=False)
    if isinstance(p, CommandOutcomeReceived):
        return "工具", json.dumps(thaw_value(p.outcome.value), ensure_ascii=False)
    if isinstance(p, DomainFactCommitted):
        if p.fact_type in MEMORY_FACTS or p.fact_type in ("assistant.catalog", "bot.proactive_records"):
            return None
        if p.fact_type == QUESTION_SENT:
            return "助手", question_text(event)
        if p.fact_type == USER_MESSAGE_SENT:
            return "助手", p.data["text"]
        if p.fact_type == INBOX_BATCH_FACT and p.data.get("has_external") and inbox is not None:
            items = inbox.external_items(event.session_id, p.data["batch_id"])
            return p.fact_type, json.dumps({"summary": thaw_value(p.data), "events": list(items)}, ensure_ascii=False)
        shown = visible_fact(p, questions, controls)
        if shown is not None:
            return p.fact_type, json.dumps(shown, ensure_ascii=False)
    return None


async def read_experience(sessions, memory, request, *, inbox=None):
    if request.session is None and request.ref is None:
        if not request.query.strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请提供会话、引用或全局关键词。"}
        identities = sorted(s for s in await sessions.identities()
                            if s in ("main", "self") or s.startswith(("main/", DREAM)))
        for identity in identities:
            if request.resume and identity < request.resume:
                continue
            params = {"session": identity}
            if identity != request.resume:
                params.update(start=None, offset=0)
            page = await read_experience(sessions, memory, request.model_copy(update=params), inbox=inbox)
            data = page["data"]
            if data["records"]:
                if data["next"]:
                    data["next"]["resume"] = identity
                elif identity != identities[-1]:
                    data["next"] = {"resume": identities[identities.index(identity) + 1]}
                return page
        return {"ok": True, "code": "EXPERIENCE", "data": {"session": None, "records": [], "next": None}}
    identity = request.session
    if bool(identity) == bool(request.ref):
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请提供 ref 或 session 其中一项。"}
    if request.ref:
        origin = memory.origin(request.ref)
        if not origin:
            return {"ok": False, "code": "UNKNOWN_REFERENCE", "error": "请核对记忆引用。"}
        identity, command_id = origin
    elif not (identity in ("main", "self") or identity.startswith(("main/", DREAM))) or not sessions.path(identity).is_file():
        return {"ok": False, "code": "UNKNOWN_SESSION", "error": "请核对会话地址。"}
    events = await sessions.journal(identity).snapshot(identity)
    first, last = 1, events[-1].sequence
    if request.ref:
        last = next(e.sequence for e in events if isinstance(e.payload, StepCommitted)
                    and any(c.command_id == command_id for c in e.payload.step.commands))
        first = max((e.sequence for e in events if e.sequence <= last and isinstance(e.payload, UserMessageReceived)),
                    default=1)
    first, last = max(first, request.start or first), min(last, request.end or last)
    questions = questions_by_id(events)
    controls = {state.request.id: state for state in project_control(events).states}
    records = []
    remaining = 6000
    more = None
    for event in events:
        if not first <= event.sequence <= last:
            continue
        record = _record(event, questions, controls, inbox)
        if not record or (request.query and request.query.casefold() not in record[1].casefold()):
            continue
        kind, text = record
        offset = request.offset if event.sequence == first else 0
        if not remaining or len(records) == 24:
            more = {"start": event.sequence, "offset": 0}
            break
        part = text[offset:offset + remaining]
        records.append({"sequence": event.sequence, "at": event.occurred_at.isoformat(), "kind": kind, "text": part})
        remaining -= len(part)
        if offset + len(part) < len(text):
            more = {"start": event.sequence, "offset": offset + len(part)}
            break
    return {"ok": True, "code": "EXPERIENCE", "data": {
        "session": identity, "start": first, "end": last, "records": records, "next": more,
    }}


def completed(events):
    rests = {c.command_id for e in events if isinstance(e.payload, StepCommitted)
             for c in e.payload.step.commands if c.effect.name == "rest" and not c.effect.argument_dict()}
    return any(isinstance(e.payload, CommandOutcomeReceived) and e.payload.command_id in rests
               and e.payload.outcome.value and e.payload.outcome.value.get("code") == "RESTING" for e in events)


async def directory(sessions: SessionStore, *, archived: frozenset[str] = frozenset()):
    starts = {}
    async for _, events in sessions.scan(is_dream):
        for event in events:
            if not isinstance(event.payload, DomainFactCommitted) or event.payload.fact_type != REVIEW:
                continue
            for item in event.payload.data["sessions"]:
                key = item["session"]
                starts[key] = max(starts.get(key, 1), item["end"] + 1)
    items = []
    async for identity, events in sessions.scan(
        lambda sid: (sid == "main" or sid.startswith("main/")) and sid not in archived
    ):
        start = starts.get(identity, 1)
        if start > events[-1].sequence and not is_event_worker(identity):
            continue
        hints = []
        for e in events:
            if e.sequence < start:
                continue
            if isinstance(e.payload, UserMessageReceived):
                hints.append(e.payload.content[:120])
            elif isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.fork":
                hints.append(e.payload.data["task"][:120])
        entry = {"session": identity, "start": min(start, events[-1].sequence), "end": events[-1].sequence,
                 "through": events[-1].occurred_at.isoformat(), "topics": hints}
        if is_event_worker(identity):
            entry["event_worker"] = True
        items.append(entry)
    return sorted(items, key=lambda item: item["session"])
