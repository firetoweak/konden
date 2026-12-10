"""Route explicit subscriptions to Bot mainlines; retry only durable deliveries."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import uuid

from .store import EventStore, now_iso
from .types import (
    EVENT_FACT,
    SOURCE,
    DeliveryUnavailable,
    ExternalEvent,
    SourceUnavailable,
    TargetDeleted,
)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    bot: str
    finished: bool


Deliver = Callable[[str, dict], Awaitable[object]]
Describe = Callable[[str], Awaitable[SessionInfo | None]]
MAIL_KEY = "mail:agently"
SENDER = re.compile(r"^(?:[^\s@<>]+)?@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]+$", re.I)


def _failure(code: str, error: str) -> dict:
    return {"ok": False, "code": code, "error": error}


class EventIngress:
    def __init__(self, state_root: Path, deliver: Deliver, describe: Describe, *, adapter=None):
        from .mail_agently import AgentlyMail

        self.store = EventStore(state_root)
        self.deliver, self.describe = deliver, describe
        self.adapter = adapter if adapter is not None else AgentlyMail(state_root)
        self.changed = asyncio.Event()
        self._mutation = asyncio.Lock()
        self._reconciliation = asyncio.Lock()
        self._sources: dict[str, asyncio.Task] = {}
        self._blocked: set[str] = set()
        self._fresh: set[str] = set()
        self._retry_at: dict[str, float] = {}
        self._group: asyncio.TaskGroup | None = None

    async def _owner(self, session_id: str) -> SessionInfo | None:
        info = await self.describe(session_id)
        if info is None or info.finished:
            return None
        bot = await self.describe(info.bot)
        return info if bot is not None and not bot.finished else None

    @staticmethod
    def _validate(arguments: dict) -> dict:
        if not isinstance(arguments, dict) or set(arguments) - {"source", "sender", "note"}:
            raise ValueError("只接受来源、发件人筛选与关注说明。")
        if arguments.get("source") != "mail":
            raise ValueError("当前支持邮箱来源 mail。")
        sender, note = arguments.get("sender", ""), arguments.get("note", "")
        if type(sender) is not str or (sender and not SENDER.fullmatch(sender.strip())):
            raise ValueError("发件人须为完整邮箱或 @example.com 域名；留空接收全部。")
        if type(note) is not str or len(note) > 2000 or len(sender) > 254:
            raise ValueError("关注说明最多 2000 字，发件人筛选最多 254 字。")
        return {"sender": sender.strip().lower()} if sender.strip() else {}

    async def subscribe(self, command_id: str, session_id: str, arguments: dict) -> dict:
        async with self._mutation:
            original = self.store.result(session_id, command_id)
            if original is not None:
                return original
            identity = "sub-" + hashlib.sha256(f"{session_id}:{command_id}".encode()).hexdigest()[:24]
            return await self._create(session_id, arguments, identity, command=(session_id, command_id))

    async def create_by_user(self, bot_session_id: str, arguments: dict) -> dict:
        async with self._mutation:
            return await self._create(bot_session_id, arguments, "sub-" + uuid.uuid4().hex)

    async def _create(self, session: str, arguments: dict, identity: str, *, command=None) -> dict:
        try:
            filters = self._validate(arguments)
        except ValueError as error:
            return _failure("INVALID_ARGUMENT", str(error))
        info = await self._owner(session)
        if info is None:
            return _failure("SESSION_FINISHED", "这条工作线已结束，无法创建订阅。")
        readiness = await self.adapter.readiness(refresh=True)
        if not readiness["ready"]:
            self.store.error(MAIL_KEY, readiness["message"], readiness["status"])
            return _failure("SOURCE_UNAVAILABLE", readiness["message"])
        now = now_iso()
        if not self.store.subscriptions(status="active"):
            if self.store.cursor(MAIL_KEY) is None:
                self.store.baseline(MAIL_KEY, now)
            self._fresh.add(MAIL_KEY)
        result = self.store.create({
            "subscription_id": identity, "bot_session_id": info.bot, "owner_session_id": session,
            "owner": "main" if session == info.bot else session,
            "created_by": "bot" if command else "user", "source": "mail", "source_key": MAIL_KEY,
            "filters": filters, "note": arguments.get("note", ""), "status": "active",
            "effective_after": now, "created_at": now, "updated_at": now,
        }, command=command)
        self.store.error(MAIL_KEY, None)
        await self._changed()
        return result

    def _shown(self, item: dict) -> dict:
        error = self.store.source_state(item["source_key"])
        return {**item, "last_error": error.get("last_error"), "error_kind": error.get("error_kind")}

    async def list(self, session_id: str) -> dict:
        info = await self._owner(session_id)
        if info is None:
            return _failure("SESSION_FINISHED", "这条工作线已结束。")
        items = self.store.subscriptions(info.bot, owner=None if session_id == info.bot else session_id)
        return {"ok": True, "code": "SUBSCRIPTIONS_READ", "data": {
            "subscriptions": [self._shown(item) for item in items], "sources": [await self.adapter.readiness()],
        }}

    async def unsubscribe(self, session_id: str, identity: str, *, command_id: str | None = None) -> dict:
        async with self._mutation:
            command = (session_id, command_id) if command_id is not None else None
            original = self.store.result(*command) if command else None
            if original is not None:
                return original
            info, item = await self._owner(session_id), self.store.get(identity)
            if info is None or item is None or item["bot_session_id"] != info.bot or (
                session_id != info.bot and item["owner_session_id"] != session_id
            ):
                return _failure("SUBSCRIPTION_NOT_FOUND", "没有这条可由你管理的订阅。")
            if item["status"] == "paused_by_user":
                return _failure("PAUSED_BY_USER", "这条订阅由用户手动暂停，不能由你取消或恢复。")
            result = {"ok": True, "code": "UNSUBSCRIBED", "data": {"subscription_id": identity}}
            if item["status"] != "expired":
                self.store.transition(identity, "cancelled", command=command, result=result)
            await self._changed()
            return result

    async def web_state(self, bot_session_id: str) -> dict:
        readiness = await self.adapter.readiness()
        # An authentication failure from the listener remains visible until explicit reconnect.
        error = self.store.source_state(MAIL_KEY)
        if error.get("error_kind") in {"unauthorized", "not_installed"}:
            readiness = {**readiness, "message": error["last_error"]}
        return {"subscriptions": [self._shown(item) for item in self.store.subscriptions(bot_session_id) if item["source"] == "mail"],
                "recent_deliveries": [item for item in self.store.recent(bot_session_id) if item["source"] == "mail"],
                "sources": [readiness]}

    async def set_state_by_user(self, bot: str, identity: str, action: str) -> dict:
        async with self._mutation:
            item = self.store.get(identity)
            if item is None or item["bot_session_id"] != bot:
                return _failure("SUBSCRIPTION_NOT_FOUND", "没有这条属于当前 Bot 的订阅。")
            if action not in {"pause", "resume", "cancel"}:
                return _failure("INVALID_ARGUMENT", "请选择暂停、恢复或取消。")
            if item["status"] in {"expired", "cancelled"}:
                return _failure("SUBSCRIPTION_FINISHED", "这条订阅已结束，请新建订阅。")
            if action == "resume":
                info = await self._owner(item["owner_session_id"])
                if info is None:
                    await self._expire(item["owner_session_id"])
                    return _failure("SESSION_FINISHED", "这条工作线已结束。")
                readiness = await self.adapter.readiness(refresh=True)
                if not readiness["ready"]:
                    self.store.error(MAIL_KEY, readiness["message"], readiness["status"])
                    return _failure("SOURCE_UNAVAILABLE", readiness["message"])
                if not self.store.subscriptions(status="active"):
                    self._fresh.add(MAIL_KEY)
                self.store.error(MAIL_KEY, None)
            self.store.transition(identity, {"pause": "paused_by_user", "resume": "active", "cancel": "cancelled"}[action])
            await self._changed()
            return {"ok": True, "code": "SUBSCRIPTION_UPDATED", "data": self._shown(self.store.get(identity))}

    def has_active(self, bot_session_id: str) -> bool:
        return bool(self.store.subscriptions(bot_session_id, status="active"))

    def absence_paused(self, bot_session_id: str) -> list[str]:
        return [item["subscription_id"] for item in self.store.subscriptions(bot_session_id, status="paused_for_absence")]

    async def pause_for_absence(self, bot_session_id: str) -> list[str]:
        async with self._mutation:
            for item in self.store.subscriptions(bot_session_id, status="active"):
                self.store.transition(item["subscription_id"], "paused_for_absence")
            await self._changed()
            return self.absence_paused(bot_session_id)

    async def resume_absence(self, bot_session_id: str, now: datetime, *, operation_id: str | None = None,
                             subscription_ids: list[str] | None = None) -> list[str]:
        async with self._mutation:
            command = f"absence-resume:{operation_id}" if operation_id is not None else None
            original = self.store.result(bot_session_id, command) if command else None
            if original is not None:
                return original
            was_active = bool(self.store.subscriptions(status="active"))
            eligible = set()
            for item in self.store.subscriptions(bot_session_id, status="paused_for_absence"):
                if await self._owner(item["owner_session_id"]) is not None:
                    eligible.add(item["subscription_id"])
            restored = self.store.resume_absence(bot_session_id, now.isoformat(), eligible,
                                                 command=command, targets=subscription_ids)
            if restored and not was_active:
                self._fresh.add(MAIL_KEY)
            await self._changed()
            return restored

    async def _expire(self, session_id: str) -> None:
        for item in self.store.subscriptions():
            if session_id in {item["owner_session_id"], item["bot_session_id"]} and item["status"] not in {"expired", "cancelled"}:
                self.store.transition(item["subscription_id"], "expired")
        await self._changed()

    async def expire_session(self, session_id: str) -> None:
        async with self._mutation:
            await self._expire(session_id)

    async def recover(self) -> None:
        for item in self.store.subscriptions():
            if item["status"] not in {"expired", "cancelled"} and await self._owner(item["owner_session_id"]) is None:
                self.store.transition(item["subscription_id"], "expired")

    async def accept(self, event: ExternalEvent) -> None:
        by_bot: dict[str, list[dict]] = {}
        for item in self.store.subscriptions(status="active"):
            if item["source_key"] != event.source_key or event.occurred_at <= datetime.fromisoformat(item["effective_after"]):
                continue
            sender = item["filters"].get("sender", "")
            actual = event.fields["sender"].lower()
            if sender and not (actual.endswith(sender) if sender.startswith("@") else actual == sender):
                continue
            by_bot.setdefault(item["bot_session_id"], []).append({
                "subscription_id": item["subscription_id"], "session_id": item["owner_session_id"],
                "owner": item["owner"], "note": item["note"],
            })
        deliveries = [(bot, {"fact_type": EVENT_FACT, "source": SOURCE, "requests_decision": True,
                             "delivery_id": f"{event.event_id}:{bot}", "data": {
                                 "source": event.source, "source_key": event.source_key, "event_id": event.event_id,
                                 "kind": event.kind, "occurred_at": event.occurred_at.isoformat(),
                                 "fields": event.fields, "payload": event.payload, "subscriptions": subscriptions,
                             }}) for bot, subscriptions in by_bot.items()]
        self.store.stage(event, deliveries)
        self.changed.set()

    async def deliver_pending(self) -> None:
        clock = asyncio.get_running_loop()
        for row in self.store.pending():
            identity = row["delivery_id"]
            if self._retry_at.get(identity, 0) > clock.time():
                continue
            try:
                await self.deliver(row["bot_session_id"], json.loads(row["fact_json"]))
            except TargetDeleted:
                self.store.complete(row, skipped=True)
                await self.expire_session(row["bot_session_id"])
            except DeliveryUnavailable:
                self.store.failed(identity, "Bot 暂时无法接收，将自动重试。")
                self._retry_at[identity] = clock.time() + min(60, 5 * 2 ** min(row["attempts"], 4))
            else:
                self.store.complete(row)
                self._retry_at.pop(identity, None)

    async def _watch(self, key: str) -> None:
        failures = 0
        while True:
            try:
                catch_up = key not in self._fresh
                self._fresh.discard(key)
                cursor = self.store.cursor(key)
                earliest = min(datetime.fromisoformat(item["effective_after"])
                               for item in self.store.subscriptions(status="active") if item["source_key"] == key)
                observed_after = max(datetime.fromisoformat(cursor["last_created_at"]), earliest)
                # Narrow the external query from subscription definitions, never advance confirmed progress.
                query = {**cursor, "last_created_at": observed_after.isoformat()}
                async with aclosing(self.adapter.events(query, catch_up=catch_up)) as stream:
                    async for event in stream:
                        self.store.error(key, None)
                        failures = 0
                        await self.accept(event)
                raise SourceUnavailable("connection", "邮箱连接已结束，将重新连接。", retry=True)
            except SourceUnavailable as error:
                self.store.error(key, str(error), error.kind)
                if not error.retry:
                    self._blocked.add(key)
                    return
                await asyncio.sleep((5, 15, 30, 60)[min(failures, 3)])
                failures += 1

    async def _changed(self) -> None:
        self._blocked.clear()
        self.changed.set()
        if self._group is not None:
            await self._reconcile()

    async def _reconcile(self) -> None:
        async with self._reconciliation:
            await self._reconcile_sources()

    async def _reconcile_sources(self) -> None:
        wanted = {item["source_key"] for item in self.store.subscriptions(status="active")}
        for key, task in tuple(self._sources.items()):
            if key not in wanted or task.done():
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                del self._sources[key]
        for key in wanted - self._sources.keys() - self._blocked:
            if key != MAIL_KEY:
                raise ValueError(f"unsupported active event source: {key}")
            if self.store.cursor(key) is None:
                self.store.baseline(key, now_iso())
                self._fresh.add(key)
            self._sources[key] = self._group.create_task(self._watch(key), name=f"event-watch:{key}")

    async def run(self) -> None:
        await self.recover()
        try:
            async with asyncio.TaskGroup() as group:
                self._group = group
                while True:
                    self.changed.clear()
                    await self.deliver_pending()
                    await self._reconcile()
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.changed.wait(), .5)
        finally:
            self._group = None
            self._sources.clear()
