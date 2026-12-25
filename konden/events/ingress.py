"""Deliver each event once per subscribing session and retry durable deliveries."""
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

from .matcher import matches_filters
from .store import EventStore, now_iso
from .supervisor import ADAPTERS_FILENAME, ManagedCliAdapter, load_adapter_specs
from .types import (
    AS_USER,
    BUILTIN_SOURCES,
    DELIVERIES,
    EVENT_FACT,
    NORMAL,
    SOURCE,
    DeliveryUnavailable,
    ExternalEvent,
    SourceUnavailable,
    TargetDeleted,
    parse_external_event,
)


@dataclass(frozen=True, slots=True)
class SessionInfo:
    bot: str
    finished: bool
    role: str | None = None


Deliver = Callable[[str, dict], Awaitable[object]]
Describe = Callable[[str], Awaitable[SessionInfo | None]]
MAIL_KEY = "mail:agently"
SENDER = re.compile(r"^(?:[^\s@<>]+)?@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z0-9-]+$", re.I)
REPO = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})/[a-z0-9_.-]{1,100}", re.I | re.ASCII)
AUTHOR = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})(?:\[bot\])?", re.I | re.ASCII)
SOURCE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")
AUTH_BLOCKS = {"unauthorized", "not_installed", "protocol"}


def _failure(code: str, error: str) -> dict:
    return {"ok": False, "code": code, "error": error}


def subscription_id(session_id: str, command_id: str) -> str:
    return "sub-" + hashlib.sha256(f"{session_id}:{command_id}".encode()).hexdigest()[:24]


