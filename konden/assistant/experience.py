"""Read-only windows into the original Session journals."""
import asyncio
from collections.abc import Mapping
import json

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.attachments import AttachmentGateway
from konden.assistant.clarification import QUESTION_SENT, question_text
from konden.assistant.context.memory import PERSONAL_MEMORY, SOUL
from konden.assistant.context.projection import (
    conversation_history,
    outcome_text,
    shown_arguments,
    user_text,
    visible_fact,
)
from konden.assistant.control import project_control
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.experience_attachments import attachment_list, message_refs
from konden.assistant.host.inbox import INBOX_BATCH_FACT
from konden.assistant.host.session_store import SessionStore
from konden.automation.once import TIME_REACHED
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value
from konden.runtime.model import argument_rejection

DREAM = "dream/"
REVIEW = "dream.review"
START = "dream.start"
READ = "read_experience"
DIRECTORY = "EXPERIENCE_DIRECTORY"


def active_session(identity):
    return identity in ("main", "self") or (identity.startswith("main/") and not identity.startswith("main/evt-"))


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
    return identity == "self"


def revision_window(events, command_id):
    """Bound both user and model views by the inputs consumed before this revision."""
    starts = {}
    first = 1
    for event in events:
        payload = event.payload
        if isinstance(payload, UserMessageReceived) or (
            isinstance(payload, DomainFactCommitted)
            and payload.fact_type in (START, REVIEW, TIME_REACHED, "session.message", "session.delegated")
        ):
            starts[event.event_id] = event.sequence
        elif isinstance(payload, StepCommitted):
            for key in payload.step.trigger_event_ids:
                first = starts.get(key, first)
            if any(c.command_id == command_id for c in payload.step.commands):
                return first, event.sequence
    raise ValueError("memory source missing from session")


def _record(event, history, controls, inbox, lookups, tools):
    p = event.payload
    if isinstance(p, UserMessageReceived):
        return "用户", user_text(event, history)
    if isinstance(p, StepCommitted):
        calls = []
        for c in p.step.commands:
            if c.command_id not in lookups:
                raw = shown_arguments(c.effect)
                calls.append({"tool": c.effect.name, "arguments": raw if argument_rejection(c.effect) else json.loads(raw)})
        return "助手", json.dumps([p.step.decision.content, *calls], ensure_ascii=False)
    if isinstance(p, CommandOutcomeReceived):
        if p.command_id in lookups:
            return None
        return "工具", outcome_text(p.outcome, tools[p.command_id])
    if isinstance(p, DomainFactCommitted):
        if p.fact_type in (SOUL, PERSONAL_MEMORY, "assistant.catalog", "bot.proactive_records"):
            return None
        if p.fact_type == QUESTION_SENT:
            return "助手", json.dumps(history.question_reference(event.delivery.delivery_id)) + "\n" + question_text(event)
        if p.fact_type == USER_MESSAGE_SENT:
            return "助手", p.data["text"]
        if p.fact_type == INBOX_BATCH_FACT and p.data.get("has_external") and inbox is not None:
            items = inbox.external_items(event.session_id, p.data["batch_id"])
            return p.fact_type, json.dumps({"summary": thaw_value(p.data), "events": list(items)}, ensure_ascii=False)
        shown = visible_fact(p, history, controls)
        if shown is not None:
            return p.fact_type, json.dumps(shown, ensure_ascii=False)
    return None


async def read_experience(sessions, memory, request, *, inbox=None, for_self=False):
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
            page = await read_experience(sessions, memory, request.model_copy(update=params),
                                         inbox=inbox, for_self=for_self)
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
        if identity == "user":
            return {"ok": False, "code": "NO_SESSION", "error": "这是用户直接修改的记忆，没有对应的会话记录。"}
    elif not (identity in ("main", "self") or identity.startswith(("main/", DREAM))) or not sessions.path(identity).is_file():
        return {"ok": False, "code": "UNKNOWN_SESSION", "error": "请核对会话地址。"}
    events = await sessions.journal(identity).snapshot(identity)
    first, last = 1, events[-1].sequence
    if request.ref:
        first, last = revision_window(events, command_id)
    first, last = max(first, request.start or first), min(last, request.end or last)
    history = conversation_history(events) if identity == "main" else None
    controls = {state.request.id: state for state in project_control(events).states}
    records = []
    # Keyword hits must come from original evidence, not the query or its copies.
    tools = {c.command_id: c.effect.name for e in events if isinstance(e.payload, StepCommitted)
             for c in e.payload.step.commands}
    lookups = {key for key, name in tools.items() if name in (READ, "search_events")} if request.query else set()
    remaining = 6000
    more = None
    for event in events:
        if not first <= event.sequence <= last:
            continue
        record = _record(event, history, controls, inbox, lookups, tools)
        if not record or (request.query and request.query.casefold() not in record[1].casefold()):
            continue
        kind, text = record
        offset = request.offset if event.sequence == first else 0
        if not remaining or len(records) == 24:
            more = {"start": event.sequence, "offset": 0}
            break
        part = text[offset:offset + remaining]
        row = {"sequence": event.sequence, "at": event.occurred_at.isoformat(), "kind": kind, "text": part}
        if for_self and identity == "main" and (refs := message_refs(event)):
            store = AttachmentGateway(sessions.root).for_session(identity)
            row["attachments"] = await asyncio.to_thread(attachment_list, store, refs)
        records.append(row)
        remaining -= len(part)
        if offset + len(part) < len(text):
            more = {"start": event.sequence, "offset": offset + len(part)}
            break
    return {"ok": True, "code": "EXPERIENCE", "data": {
        "session": identity, "start": first, "end": last, "records": records, "next": more,
    }}


async def _unreviewed(sessions: SessionStore):
    starts = {}
    for event in await sessions.journal("self").snapshot("self"):
        if not isinstance(event.payload, CommandOutcomeReceived):
            continue
        value = event.payload.outcome.value
        if not isinstance(value, Mapping) or value.get("code") != DIRECTORY:
            continue
        for item in value["data"]["sessions"]:
            key = item["session"]
            starts[key] = max(starts.get(key, 1), item["end"] + 1)
    async for identity, events in sessions.scan(
        lambda sid: active_session(sid) and sid != "self"
    ):
        start = starts.get(identity, 1)
        # Workspace binding and context refreshes alone are not experiences.
        for event in reversed(events):
            if event.sequence < start:
                break
            payload = event.payload
            if isinstance(payload, (UserMessageReceived, StepCommitted, CommandOutcomeReceived)) or (
                isinstance(payload, DomainFactCommitted) and payload.requests_decision
            ):
                yield identity, events, start
                break


async def has_new_experience(sessions: SessionStore):
    return await anext(_unreviewed(sessions), None) is not None


async def directory(sessions: SessionStore):
    items = []
    async for identity, events, start in _unreviewed(sessions):
        history = conversation_history(events) if identity == "main" else None
        hints = []
        for e in events:
            if e.sequence < start:
                continue
            if isinstance(e.payload, UserMessageReceived):
                hint = user_text(e, history)[:120]
                if e.artifact_refs:
                    hint += f"（消息 {e.sequence} 有 {len(e.artifact_refs)} 个附件）"
                hints.append(hint)
            elif isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.delegated":
                hints.append(e.payload.data["task"][:120])
        entry = {"session": identity, "start": start, "end": events[-1].sequence,
                 "through": events[-1].occurred_at.isoformat(), "topics": hints}
        items.append(entry)
    return sorted(items, key=lambda item: item["session"])
