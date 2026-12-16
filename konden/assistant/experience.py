"""Read-only windows into the original Session journals."""
import json

from pydantic import BaseModel, ConfigDict, Field

from konden.assistant.clarification import QUESTION_SENT, question_text, questions_by_id
from konden.assistant.context.memory import MEMORY_FACTS
from konden.assistant.context.projection import visible_fact
from konden.assistant.control import project_control
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.session_store import SessionStore
from konden.assistant.proactive_records import RECORDS_FACT
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value

DREAM = "dream/"
REVIEW = "dream.review"
READ = "read_experience"


class ExperienceQuery(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    ref: str | None = Field(default=None, description="记忆正文前的短引用，如 M2.1。定位到形成这条记忆的交流。")
    session: str | None = Field(default=None, description="目录或回查结果中的会话地址。与 ref 二选一。")
    start: int | None = Field(default=None, ge=1, description="从哪个序号开始，省略时从本次范围的开头读取。")
    end: int | None = Field(default=None, ge=1, description="截至哪个序号，包含该条。")
    query: str = Field(default="", description="可选的原文字面关键词。")
    offset: int = Field(default=0, ge=0, description="续读一条长记录时使用返回的 offset。")


def is_dream(identity):
    return identity.startswith(DREAM)


def _record(event, questions, controls):
    p = event.payload
    if isinstance(p, UserMessageReceived):
        return "用户", p.content
    if isinstance(p, StepCommitted):
        calls = [{"tool": c.effect.name, "arguments": c.effect.argument_dict()} for c in p.step.commands]
        return "助手", json.dumps([p.step.decision.content, *calls], ensure_ascii=False)
    if isinstance(p, CommandOutcomeReceived):
        return "工具", json.dumps(thaw_value(p.outcome.value), ensure_ascii=False)
    if isinstance(p, DomainFactCommitted):
        if p.fact_type in MEMORY_FACTS or p.fact_type in ("assistant.catalog", RECORDS_FACT):
            return None
        if p.fact_type == QUESTION_SENT:
            return "助手", question_text(event)
        if p.fact_type == USER_MESSAGE_SENT:
            return "助手", p.data["text"]
        shown = visible_fact(p, questions, controls)
        if shown is not None:
            return p.fact_type, json.dumps(shown, ensure_ascii=False)
    return None


async def read_experience(sessions, memory, request):
    identity = request.session
    if bool(identity) == bool(request.ref):
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请提供 ref 或 session 其中一项。"}
    if request.ref:
        origin = memory.origin(request.ref)
        if not origin:
            return {"ok": False, "code": "UNKNOWN_REFERENCE", "error": "请核对记忆引用。"}
        identity, command_id = origin
    elif not (identity == "main" or identity.startswith(("main/", DREAM))) or not sessions.path(identity).is_file():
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
        record = _record(event, questions, controls)
        if not record or request.query not in record[1]:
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


async def directory(sessions: SessionStore):
    starts = {}
    identities = await sessions.identities()
    for identity in identities:
        if is_dream(identity):
            events = await sessions.journal(identity).snapshot(identity)
            if completed(events):
                review = next(e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                              and e.payload.fact_type == REVIEW)
                for item in review["sessions"]:
                    key = item["session"]
                    starts[key] = max(starts.get(key, 1), item["end"] + 1)
    items = []
    for identity in sorted(identities):
        if identity != "main" and not identity.startswith("main/"):
            continue
        events = await sessions.journal(identity).snapshot(identity)
        start = starts.get(identity, 1)
        if start > events[-1].sequence:
            continue
        hints = []
        for e in events:
            if e.sequence < start:
                continue
            if isinstance(e.payload, UserMessageReceived):
                hints.append(e.payload.content[:120])
            elif isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == "session.fork":
                hints.append(e.payload.data["task"][:120])
        items.append({"session": identity, "start": start, "end": events[-1].sequence,
                      "through": events[-1].occurred_at.isoformat(), "topics": hints})
    return items
