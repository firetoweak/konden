"""Human controls for the main Session's daily review opportunity."""
import asyncio
from collections.abc import Mapping
from uuid import uuid4

from konden.assistant.experience import is_dream
from konden.assistant.memory import LIMIT, token_count
from konden.assistant.personal_memory import personal_memory_store
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.automation.routines import ACTIVE, PAUSED_BY_USER
from konden.runtime import CommandOutcomeReceived, StepCommitted, UserMessageReceived

DAILY = "daily-dream"
INTENT = "请回顾近期经历，按需调用 start_dream 发起一次独立梦游。无需向用户报告例行状态。"


class DreamSettings:
    def __init__(self, host):
        self.host = host
        self.memory = personal_memory_store(host.home)

    def _daily(self):
        return next((r for r in self.host.routines.store.list(MAIN_SESSION_ID) if r.routine_id == DAILY), None)

    def schedule(self, time):
        clock = self.host.routines
        current = self._daily()
        if time is None:
            if current is not None:
                clock.store.set_state_by_user(DAILY, PAUSED_BY_USER)
        else:
            hour, minute = map(int, time.split(":"))
            clock.store.save(uuid4().hex if current else DAILY, MAIN_SESSION_ID,
                             routine_id=DAILY if current else None, name="每日梦游", intent=INTENT,
                             schedule=f"{minute} {hour} * * *")
            if current and current.state != ACTIVE:
                clock.store.set_state_by_user(DAILY, ACTIVE)
        clock.changed.set()

    async def request(self, delivery_id):
        main = self.host.active[MAIN_SESSION_ID]
        await main.runtime.receive_domain_fact(
            MAIN_SESSION_ID, "dream.request", {"request": "用户请求现在梦游，请调用 start_dream。"},
            source="user.dream", delivery_id=delivery_id, requests_decision=True,
        )
        await main.scheduler.wake(MAIN_SESSION_ID)

    async def view(self):
        current = self.memory.read()
        daily = self._daily()
        time = None
        if daily:
            minute, hour = daily.schedule.split()[:2]
            time = f"{int(hour):02}:{int(minute):02}"
        return {
            "content": current.content, "tokens": await asyncio.to_thread(token_count, current.content),
            "limit": LIMIT, "time": time, "enabled": bool(daily and daily.state == ACTIVE),
            "running": any(is_dream(s) and not a.scheduler.idle for s, a in self.host.active.items()),
        }

    async def source(self, ref):
        origin = self.memory.origin(ref)
        if not origin:
            return None
        identity, command_id = origin
        events = await self.host.store.journal(identity).snapshot(identity)
        request = None
        excerpts = []
        for event in events:
            if isinstance(event.payload, UserMessageReceived):
                request = event.payload.content
                excerpts.clear()
            if isinstance(event.payload, CommandOutcomeReceived):
                value = event.payload.outcome.value
                if isinstance(value, Mapping) and value.get("code") == "EXPERIENCE":
                    source = value["data"]["session"]
                    records = {r["sequence"] for r in value["data"]["records"]}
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
            if isinstance(event.payload, StepCommitted) and any(
                c.command_id == command_id for c in event.payload.step.commands
            ):
                return {"session": identity, "sequence": event.sequence, "at": event.occurred_at.isoformat(),
                        "request": request, "excerpts": excerpts}
        raise ValueError("memory source missing from session")
