"""Route explicit subscriptions to Bot mainlines; retry only durable deliveries."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import uuid

from .store import EventStore, now_iso
from .streams import Streams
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
REPO = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})/[a-z0-9_.-]{1,100}", re.I | re.ASCII)
AUTHOR = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})(?:\[bot\])?", re.I | re.ASCII)
AUTH_BLOCKS = {"unauthorized", "not_installed"}


def _failure(code: str, error: str) -> dict:
    return {"ok": False, "code": code, "error": error}


def subscription_id(session_id: str, command_id: str) -> str:
    return "sub-" + hashlib.sha256(f"{session_id}:{command_id}".encode()).hexdigest()[:24]


class EventIngress:
    def __init__(self, state_root: Path, deliver: Deliver, describe: Describe, *, adapter=None, github=None):
        from .github import GitHub
        from .mail_agently import AgentlyMail

        self.store = EventStore(state_root)
        self.streams = Streams(state_root.parent)
        self.deliver, self.describe = deliver, describe
        self.adapter = adapter if adapter is not None else AgentlyMail(state_root)
        self.github = github if github is not None else GitHub(state_root)
        self.poll_seconds = float(os.environ.get("KONDEN_GITHUB_POLL_SECONDS", "45"))
        if not math.isfinite(self.poll_seconds) or self.poll_seconds <= 0:
            raise ValueError("KONDEN_GITHUB_POLL_SECONDS must be positive and finite")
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

    def _validate(self, arguments: dict) -> tuple[str, dict]:
        from .github import KINDS

        if not isinstance(arguments, dict):
            raise ValueError("请提供订阅参数。")
        note = arguments.get("note", "")
        if type(note) is not str or len(note) > 2000:
            raise ValueError("关注说明最多 2000 字。")
        if arguments.get("source") == "mail":
            if set(arguments) - {"source", "sender", "note"}:
                raise ValueError("邮箱订阅只接受发件人筛选与关注说明。")
            sender = arguments.get("sender", "")
            if type(sender) is not str or len(sender) > 254 or (sender.strip() and not SENDER.fullmatch(sender.strip())):
                raise ValueError("发件人须为完整邮箱或 @example.com 域名。留空接收全部。")
            return MAIL_KEY, {"sender": sender.strip().lower()} if sender.strip() else {}
        name = arguments.get("source")
        if isinstance(name, str) and name in self.streams.sources:
            if set(arguments) - {"source", "match", "note"}:
                raise ValueError("此来源只接受 match 和 note。")
            match = arguments.get("match", {})
            self.streams.validate(name, match)
            return f"stream:{name}", match
        if name != "github" or set(arguments) - {"source", "repo", "pr", "author", "kinds", "note"}:
            raise ValueError("请用 list_subscriptions 查看可用来源，并提供该来源支持的参数。")
        repo = arguments.get("repo")
        if type(repo) is not str or not REPO.fullmatch(repo.strip()) or repo.strip().split("/")[1] in {".", ".."}:
            raise ValueError("请输入 owner/name 格式的 GitHub 仓库。")
        repo = repo.strip().lower()
        filters = {"repo": repo}
        if "pr" in arguments:
            pr = arguments["pr"]
            if type(pr) is not int or pr < 1:
                raise ValueError("PR 编号须为正整数。")
            filters["pr"] = pr
        if "author" in arguments:
            author = arguments["author"]
            if type(author) is not str or not AUTHOR.fullmatch(author):
                raise ValueError("请输入 GitHub PR 作者的登录名。")
            filters["author"] = author.lower()
        if "kinds" in arguments:
            kinds = arguments["kinds"]
            if type(kinds) is not list or any(type(kind) is not str or kind not in KINDS for kind in kinds):
                raise ValueError("请选择支持的 GitHub 事件类型。")
            filters["kinds"] = sorted(set(kinds))
        return f"github:{repo}", filters

    async def _readiness(self, key: str | None, *, refresh: bool) -> dict:
        if key == MAIL_KEY:
            return await self.adapter.readiness(refresh=refresh)
        if key and key.startswith("stream:"):
            return await self.streams.readiness(key.removeprefix("stream:"))
        return await self.github.readiness(key, refresh=refresh)

    async def _sources_ready(self, items: list[dict], *, refresh: bool = False, subscribed_only=False) -> list[dict]:
        active = {item["source_key"] for item in items if item["status"] not in {"expired", "cancelled"}}
        active.update(f"stream:{name}" for name in self.streams.sources)
        keys = sorted(active) if subscribed_only else [MAIL_KEY, None, *sorted(active - {MAIL_KEY})]
        readiness = await asyncio.gather(*(self._readiness(key, refresh=refresh) for key in keys))
        for key, result in zip(keys, readiness, strict=True):
            if key is None:
                continue
            error = self.store.source_state(key)
            if key.startswith("stream:") and error.get("last_error") and not refresh:
                result.update(ready=False, status=error["error_kind"], message=error["last_error"])
                continue
            if error.get("error_kind") not in AUTH_BLOCKS:
                continue
            if refresh and result["ready"]:
                self.store.error(key, None)
                self._blocked.discard(key)
                await self._changed()
            else:
                result.update(ready=False, status=error["error_kind"], message=error["last_error"])
        return readiness

    async def subscribe(self, command_id: str, session_id: str, arguments: dict) -> dict:
        async with self._mutation:
            original = self.store.result(session_id, command_id)
            if original is not None:
                return original
            identity = subscription_id(session_id, command_id)
            return await self._create(session_id, arguments, identity, command=(session_id, command_id))

    async def create_by_user(self, bot_session_id: str, arguments: dict) -> dict:
        async with self._mutation:
            return await self._create(bot_session_id, arguments, "sub-" + uuid.uuid4().hex)

    async def _create(self, session: str, arguments: dict, identity: str, *, command=None) -> dict:
        try:
            key, filters = self._validate(arguments)
        except ValueError as error:
            return _failure("INVALID_ARGUMENT", str(error))
        info = await self._owner(session)
        if info is None:
            return _failure("SESSION_FINISHED", "这条工作线已结束，无法创建订阅。")
        readiness = await self._readiness(key, refresh=True)
        if not readiness["ready"]:
            self.store.error(key, readiness["message"], readiness["status"])
            return _failure("SOURCE_UNAVAILABLE", readiness["message"])
        if key.startswith("github:") and self.store.poll_cursor(key) is None:
            try:
                initial = await self.github.poll(key, None)
            except SourceUnavailable as error:
                self.store.error(key, str(error), error.kind)
                return _failure("SOURCE_UNAVAILABLE", str(error))
            if initial is None or initial.events:
                raise ValueError("first GitHub observation must establish a baseline")
            self.store.stage_poll(key, initial.cursor, [])
        now = now_iso()
        if key == MAIL_KEY and not self.store.subscriptions(status="active", source_key=key):
            if self.store.cursor(MAIL_KEY) is None:
                self.store.baseline(MAIL_KEY, now)
            self._fresh.add(MAIL_KEY)
        result = self.store.create({
            "subscription_id": identity, "bot_session_id": info.bot, "owner_session_id": session,
            "owner": "main" if session == info.bot else session,
            "created_by": "bot" if command else "user", "source": arguments["source"], "source_key": key,
            "filters": filters, "note": arguments.get("note", ""), "status": "active",
            "effective_after": now, "created_at": now, "updated_at": now,
        }, command=command)
        self.store.error(key, None)
        self._blocked.discard(key)
        await self._changed()
        return result

    def shown(self, item: dict) -> dict:
        error = self.store.source_state(item["source_key"])
        return {**item, "last_error": error.get("last_error"), "error_kind": error.get("error_kind")}

    async def list(self, session_id: str) -> dict:
        info = await self._owner(session_id)
        if info is None:
            return _failure("SESSION_FINISHED", "这条工作线已结束。")
        items = self.store.subscriptions(info.bot, owner=None if session_id == info.bot else session_id)
        sources = await self._sources_ready(items, subscribed_only=True)
        return {"ok": True, "code": "SUBSCRIPTIONS_READ", "data": {
            "subscriptions": [self.shown(item) for item in items], "sources": sources,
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

    async def web_state(self, bot_session_id: str, *, refresh: bool = False) -> dict:
        sources = await self._sources_ready(self.store.subscriptions(bot_session_id), refresh=refresh)
        return {"subscriptions": [self.shown(item) for item in self.store.subscriptions(bot_session_id)],
                "recent_deliveries": self.store.recent(bot_session_id), "sources": sources}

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
                key = item["source_key"]
                readiness = await self._readiness(key, refresh=True)
                if not readiness["ready"]:
                    self.store.error(key, readiness["message"], readiness["status"])
                    return _failure("SOURCE_UNAVAILABLE", readiness["message"])
                if key == MAIL_KEY and not self.store.subscriptions(status="active", source_key=key):
                    self._fresh.add(MAIL_KEY)
                self.store.error(key, None)
                self._blocked.discard(key)
            self.store.transition(identity, {"pause": "paused_by_user", "resume": "active", "cancel": "cancelled"}[action])
            await self._changed()
            return {"ok": True, "code": "SUBSCRIPTION_UPDATED", "data": self.shown(self.store.get(identity))}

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
            mail_was_active = bool(self.store.subscriptions(status="active", source_key=MAIL_KEY))
            eligible = set()
            paused = self.store.subscriptions(bot_session_id, status="paused_for_absence")
            for item in paused:
                if await self._owner(item["owner_session_id"]) is not None:
                    eligible.add(item["subscription_id"])
            restored = self.store.resume_absence(bot_session_id, now.isoformat(), eligible,
                                                 command=command, targets=subscription_ids)
            if not mail_was_active and any(item["source_key"] == MAIL_KEY and item["subscription_id"] in restored
                                          for item in paused):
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

    @staticmethod
    def _matches(event: ExternalEvent, filters: dict) -> bool:
        if event.source_key.startswith("stream:"):
            return all(event.fields.get(key) == value for key, value in filters.items())
        if event.source == "mail":
            sender = filters.get("sender")
            actual = event.fields["sender"].lower()
            return not sender or (actual.endswith(sender) if sender.startswith("@") else actual == sender)
        kinds = filters.get("kinds")
        pr = filters.get("pr")
        author = filters.get("author")
        return (
            (not kinds or event.kind in kinds)
            and (pr is None or pr == event.fields.get("pr"))
            and (not author or event.kind.startswith("main_ci_") or author == event.fields.get("author", "").lower())
        )

    def _deliveries(self, event: ExternalEvent, subscriptions: list[dict]) -> list[tuple[str, dict]]:
        by_bot: dict[str, list[dict]] = {}
        for item in subscriptions:
            if event.occurred_at <= datetime.fromisoformat(item["effective_after"]):
                continue
            if not self._matches(event, item["filters"]):
                continue
            by_bot.setdefault(item["bot_session_id"], []).append({
                "subscription_id": item["subscription_id"], "session_id": item["owner_session_id"],
                "owner": item["owner"], "note": item["note"],
            })
        return [(bot, {"fact_type": EVENT_FACT, "source": SOURCE, "requests_decision": True,
                             "delivery_id": f"{event.event_id}:{bot}", "data": {
                                 "source": event.source, "source_key": event.source_key, "event_id": event.event_id,
                                 "kind": event.kind, "occurred_at": event.occurred_at.isoformat(),
                                 "fields": event.fields, "payload": event.payload, "subscriptions": subscriptions,
                             }}) for bot, subscriptions in by_bot.items()]
    async def accept(self, event: ExternalEvent) -> None:
        subscriptions = self.store.subscriptions(status="active", source_key=event.source_key)
        deliveries = self._deliveries(event, subscriptions)
        if event.source_key.startswith("stream:"):
            if not deliveries:
                return
            self.store.stage_stream(event, deliveries)
        else:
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
            active = self.store.subscriptions(status="active", source_key=key)
            if not active:
                return
            try:
                if key == MAIL_KEY:
                    catch_up = key not in self._fresh
                    self._fresh.discard(key)
                    cursor = self.store.cursor(key)
                    earliest = min(datetime.fromisoformat(item["effective_after"]) for item in active)
                    observed_after = max(datetime.fromisoformat(cursor["last_created_at"]), earliest)
                    # Narrow the external query from subscription definitions, never advance confirmed progress.
                    query = {**cursor, "last_created_at": observed_after.isoformat()}
                    events = self.adapter.events(query, catch_up=catch_up)
                else:
                    events = self.streams.events(key.removeprefix("stream:"))
                async with aclosing(events) as stream:
                    async for event in stream:
                        self.store.error(key, None)
                        failures = 0
                        await self.accept(event)
                raise SourceUnavailable("connection", "事件监听已结束，将重新连接。", retry=True)
            except SourceUnavailable as error:
                self.store.error(key, str(error), error.kind)
                if not error.retry:
                    self._blocked.add(key)
                    return
                await asyncio.sleep(max((5, 15, 30, 60)[min(failures, 3)], error.retry_after or 0))
                failures += 1

    async def _poll(self, key: str) -> None:
        failures = 0
        while self.store.subscriptions(status="active", source_key=key):
            try:
                result = await self.github.poll(key, self.store.poll_cursor(key))
            except SourceUnavailable as error:
                self.store.error(key, str(error), error.kind)
                if not error.retry:
                    self._blocked.add(key)
                    return
                failures += 1
                delay = min(900, self.poll_seconds * 2 ** min(failures, 5))
                if error.kind in {"not_found", "rate_limited"}:
                    delay = max(60, delay)
                await asyncio.sleep(max(delay, error.retry_after or 0))
                continue
            if result is not None:
                subscriptions = self.store.subscriptions(status="active", source_key=key)
                self.store.stage_poll(key, result.cursor, [
                    (event.event_id, bot, fact) for event in result.events
                    for bot, fact in self._deliveries(event, subscriptions)
                ])
                self.changed.set()
            self.store.error(key, None)
            failures = 0
            await asyncio.sleep(self.poll_seconds)

    async def _changed(self) -> None:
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
            if key == MAIL_KEY and self.store.cursor(key) is None:
                self.store.baseline(key, now_iso())
                self._fresh.add(key)
            stream = self._poll(key) if key.startswith("github:") else self._watch(key)
            self._sources[key] = self._group.create_task(stream, name=f"event-source:{key}")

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
