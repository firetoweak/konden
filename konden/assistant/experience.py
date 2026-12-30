"""Read-only windows into the original Session journals."""
import asyncio
from collections.abc import Mapping
import json

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.attachments import AttachmentGateway, is_valid_attachment_id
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
from konden.assistant.session_tools import in_self_tree, session_role
from konden.automation.once import TIME_REACHED
from konden.events.ingress import EVENT_FACT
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
EXPERIENCE_PAGE_CHARS = 24_000
EXPERIENCE_PAGE_LIMIT = 200


def _main_experience(identity):
    return identity == "main" or (identity.startswith("main/") and not identity.startswith("main/evt-"))


def active_session(identity):
    return _main_experience(identity) or in_self_tree(identity)


def _readable_session(identity):
    return in_self_tree(identity) or identity == "main" or identity.startswith(("main/", DREAM))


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


def _compact_outcome_text(outcome, tool_name: str | None) -> str:
    raw = outcome_text(outcome, tool_name)
    payload = json.loads(raw)
    if isinstance(payload, dict):
        if payload.get("error") is None:
            payload.pop("error", None)
        if payload.get("hint") is None:
            payload.pop("hint", None)
        return json.dumps(payload, ensure_ascii=False)
    return raw


def _record(event, history, controls, inbox, lookups, tools, *, delivered_messages=frozenset(), delivered_questions=frozenset()):
    p = event.payload
    if isinstance(p, UserMessageReceived):
        return "用户", user_text(event, history)
    if isinstance(p, StepCommitted):
        calls = []
        for c in p.step.commands:
            if c.command_id in lookups:
                continue
            name = c.effect.name
            if name == "rest" and not argument_rejection(c.effect) and not c.effect.argument_dict():
                continue
            if (name == "send_message" and c.command_id in delivered_messages) or (
                name == "ask_user" and c.command_id in delivered_questions
            ):
                continue
            raw = shown_arguments(c.effect)
            calls.append({"tool": name, "arguments": raw if argument_rejection(c.effect) else json.loads(raw)})
        if not p.step.decision.content and not calls:
            return None
        return "助手", json.dumps([p.step.decision.content, *calls], ensure_ascii=False)
    if isinstance(p, CommandOutcomeReceived):
        if p.command_id in lookups:
            return None
        value = p.outcome.value
        if (
            p.outcome.status.value == "succeeded"
            and isinstance(value, Mapping)
            and value.get("ok") is True
            and (
                value.get("code") == "RESTING"
                or (value.get("code") == "USER_MESSAGE_SENT" and p.command_id in delivered_messages)
            )
        ):
            return None
        return "工具", _compact_outcome_text(p.outcome, tools[p.command_id])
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
        identities = sorted(s for s in await sessions.identities() if _readable_session(s))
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
    elif not _readable_session(identity) or not sessions.path(identity).is_file():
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
    delivered_messages = {
        e.delivery.delivery_id for e in events
        if isinstance(e.payload, DomainFactCommitted)
        and e.payload.fact_type == USER_MESSAGE_SENT
        and e.delivery is not None
    }
    delivered_questions = {
        e.delivery.delivery_id for e in events
        if isinstance(e.payload, DomainFactCommitted)
        and e.payload.fact_type == QUESTION_SENT
        and e.delivery is not None
    }
    lookups = {key for key, name in tools.items() if name in (READ, "search_events")} if request.query else set()
    remaining = EXPERIENCE_PAGE_CHARS
    more = None
    for event in events:
        if not first <= event.sequence <= last:
            continue
        record = _record(
            event, history, controls, inbox, lookups, tools,
            delivered_messages=delivered_messages, delivered_questions=delivered_questions,
        )
        if not record or (request.query and request.query.casefold() not in record[1].casefold()):
            continue
        kind, text = record
        offset = request.offset if event.sequence == first else 0
        if not remaining or len(records) == EXPERIENCE_PAGE_LIMIT:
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


def _record_listed_ranges(starts: dict[str, int], items) -> None:
    if not isinstance(items, (list, tuple)):
        return
    for item in items:
        if isinstance(item, Mapping) and type(item.get("session")) is str and type(item.get("end")) is int:
            key = item["session"]
            starts[key] = max(starts.get(key, 1), item["end"] + 1)


async def _unreviewed(sessions: SessionStore):
    starts: dict[str, int] = {}
    for event in await sessions.journal("self").snapshot("self"):
        payload = event.payload
        if isinstance(payload, CommandOutcomeReceived):
            value = payload.outcome.value
            if isinstance(value, Mapping) and value.get("code") == DIRECTORY:
                _record_listed_ranges(starts, value["data"].get("sessions"))
        elif isinstance(payload, DomainFactCommitted) and payload.fact_type in (TIME_REACHED, REVIEW):
            _record_listed_ranges(starts, payload.data.get("new_experiences"))
    # Self's own work is searchable and reports by message, not a reason for another review.
    async for identity, events in sessions.scan(_main_experience):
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
        counts = {"events": 0, "user": 0, "replies": 0, "peer_messages": 0, "external_events": 0, "attachments": 0}
        first_at = None
        for e in events:
            if e.sequence < start:
                continue
            if first_at is None:
                first_at = e.occurred_at.isoformat()
            counts["events"] += 1
            if e.artifact_refs:
                counts["attachments"] += sum(is_valid_attachment_id(ref) for ref in e.artifact_refs)
            p = e.payload
            if isinstance(p, UserMessageReceived):
                counts["user"] += 1
                hint = user_text(e, history)[:120]
                if e.artifact_refs:
                    hint += f"（消息 {e.sequence} 有 {len(e.artifact_refs)} 个附件）"
                hints.append(hint)
            elif isinstance(p, DomainFactCommitted):
                if p.fact_type == "session.delegated":
                    hints.append(p.data["task"][:120])
                elif p.fact_type == USER_MESSAGE_SENT:
                    counts["replies"] += 1
                elif p.fact_type in ("session.message", "session.failure"):
                    counts["peer_messages"] += 1
                    sender = p.data.get("sender_role") or p.data.get("sender", "")
                    text = str(p.data.get("text", "")).strip().replace("\n", " ")[:100]
                    if text:
                        hints.append(f"[{sender}] {text}" if sender else text)
                elif p.fact_type == EVENT_FACT:
                    counts["external_events"] += 1
                    fields = p.data.get("fields") if isinstance(p.data.get("fields"), Mapping) else {}
                    title = fields.get("subject") or fields.get("title") or fields.get("text") or p.data.get("kind", "")
                    source = p.data.get("source", "")
                    if title:
                        hints.append(f"[{source}] {str(title).strip().replace(chr(10), ' ')[:100]}")
                elif p.fact_type == INBOX_BATCH_FACT and p.data.get("has_external"):
                    counts["external_events"] += int(p.data.get("count", 1))
        role = session_role(events)
        entry = {
            "session": identity,
            **({"role": role} if role else {}),
            "start": start,
            "end": events[-1].sequence,
            **({"from": first_at} if first_at else {}),
            "through": events[-1].occurred_at.isoformat(),
            "counts": {key: value for key, value in counts.items() if value},
            "topics": hints,
        }
        items.append(entry)
    return sorted(items, key=lambda item: item["session"])