def event_delivery_id(source_key: str, event_id: str, scope: str) -> str:
    """Derive one collision-free delivery id from (source_key, event_id, target scope)."""
    encoded = json.dumps([source_key, event_id, scope], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "evd-" + hashlib.sha256(encoded).hexdigest()[:24]


class EventIngress:
    def __init__(
        self,
        state_root: Path,
        deliver: Deliver,
        describe: Describe,
        *,
        adapter=None,
        github=None,
        cli_adapters: dict[str, ManagedCliAdapter] | None = None,
    ):
        from .github import GitHub
        from .mail_agently import AgentlyMail

        self.state_root = state_root
        self.store = EventStore(state_root)
        self.deliver, self.describe = deliver, describe
        self.adapter = adapter if adapter is not None else AgentlyMail(state_root)
        self.github = github if github is not None else GitHub(state_root)
        self._adapters_from_file = cli_adapters is None
        self._adapters_error: str | None = None
        self.cli_adapters: dict[str, ManagedCliAdapter] = dict(cli_adapters or {})
        self._read_adapters()
        self.poll_seconds = float(os.environ.get("KONDEN_GITHUB_POLL_SECONDS", "45"))
        if not math.isfinite(self.poll_seconds) or self.poll_seconds <= 0:
            raise ValueError("KONDEN_GITHUB_POLL_SECONDS must be positive and finite")
        self.changed = asyncio.Event()
        self._mutation = asyncio.Lock()
        self._delivery_lock = asyncio.Lock()
        self._reconciliation = asyncio.Lock()
        self._sources: dict[str, asyncio.Task] = {}
        self._blocked: set[str] = set()
        self._fresh: set[str] = set()
        self._retry_at: dict[str, float] = {}
        self._group: asyncio.TaskGroup | None = None

    def _read_adapters(self) -> set[str]:
        """Return the sources whose configuration changed. An invalid file keeps what already runs."""
        if not self._adapters_from_file:
            return set()
        try:
            specs = load_adapter_specs(self.state_root)
        except ValueError as error:
            self._adapters_error = f"接入配置无法读取：{error}"
            return set()
        self._adapters_error = None
        current = {name: adapter.spec for name, adapter in self.cli_adapters.items()}
        changed = {name for name in current.keys() | specs.keys() if current.get(name) != specs.get(name)}
        for name in changed:
            self.cli_adapters.pop(name, None)
            if name in specs:
                self.cli_adapters[name] = ManagedCliAdapter(specs[name])
        return changed

    async def _reload_adapters(self) -> None:
        async with self._reconciliation:
            changed = self._read_adapters()
            for name in changed:
                self._blocked.discard(f"cli:{name}")
                self.store.error(f"{name}:*", None)
                task = self._sources.pop(f"cli:{name}", None)
                if task is not None:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
        if changed:
            await self._changed()

    async def _owner(self, session_id: str) -> SessionInfo | None:
        info = await self.describe(session_id)
        if info is None or info.finished:
            return None
        bot = await self.describe(info.bot)
        return info if bot is not None and not bot.finished else None

    @staticmethod
    def _validate_delivery(delivery: object, source: str, filters: object) -> None:
        if delivery not in DELIVERIES:
            raise ValueError("delivery 只能是 normal、urgent 或 user。")
        if delivery == AS_USER and (source in BUILTIN_SOURCES or not filters):
            # A mail sender can be forged and a PR author is not the one speaking.
            raise ValueError("user 只用于能确认发送者账号的外部应用，并须用 filters 限定到用户本人的账号。")

    @staticmethod
    def _validate(arguments: dict) -> tuple[str, dict]:
        from .github import KINDS

        if not isinstance(arguments, dict):
            raise ValueError("请提供订阅参数。")
        note = arguments.get("note", "")
        if type(note) is not str or len(note) > 2000:
            raise ValueError("关注说明最多 2000 字。")
        source = arguments.get("source")
        if type(source) is not str or not source.strip():
            raise ValueError("请提供有效的事件来源 source。")
        source = source.strip().lower()
        delivery = arguments.get("delivery", NORMAL)
        arguments = {key: value for key, value in arguments.items() if key != "delivery"}
        EventIngress._validate_delivery(delivery, source, arguments.get("filters"))
        if source == "mail":
            if set(arguments) - ({"source", "sender", "note"}):
                raise ValueError("邮箱订阅只接受发件人筛选与关注说明。")
            sender = arguments.get("sender", "")
            if type(sender) is not str or len(sender) > 254 or (sender.strip() and not SENDER.fullmatch(sender.strip())):
                raise ValueError("发件人须为完整邮箱或 @example.com 域名。留空接收全部。")
            return MAIL_KEY, ({"sender": sender.strip().lower()} if sender.strip() else {})
        if source == "github":
            if set(arguments) - ({"source", "repo", "pr", "author", "kinds", "note"}):
                raise ValueError("请选择邮箱或 GitHub，并提供该来源支持的参数。")
            repo = arguments.get("repo")
            if type(repo) is not str or not REPO.fullmatch(repo.strip()) or repo.strip().split("/")[1] in {".", ".."}:
                raise ValueError("请输入 owner/name 格式的 GitHub 仓库。")
            repo = repo.strip().lower()
            filters: dict[str, object] = {"repo": repo}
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
        if not SOURCE_NAME.fullmatch(source):
            raise ValueError("source 须为小写字母开头的短标识（如 mail、github、feishu、crm）。")
        if set(arguments) - ({"source", "source_key", "kinds", "filters", "note"}):
            raise ValueError("通用外部来源只支持 source、source_key、kinds、filters、note。")
        raw_key = arguments.get("source_key")
        if raw_key is not None:
            if type(raw_key) is not str or not raw_key.strip() or not raw_key.strip().startswith(source + ":"):
                raise ValueError(f"source_key 必须以 '{source}:' 开头。")
            source_key = raw_key.strip()
        else:
            source_key = f"{source}:*"
        filters = {}
        if "kinds" in arguments:
            kinds = arguments["kinds"]
            if type(kinds) is not list or any(type(k) is not str or not k.strip() for k in kinds):
                raise ValueError("kinds 必须是非空字符串列表。")
            filters["kinds"] = sorted({k.strip() for k in kinds})
        if "filters" in arguments:
            raw_filters = arguments["filters"]
            if not isinstance(raw_filters, dict):
                raise ValueError("filters 必须是键值对象。")
            for k, v in raw_filters.items():
                if type(k) is not str or not k.strip():
                    raise ValueError("filters 键必须是非空字符串。")
                if v is not None and type(v) not in (str, int, float, bool, list):
                    raise ValueError(f"filters.{k} 只支持标量或列表值。")
                if isinstance(v, list) and any(type(item) not in (str, int, float, bool) for item in v):
                    raise ValueError(f"filters.{k} 列表元素只支持标量值。")
                filters[k.strip()] = v
        return source_key, filters

    async def _readiness(self, key: str | None, *, refresh: bool) -> dict:
        if key == MAIL_KEY:
            return await self.adapter.readiness(refresh=refresh)
        if key is None or key.startswith("github:"):
            return await self.github.readiness(key, refresh=refresh)
        source = key.split(":", 1)[0]
        cli = self.cli_adapters.get(source)
        if cli is not None:
            return await cli.readiness(refresh=refresh)
        if self._adapters_error is not None:
            return {"source": source, "source_key": key, "label": source, "ready": False,
                    "status": "invalid_config", "message": self._adapters_error}
        return {
            "source": source,
            "source_key": key,
            "label": f"{source}（本机 Push）",
            "ready": True,
            "status": "ready",
            "message": None,
        }

    async def _sources_ready(self, items: list[dict], *, refresh: bool = False, subscribed_only=False) -> list[dict]:
        await self._reload_adapters()
        active = {item["source_key"] for item in items if item["status"] not in {"expired", "cancelled"}}
        cli_keys = {f"{name}:*" for name in self.cli_adapters}
        if subscribed_only:
            keys: list[str | None] = sorted(active)
        else:
            extras = sorted((active | cli_keys) - {MAIL_KEY})
            keys = [MAIL_KEY, None, *extras]
        readiness = await asyncio.gather(*(self._readiness(key, refresh=refresh) for key in keys))
        for key, result in zip(keys, readiness, strict=True):
            if key is None:
                continue
            error = self.store.source_state(key)
            if not error and ":" in key:
                source = key.split(":", 1)[0]
                error = self.store.source_state(f"{source}:*")
            if error.get("error_kind") not in AUTH_BLOCKS:
                if error.get("last_error"):
                    result.setdefault("last_error", error["last_error"])
                continue
            if refresh and result["ready"]:
                self.store.error(key, None)
                source_prefix = key.split(":", 1)[0]
                self.store.error(f"{source_prefix}:*", None)
                self._blocked.discard(key)
                self._blocked.discard(f"cli:{source_prefix}")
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
            return _failure("SESSION_FINISHED", "该会话已结束，无法创建订阅。")
        await self._reload_adapters()
        readiness = await self._readiness(key, refresh=True)
        if not readiness["ready"]:
            self.store.error(key, readiness["message"], readiness["status"])
            return _failure("SOURCE_UNAVAILABLE", readiness["message"])
        source = arguments["source"].strip().lower()
        if source == "github" and self.store.poll_cursor(key) is None:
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
        item = {
            "subscription_id": identity, "bot_session_id": info.bot, "owner_session_id": session,
            "owner": "main" if session == info.bot else session,
            "created_by": "bot" if command else "user", "source": source, "source_key": key,
            "filters": filters, "note": arguments.get("note", ""), "status": "active",
            "effective_after": now, "created_at": now, "updated_at": now,
            "delivery": arguments.get("delivery", NORMAL),
        }
        model_data = self._for_model(item, role=info.role) if command else None
        result = self.store.create(item, command=command, model_data=model_data)
        self.store.error(key, None)
        self._blocked.discard(key)
        self._blocked.discard(f"cli:{source}")
        await self._changed()
        return result

    def _shown(self, item: dict) -> dict:
        error = self.store.source_state(item["source_key"])
        if not error.get("last_error"):
            error = self.store.source_state(f"{item['source']}:*")
        return {**item, "last_error": error.get("last_error"), "error_kind": error.get("error_kind")}

    def _for_model(self, item: dict, *, role: str | None = None) -> dict:
        """Model-facing subscription view: single unambiguous owner, no legacy bot_session_id."""
        shown = self._shown(item)
        shown.pop("bot_session_id", None)
        shown.pop("owner_session_id", None)
        if role:
            shown["owner_role"] = role
        return shown

    async def _role_for(self, session_id: str) -> str | None:
        info = await self.describe(session_id)
        return None if info is None else info.role

    async def list(self, session_id: str) -> dict:
        info = await self._owner(session_id)
        if info is None:
            return _failure("SESSION_FINISHED", "该会话已结束。")
        items = self.store.subscriptions(info.bot)
        sources = await self._sources_ready(items, subscribed_only=True)
        roles: dict[str, str | None] = {}
        subscriptions = []
        for item in items:
            owner_id = item["owner_session_id"]
            if owner_id not in roles:
                roles[owner_id] = await self._role_for(owner_id)
            subscriptions.append(self._for_model(item, role=roles[owner_id]))
        return {"ok": True, "code": "SUBSCRIPTIONS_READ", "data": {
            "subscriptions": subscriptions, "sources": sources,
            "adapters_file": str(self.state_root / ADAPTERS_FILENAME),
            **({"adapters_error": self._adapters_error} if self._adapters_error else {}),
        }}

    async def set_delivery(self, session_id: str, identity: str, delivery: object, *, command_id: str) -> dict:
        async with self._mutation:
            original = self.store.result(session_id, command_id)
            if original is not None:
                return original
            info, item = await self._owner(session_id), self.store.get(identity)
            if info is None or item is None or item["bot_session_id"] != info.bot or (
                session_id != info.bot and item["owner_session_id"] != session_id
            ) or item["status"] in {"expired", "cancelled"}:
                return _failure("SUBSCRIPTION_NOT_FOUND", "没有这条可由你管理的订阅。")
            try:
                self._validate_delivery(delivery, item["source"], item["filters"])
            except ValueError as error:
                return _failure("INVALID_ARGUMENT", str(error))
            if delivery == AS_USER and item["owner_session_id"] != info.bot:
                return _failure("INVALID_ARGUMENT", "只有 main 自己的订阅可以设为 user。")
            owner_role = await self._role_for(item["owner_session_id"])
            return self.store.set_delivery(
                identity, delivery, command=(session_id, command_id),
                format_data=lambda updated: self._for_model(updated, role=owner_role),
            )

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
        subs = self.store.subscriptions(bot_session_id)
        sources = await self._sources_ready(subs, refresh=refresh)
        return {
            "subscriptions": [self._shown(item) for item in subs],
            "recent_deliveries": self.store.recent(bot_session_id),
            "sources": sources,
        }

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
                    return _failure("SESSION_FINISHED", "该会话已结束。")
                key = item["source_key"]
                await self._reload_adapters()
                readiness = await self._readiness(key, refresh=True)
                if not readiness["ready"]:
                    self.store.error(key, readiness["message"], readiness["status"])
                    return _failure("SOURCE_UNAVAILABLE", readiness["message"])
                if key == MAIL_KEY and not self.store.subscriptions(status="active", source_key=key):
                    self._fresh.add(MAIL_KEY)
                self.store.error(key, None)
                self.store.error(f"{item['source']}:*", None)
                self._blocked.discard(key)
                self._blocked.discard(f"cli:{item['source']}")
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
        return matches_filters(event, filters)

    def _deliveries(self, event: ExternalEvent, subscriptions: list[dict]) -> list[tuple[str, dict]]:
        by_owner: dict[str, list[dict]] = {}
        base_data = {
            "source": event.source,
            "source_key": event.source_key,
            "event_id": event.event_id,
            "kind": event.kind,
            "occurred_at": event.occurred_at.isoformat(),
            "fields": event.fields,
            "payload": event.payload,
        }
        if event.group_key is not None:
            base_data["group_key"] = event.group_key

        for item in subscriptions:
            if event.occurred_at <= datetime.fromisoformat(item["effective_after"]):
                continue
            if not self._matches(event, item["filters"]):
                continue
            sub_ref = {
                "subscription_id": item["subscription_id"],
                "session_id": item["owner_session_id"],
                "owner": item["owner"],
                "note": item["note"],
                "delivery": item["delivery"],
            }
            by_owner.setdefault(item["owner_session_id"], []).append(sub_ref)

        return [
            (
                owner,
                {
                    "fact_type": EVENT_FACT,
                    "source": SOURCE,
                    "requests_decision": True,
                    "delivery_id": event_delivery_id(event.source_key, event.event_id, f"main:{owner}"),
                    "data": {**base_data, "subscriptions": subs,
                             "delivery": max((item["delivery"] for item in subs), key=DELIVERIES.index)},
                },
            )
            for owner, subs in by_owner.items()
        ]

    def _active_subscriptions_for(self, event: ExternalEvent) -> list[dict]:
        exact = self.store.subscriptions(status="active", source_key=event.source_key)
        wildcard_key = f"{event.source}:*"
        if wildcard_key == event.source_key:
            return exact
        wild = self.store.subscriptions(status="active", source_key=wildcard_key)
        return [*exact, *wild]

    async def accept(self, event: ExternalEvent) -> bool:
        subscriptions = self._active_subscriptions_for(event)
        deliveries = self._deliveries(event, subscriptions)
        if event.source_key == MAIL_KEY:
            accepted = self.store.stage(event, deliveries)
        else:
            accepted = self.store.stage_external(event, deliveries)
        self.changed.set()
        return accepted

    async def push(self, raw_event: dict) -> dict[str, object]:
        """Validate and durably accept an externally pushed ExternalEvent."""
        event = parse_external_event(raw_event)
        if event.source in BUILTIN_SOURCES:
            raise ValueError(f"内置来源 {event.source} 不允许通过本机 Push 接口写入。")
        inserted = await self.accept(event)
        await self.deliver_pending()
        return {"ok": True, "ack": event.event_id, "duplicate": not inserted}

    async def deliver_pending(self) -> None:
        # Push and the background loop must take the pending snapshot under the same lock.
        async with self._delivery_lock:
            await self._drain_pending()

    async def _drain_pending(self) -> None:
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
                self.store.failed(identity, "目标暂时无法接收，将自动重试。")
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
                catch_up = key not in self._fresh
                self._fresh.discard(key)
                cursor = self.store.cursor(key)
                earliest = min(datetime.fromisoformat(item["effective_after"]) for item in active)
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
                await asyncio.sleep(max((5, 15, 30, 60)[min(failures, 3)], error.retry_after or 0))
                failures += 1

    async def _watch_cli(self, source: str) -> None:
        adapter = self.cli_adapters[source]
        state_key = f"{source}:*"
        failures = 0
        while any(item["source"] == source for item in self.store.subscriptions(status="active")):
            try:
                def on_status(state: str, message: str | None) -> None:
                    if state == "ok":
                        self.store.error(state_key, None)

                async def on_event(event: ExternalEvent) -> None:
                    nonlocal failures
                    self.store.error(state_key, None)
                    failures = 0
                    await self.accept(event)

                await adapter.stream(on_event, on_status)
            except SourceUnavailable as error:
                self.store.error(state_key, str(error), error.kind)
                if not error.retry:
                    self._blocked.add(f"cli:{source}")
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
        active = self.store.subscriptions(status="active")
        wanted: set[str] = set()
        for item in active:
            key = item["source_key"]
            source = item["source"]
            if key == MAIL_KEY or key.startswith("github:"):
                wanted.add(key)
            elif source in self.cli_adapters:
                wanted.add(f"cli:{source}")
        for key, task in tuple(self._sources.items()):
            if key not in wanted or task.done():
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                del self._sources[key]
        for key in wanted - self._sources.keys() - self._blocked:
            if key == MAIL_KEY:
                if self.store.cursor(key) is None:
                    self.store.baseline(key, now_iso())
                    self._fresh.add(key)
                stream = self._watch(key)
            elif key.startswith("github:"):
                stream = self._poll(key)
            elif key.startswith("cli:"):
                stream = self._watch_cli(key.removeprefix("cli:"))
            else:
                continue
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
