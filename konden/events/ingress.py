"""Subscriptions, per-source snapshots and routing of external changes to Sessions.

Matched deliveries retain their contents until the source snapshot can advance.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from konden.events import github, localgit

EVENT_FACT = "event.received"
SOURCE = "events"
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
ECHO_KINDS = {"opened", "pushed"}


@dataclass(frozen=True, slots=True)
class SessionInfo:
    bot: str
    finished: bool


Deliver = Callable[[str, dict], Awaitable[object]]
Describe = Callable[[str], Awaitable[SessionInfo | None]]


def _failure(code: str, error: str) -> dict:
    return {"ok": False, "code": code, "error": error}


class EventIngress:
    def __init__(self, state_root: Path, deliver: Deliver, describe: Describe):
        self.path = state_root / "event_ingress.json"
        self.deliver = deliver
        self.describe = describe
        self.interval = float(os.environ.get("KONDEN_EVENT_POLL_SECONDS", "30"))
        self.changed = asyncio.Event()
        self.state = (json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file()
                      else {"subscriptions": {}, "snapshots": {}, "branches": {}, "errors": {}})

    def _save(self) -> None:
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.path)

    def register_branch(self, branch: str, session_id: str) -> None:
        if self.state["branches"].get(branch) != session_id:
            self.state["branches"][branch] = session_id
            self._save()

    def subscribe(self, command_id: str, session_id: str, arguments: dict, *, git_repo: str | None = None) -> dict:
        identity = "sub-" + hashlib.sha256(f"{session_id}:{command_id}".encode()).hexdigest()[:10]
        existing = self.state["subscriptions"].get(identity)
        if existing is not None:
            return {"ok": True, "code": "SUBSCRIBED", "data": self._for_model(identity, existing)}
        source = arguments["source"]
        kinds = arguments.get("kinds") or []
        if source == "github":
            repo = arguments.get("repo")
            if type(repo) is not str or not REPO_PATTERN.match(repo):
                return _failure("INVALID_ARGUMENT", "GitHub 订阅需要 repo，格式为 owner/name。")
            allowed = github.KINDS
            key = ["github", repo]
        elif source == "git":
            branch = arguments.get("branch")
            if git_repo is None or type(branch) is not str or not branch:
                return _failure("INVALID_ARGUMENT", "本地 Git 订阅需要已挂载的 project 和 branch。")
            allowed = localgit.KINDS
            key = ["git", git_repo, branch]
        else:
            return _failure("INVALID_ARGUMENT", "source 只能是 github 或 git。")
        if not set(kinds) <= set(allowed):
            return _failure("INVALID_ARGUMENT", f"kinds 只能取 {', '.join(allowed)}。")
        pr = arguments.get("pr")
        if pr is not None and (source != "github" or type(pr) is not int or pr <= 0):
            return _failure("INVALID_ARGUMENT", "pr 只用于 GitHub 订阅，且是正整数。")
        self.state["subscriptions"][identity] = {
            "session_id": session_id, "key": key, "kinds": list(kinds), "pr": pr,
            "note": arguments.get("note") or "", "paused": False}
        self._save()
        self.changed.set()
        return {"ok": True, "code": "SUBSCRIBED", "data": self._for_model(identity, self.state["subscriptions"][identity])}

    def unsubscribe(self, session_id: str, identity: str) -> dict:
        subscription = self.state["subscriptions"].get(identity)
        if subscription is None or subscription["session_id"] != session_id:
            return _failure("SUBSCRIPTION_NOT_FOUND", "没有这条属于你的订阅。")
        del self.state["subscriptions"][identity]
        self._save()
        return {"ok": True, "code": "UNSUBSCRIBED", "data": {"subscription_id": identity}}

    def list(self, session_id: str) -> dict:
        return {"ok": True, "code": "SUBSCRIPTIONS_READ", "data": {"subscriptions": [
            self._for_model(identity, subscription)
            for identity, subscription in self.state["subscriptions"].items()
            if subscription["session_id"] == session_id]}}

    def _for_model(self, identity: str, subscription: dict) -> dict:
        key = subscription["key"]
        shown = {"subscription_id": identity, "source": key[0], "kinds": subscription["kinds"] or "all",
                 "note": subscription["note"]}
        if key[0] == "github":
            shown.update(repo=key[1], pr=subscription["pr"])
        else:
            shown.update(branch=key[2])
        error = self.state["errors"].get(json.dumps(key))
        if error:
            shown["last_error"] = error
        return shown

    async def run(self) -> None:
        while True:
            await self.poll_once()
            self.changed.clear()
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=self.interval)

    async def _deliver_pending(self) -> None:
        pending = self.state["pending"]
        for bot, fact in pending["deliveries"]:
            await self.deliver(bot, fact)
        self.state["snapshots"][pending["key"]] = pending["snapshot"]
        del self.state["pending"]
        self._save()

    async def poll_once(self) -> None:
        if "pending" in self.state:
            await self._deliver_pending()
        keys = {json.dumps(subscription["key"]) for subscription in self.state["subscriptions"].values()
                if not subscription["paused"]}
        for encoded in sorted(keys):
            key = json.loads(encoded)
            try:
                current = await asyncio.to_thread(self._snapshot, key)
            except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError) as error:
                detail = getattr(error, "stderr", None) or str(error)
                self.state["errors"][encoded] = str(detail).strip()[:300]
                self._save()
                continue
            self.state["errors"].pop(encoded, None)
            previous = self.state["snapshots"].get(encoded)
            deliveries = []
            if previous is not None:
                for change in await asyncio.to_thread(self._changes, key, previous, current):
                    deliveries.extend(await self._deliveries(key, change))
            if deliveries:
                self.state["pending"] = {"key": encoded, "snapshot": current, "deliveries": deliveries}
                self._save()
                await self._deliver_pending()
                continue
            self.state["snapshots"][encoded] = current
            self._save()

    @staticmethod
    def _snapshot(key: list) -> dict:
        return github.snapshot(key[1]) if key[0] == "github" else localgit.snapshot(key[1], key[2])

    @staticmethod
    def _changes(key: list, previous: dict, current: dict) -> list[dict]:
        if key[0] == "github":
            return github.changes(key[1], previous, current)
        return localgit.changes(key[1], key[2], previous, current)

    async def _deliveries(self, key: list, change: dict) -> list[tuple[str, dict]]:
        event = github.event_id(change) if key[0] == "github" else localgit.event_id(change)
        by_bot: dict[str, list[dict]] = {}
        owner = self.state["branches"].get(change.get("branch"))
        owner_info = await self.describe(owner) if owner is not None else None
        if owner_info is not None and not owner_info.finished:
            by_bot[owner_info.bot] = []

        for identity, subscription in tuple(self.state["subscriptions"].items()):
            if subscription["paused"] or subscription["key"] != key:
                continue
            if subscription["kinds"] and change["kind"] not in subscription["kinds"]:
                continue
            if subscription["pr"] is not None and subscription["pr"] != change.get("pr"):
                continue
            session_id = subscription["session_id"]
            info = await self.describe(session_id)
            if info is not None and not info.finished:
                by_bot.setdefault(info.bot, []).append({
                    "subscription_id": identity, "session_id": session_id, "note": subscription["note"],
                })

        if owner_info is not None and change["kind"] in ECHO_KINDS:
            by_bot.pop(owner_info.bot, None)

        deliveries = []
        for bot, subscriptions in by_bot.items():
            data = {**change, "subscriptions": subscriptions}
            if owner_info is not None and not owner_info.finished and owner_info.bot == bot:
                data["branch_owner"] = owner
            deliveries.append((bot, {
                "fact_type": EVENT_FACT, "data": data, "delivery_id": f"{event}:{bot}",
                "source": SOURCE, "requests_decision": True,
            }))
        return deliveries
