"""Human controls for viewing, editing shared memory, and requesting an immediate review."""
import asyncio
from collections.abc import Mapping
from uuid import uuid4

from konden.assistant.experience import REVIEW, is_dream, revision_window
from konden.assistant.memory import LIMIT, UpdateMemory, token_count
from konden.assistant.personal_memory import personal_memory_store
from konden.runtime import (
    CommandOutcomeReceived,
    UserMessageReceived,
)


class DreamSettings:
    def __init__(self, host):
        self.host = host
        self.memory = personal_memory_store(host.home)

    async def request(self, delivery_id):
        await self.host.fact("self", REVIEW, {}, source="user.dream", delivery_id=delivery_id, requests_decision=True)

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
        return {
            "version": current.version,
            "content": current.content,
            "ref": current.ref,
            "tokens": await asyncio.to_thread(token_count, current.content),
            "limit": LIMIT,
            "running": any(is_dream(s) and a.busy for s, a in self.host.workers.live.items()),
        }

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
