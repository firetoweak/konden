"""Human controls for viewing, editing shared memory, and requesting an immediate review."""
import asyncio
from collections.abc import Mapping
from uuid import uuid4

from konden.assistant.experience import REVIEW, START, directory, revision_window
from konden.assistant.memory import LIMIT, UpdateMemory, token_count
from konden.assistant.personal_memory import personal_memory_store
from konden.automation.once import TIME_REACHED
from konden.runtime import (
    CommandOutcomeReceived,
    DomainFactCommitted,
    StepCommitted,
    UserMessageReceived,
)

WAKE_LABELS = {
    START: "启动回顾",
    REVIEW: "手动回顾",
    TIME_REACHED: "定时提醒",
    "session.message": "会话来信",
    "session.failure": "分身执行失败",
}


def _last_wake(events):
    # A queued request (e.g. before model setup) is not proof that self ran.
    consumed = set()
    for event in reversed(events):
        payload = event.payload
        if isinstance(payload, StepCommitted):
            consumed.update(payload.step.trigger_event_ids)
        elif isinstance(payload, DomainFactCommitted) and event.event_id in consumed and payload.requests_decision:
            return {"at": event.occurred_at.isoformat(), "reason": WAKE_LABELS.get(payload.fact_type, payload.fact_type)}
    return None


class DreamSettings:
    def __init__(self, host):
        self.host = host
        self.memory = personal_memory_store(host.home)

    async def request(self, delivery_id):
        if await self.host.store.journal("self").has_delivery("self", "user.dream", delivery_id):
            return
        data = {"new_experiences": await directory(self.host.store)}
        await self.host.fact("self", REVIEW, data, source="user.dream", delivery_id=delivery_id, requests_decision=True)

    async def resume_after_setup(self):
        await self.host.wake("self")

    async def update(self, version: int, content: str):
        return await asyncio.to_thread(
            self.memory.update,
            UpdateMemory(version=version, content=content),
            author="user",
            source="user",
            operation_id=uuid4().hex,
        )

    async def view(self):
        current = self.memory.read()
        events = await self.host.store.journal("self").snapshot("self")
        schedules = self.host.clock.schedules
        reminder = schedules.next_pending("self")
        worker = self.host.workers.live.get("self")
        return {
            "version": current.version,
            "content": current.content,
            "soul": self.memory.read("SOUL").content,
            "ref": current.ref,
            "tokens": await asyncio.to_thread(token_count, current.content),
            "limit": LIMIT,
            "running": worker is not None and worker.busy,
            "failure": self.host.failures.get("self"),
            "last_wake": _last_wake(events),
            "next_check": {"at": reminder.due_at.isoformat(), "purpose": reminder.purpose} if reminder else None,
            "postponements": schedules.postponements("self"),
        }

    def earlier_postponements(self, before):
        return self.host.clock.schedules.postponements("self", before)

    async def source(self, ref):
        origin = self.memory.origin(ref)
        if not origin:
            return None
        identity, command_id = origin
        if identity == "user":
            return {"session": "user", "sequence": None, "at": None, "request": None, "excerpts": []}
        events = await self.host.store.journal(identity).snapshot(identity)
        first, last = revision_window(events, command_id)
        request = None
        excerpts = []
        for event in events:
            if event.sequence < first:
                continue
            if event.sequence == last:
                return {"session": identity, "sequence": last, "at": event.occurred_at.isoformat(),
                        "request": request, "excerpts": excerpts}
            if event.sequence == first and isinstance(event.payload, UserMessageReceived):
                request = event.payload.content
            if isinstance(event.payload, CommandOutcomeReceived):
                value = event.payload.outcome.value
                if isinstance(value, Mapping) and value.get("code") == "EXPERIENCE":
                    source = value["data"]["session"]
                    records = {r["sequence"] for r in value["data"]["records"]}
                    if not records:
                        continue
                    for entry in await self.host.store.journal(source).snapshot(source):
                        if entry.sequence not in records:
                            continue
                        payload = entry.payload
                        if isinstance(payload, UserMessageReceived):
                            text = payload.content
                        elif isinstance(payload, CommandOutcomeReceived):
                            result = payload.outcome.value
                            if not isinstance(result, Mapping) or result.get("code") != "FILE_READ":
                                continue
                            text = result["data"]["content"]
                        else:
                            continue
                        excerpts.append({"session": source, "sequence": entry.sequence, "text": text[:400]})
        raise ValueError("memory source missing from session")
