"""Observable round ownership, request authority and restart semantics over real stdio."""
import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from konden.assistant.external_execution import (
    DECIDE,
    DELEGATE,
    INSTRUCT,
    SOURCE,
    STOP,
    project_tasks,
)
from konden.assistant.host.external_execution import ExternalExecution
from konden.assistant.host.session_store import SessionStore
from konden.external_execution.registry import ExternalAgent, ExternalAgents
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted

pytestmark = pytest.mark.process


class Host:
    def __init__(self, root):
        self.home = KondenHome(root / "home")
        self.home.initialize()
        self.store = SessionStore(self.home.runtime_sessions_root)
        self.command_environment = dict(os.environ)
        self.intentionally_stopped = set()
        bot = SimpleNamespace(name="Ada", projects=[SimpleNamespace(name="demo", worktree=str(root))])
        self.agents = SimpleNamespace(by_session=AsyncMock(return_value=bot))
        self.notifications = []
        self.watchers = []

    def _track(self, _owner, task):
        self.watchers.append(task)

    async def request(self, operation, owner, arguments):
        assert operation == "fact"
        self.notifications.append((owner, arguments))


async def start(root):
    host = Host(root)
    await host.store.create("bot", directory=root)
    execution = ExternalExecution(host)
    execution.registry.save(ExternalAgents(agents=[ExternalAgent(id="fixture", name="Fixture", command=[
        sys.executable, "-u", str(Path(__file__).resolve().parents[1] / "fixtures/acp_agent.py")])]))
    return host, execution


async def until(predicate):
    async with asyncio.timeout(15):
        while not await predicate():
            await asyncio.sleep(.02)


async def tasks(host):
    return project_tasks(await host.store.journal("bot").snapshot("bot"))


def test_stop_reaps_command_before_return_and_instruction_resumes(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            result = await execution.operate(DELEGATE, "bot", {"agent": "fixture", "project": "demo", "brief": "COMMAND", "command_id": "delegation"})
            assert result["ok"] is True
            async def started():
                return (tmp_path / "command-started").exists()
            await until(started)
            result = await execution.operate(INSTRUCT, "bot", {"task": "delegation", "text": "continue", "command_id": "instruction"}, actor="user")
            assert result["ok"] is True
            async def ended():
                return (await tasks(host))["delegation"].status == "ended"
            await until(ended)
            await asyncio.sleep(2.1)
            assert not (tmp_path / "late-write").exists()
            task = (await tasks(host))["delegation"]
            assert task.round == 2 and task.reply == "continued"
            assert task.instructions[-1]["actor"] == "user"
            assert not execution.live
            assert any(fact["fact_type"] == f"{SOURCE}.finished" for _, fact in host.notifications)
        finally:
            await execution.close()
    asyncio.run(scenario())


def test_request_identity_and_only_user_remembers_permission(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            await execution.operate(DELEGATE, "bot", {"agent": "fixture", "project": "demo", "brief": "PERMISSION", "command_id": "delegation"})
            async def pending():
                return len((await tasks(host))["delegation"].requests) == 2
            await until(pending)
            first, second = (await tasks(host))["delegation"].requests
            assert first != second
            invalid = await execution.operate(DECIDE, "bot", {"request": first, "decision": "allow_always", "reason": "cannot", "command_id": "bad"})
            assert invalid["code"] == "EXTERNAL_ONCE_ONLY"
            assert not (tmp_path / "decision-int.json").exists()
            await execution.operate(DECIDE, "bot", {"request": first, "decision": "user", "reason": "请确认", "command_id": "escalate"})
            invalid = await execution.operate(DECIDE, "bot", {"request": first, "decision": "allow_once", "reason": "cannot", "command_id": "proxy"})
            assert invalid["code"] == "EXTERNAL_USER_DECISION_REQUIRED"
            await execution.operate(DECIDE, "bot", {"request": first, "decision": "allow_always", "reason": "user", "command_id": "click"}, actor="user")
            await execution.operate(DECIDE, "bot", {"request": second, "decision": "reject_once", "reason": "no", "command_id": "deny"})
            async def ended():
                return (await tasks(host))["delegation"].status == "ended"
            await until(ended)
            assert json.loads((tmp_path / "decision-int.json").read_text())["outcome"]["optionId"] == "allow_always"
            assert json.loads((tmp_path / "decision-str.json").read_text())["outcome"]["optionId"] == "reject_once"
            events = await host.store.journal("bot").snapshot("bot")
            assert all(event.causation_id == "delegation" for event in events if isinstance(event.payload, DomainFactCommitted)
                       and event.payload.fact_type.startswith(SOURCE))
        finally:
            await execution.close()
    asyncio.run(scenario())


def test_busy_session_is_reported_without_retry_or_new_delegation(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            await execution.operate(DELEGATE, "bot", {"agent": "fixture", "project": "demo", "brief": "finish", "command_id": "delegation"})
            async def ended():
                return (await tasks(host))["delegation"].status == "ended"
            await until(ended)
            (tmp_path / "busy").write_text("yes")
            result = await execution.operate(INSTRUCT, "bot", {"task": "delegation", "text": "continue", "command_id": "instruction"})
            assert result["code"] == "EXTERNAL_SESSION_IN_USE"
            assert len(await tasks(host)) == 1
            assert (await tasks(host))["delegation"].status == "unavailable"
            assert not (tmp_path / "resumed").exists()
        finally:
            await execution.close()
    asyncio.run(scenario())


def test_stop_expires_waiting_requests_and_late_decision_cannot_authorize(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            await execution.operate(DELEGATE, "bot", {"agent": "fixture", "project": "demo", "brief": "PERMISSION", "command_id": "delegation"})
            async def pending():
                return len((await tasks(host))["delegation"].requests) == 2
            await until(pending)
            request = next(iter((await tasks(host))["delegation"].requests))
            await execution.operate(STOP, "bot", {"task": "delegation", "command_id": "stop"}, actor="user")
            task = (await tasks(host))["delegation"]
            assert task.status == "ended"
            assert all(item.status == "expired" for item in task.requests.values())
            assert not execution.live
            late = await execution.operate(DECIDE, "bot", {"request": request, "decision": "allow_once", "reason": "late", "command_id": "late"})
            assert late["code"] == "EXTERNAL_REQUEST_EXPIRED"
        finally:
            await execution.close()
    asyncio.run(scenario())
