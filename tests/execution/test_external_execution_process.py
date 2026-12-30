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
from konden.assistant.inputs import InputConflict
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.external_execution.registry import ExternalAgent, ExternalAgents
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action

pytestmark = [pytest.mark.process, pytest.mark.usefixtures("manual_self")]


class Host:
    def __init__(self, root):
        self.home = KondenHome(root / "home")
        self.home.initialize()
        self.store = SessionStore(self.home.runtime_sessions_root)
        self.command_environment = dict(os.environ)
        bot = SimpleNamespace(name="Ada", projects=[])
        self.agents = SimpleNamespace(by_session=AsyncMock(return_value=bot))
        self.notifications = []

    async def external_changed(self, owner, fact_type):
        self.notifications.append((owner, fact_type))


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


@pytest.mark.parametrize(("stage", "status", "event"), [
    ("prompt", "unknown", "unknown"),
    ("close", "ended", "finished"),
])
def test_rpc_error_after_acceptance_preserves_result_and_wakes_owner(tmp_path, stage, status, event):
    async def scenario():
        host, execution = await start(tmp_path)
        if stage == "close":
            (tmp_path / "close-error").touch()
        try:
            result = await execution.operate(DELEGATE, "bot", {
                "agent": None, "cwd": str(tmp_path), "command_id": "delegation",
                "brief": "RPC_ERROR" if stage == "prompt" else "finish",
            })
            assert result["code"] == "EXTERNAL_ACCEPTED"
            async with asyncio.timeout(10):
                while not host.notifications:
                    await asyncio.sleep(.02)
            task = (await tasks(host))["delegation"]
            assert task.status == status
            if stage == "close":
                assert task.reply == "finished"
            assert host.notifications == [("bot", f"external.execution.{event}")]
        finally:
            await execution.close()

    asyncio.run(scenario())


def test_stop_reaps_command_before_return_and_instruction_resumes(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            result = await execution.operate(DELEGATE, "bot", {"agent": None, "cwd": str(tmp_path), "brief": "COMMAND", "command_id": "delegation"})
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
            assert any(fact == f"{SOURCE}.finished" for _, fact in host.notifications)
        finally:
            await execution.close()
    asyncio.run(scenario())


def test_request_identity_and_only_user_remembers_permission(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        await host.store.create("main", directory=tmp_path)
        journal = host.store.journal("main")
        try:
            await execution.operate(DELEGATE, "main", {"agent": None, "cwd": str(tmp_path), "brief": "PERMISSION", "command_id": "delegation"})
            async def pending():
                return len(project_tasks(await journal.snapshot("main"))["delegation"].requests) == 2
            await until(pending)
            first, second = project_tasks(await journal.snapshot("main"))["delegation"].requests
            assert first != second
            invalid = await execution.operate(DECIDE, "main", {"request": first, "decision": "allow_always", "reason": "cannot", "command_id": "bad"})
            assert invalid["code"] == "EXTERNAL_ONCE_ONLY"
            assert not (tmp_path / "decision-int.json").exists()
            await execution.operate(DECIDE, "main", {"request": first, "decision": "user", "reason": "请确认", "command_id": "escalate"})
            invalid = await execution.operate(DECIDE, "main", {"request": first, "decision": "allow_once", "reason": "cannot", "command_id": "proxy"})
            assert invalid["code"] == "EXTERNAL_USER_DECISION_REQUIRED"
            await execution.operate(DECIDE, "main", {"request": first, "decision": "allow_always", "reason": "user", "command_id": "click"}, actor="user")
            await execution.operate(DECIDE, "main", {"request": second, "decision": "reject_once", "reason": "no", "command_id": "deny"})
            async def ended():
                return project_tasks(await journal.snapshot("main"))["delegation"].status == "ended"
            await until(ended)
            assert json.loads((tmp_path / "decision-int.json").read_text())["outcome"]["optionId"] == "allow_always"
            assert json.loads((tmp_path / "decision-str.json").read_text())["outcome"]["optionId"] == "reject_once"
            events = await journal.snapshot("main")
            assert all(event.causation_id == "delegation" for event in events if isinstance(event.payload, DomainFactCommitted)
                       and event.payload.fact_type.startswith(SOURCE))
        finally:
            await execution.close()
    asyncio.run(scenario())


def test_busy_session_is_reported_without_retry_or_new_delegation(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        try:
            await execution.operate(DELEGATE, "bot", {"agent": None, "cwd": str(tmp_path), "brief": "finish", "command_id": "delegation"})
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
            await execution.operate(DELEGATE, "bot", {"agent": None, "cwd": str(tmp_path), "brief": "PERMISSION", "command_id": "delegation"})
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

def test_main_routes_only_escalated_requests_and_wakes_for_reply(tmp_path):
    async def scenario():
        host, execution = await start(tmp_path)
        llm = AsyncMock()
        delegated = False
        reported = asyncio.Event()

        async def chat(messages, model, tools, **kwargs):
            nonlocal delegated
            if not delegated:
                assert any(t["function"]["name"] == DELEGATE for t in tools)
                delegated = True
                return action(DELEGATE, brief="PERMISSION")
            tasks = project_tasks(await journal.snapshot("main"))
            for task in tasks.values():
                for request in task.requests.values():
                    if request.status == "bot":
                        return action(DECIDE, request=request.id, decision="user", reason="confirm")
                if task.status == "ended" and task.reply == "finished":
                    reported.set()
            return action("rest")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(host.home, config, None) as main:
            journal = host.store.journal("main")
            await main.send("external", delivery_id="initial")

            async def both():
                return len((await main.conversation())["approvals"]) == 2

            await until(both)
            snapshot = await main.conversation()
            agent, = snapshot["agents"]
            assert agent["state"] == "waiting" and agent["name"] == "Fixture"
            first, second = snapshot["approvals"]
            assert first["request"] != second["request"]
            with pytest.raises(InputConflict):
                await main.decide_external("other", first["request"], "allow_once")
            await main.decide_external("main", first["request"], "reject_once")
            with pytest.raises(InputConflict):
                await main.decide_external("main", first["request"], "allow_once")
            assert (await main.conversation())["approvals"] == [second]
            await main.decide_external("main", second["request"], "reject_once")
            await asyncio.wait_for(reported.wait(), 15)
            assert not (await main.conversation())["approvals"]
        await execution.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("root", ["main", "self"])
def test_parent_stop_expires_child_permissions_without_user_cards_or_restart(tmp_path, root):
    """A delegate must not bypass main by forwarding an ACP request to the user."""
    async def scenario():
        host, execution = await start(tmp_path)
        llm = AsyncMock()
        address = None
        stop = False
        choices = []

        async def chat(messages, model, tools, **kwargs):
            nonlocal address, stop
            origin = assignment(messages)
            if not origin:
                if stop:
                    stop = False
                    return action("rest", target=address, reason="cancel")
                if address is None:
                    return result("delegate", task="external")
                return action("rest")
            if address is None:
                address = origin["address"]
                return action(DELEGATE, brief="PERMISSION")
            choices.extend(tool["function"]["parameters"]["properties"]["decision"]["enum"]
                           for tool in tools if tool["function"]["name"] == DECIDE)
            return action("rest")

        llm.chat.side_effect = chat
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        async with open_main_session(host.home, config, None) as main:
            async def trigger(key):
                if root == "self":
                    await main.dreams.request(key)
                else:
                    await main.send(key, delivery_id=key)
                await main._host.workers.wait_idle(root)

            await trigger("start")

            async def pending():
                if address is None or not choices:
                    return False
                task, = project_tasks(await host.store.journal(address).snapshot(address)).values()
                return len(task.requests) == 2

            await until(pending)
            assert all(set(options) == {"allow_once", "reject_once"} for options in choices)
            task, = project_tasks(await host.store.journal(address).snapshot(address)).values()
            denied = await main._host.route(DECIDE, address, {
                "request": next(iter(task.requests)), "decision": "user", "reason": "confirm", "command_id": "invalid",
            })
            assert denied["code"] == "MAIN_ONLY"
            assert not (await main.conversation())["approvals"]
            stop = True
            await trigger("cancel")
            assert not (await main.conversation())["approvals"]
            events = await host.store.journal(address).snapshot(address)
            assert {r.status for r in project_tasks(events)[task.task].requests.values()} == {"expired"}
            terminal, = [e.payload for e in events if isinstance(e.payload, DomainFactCommitted)
                         and e.payload.fact_type == f"{SOURCE}.finished"]
            assert not terminal.requests_decision
        await execution.close()

    asyncio.run(scenario())


def test_acp_preferences_survive_resume_and_changed_defaults(tmp_path):
    """A follow-up must not silently change model, effort or permissions after settings are edited."""
    async def scenario():
        host, execution = await start(tmp_path)
        original = execution.registry.read().agents[0]
        configured = original.model_copy(update={"mode": "readonly", "options": {"model": "plus", "thought_level": "deep"}})
        execution.registry.save(ExternalAgents(agents=[configured]))
        try:
            for number in (1, 2):
                if number == 1:
                    result = await execution.operate(DELEGATE, "bot", {
                        "agent": "fixture", "cwd": str(tmp_path), "brief": "ENV", "command_id": "prefs"})
                else:
                    execution.registry.save(ExternalAgents(agents=[original]))
                    result = await execution.operate(INSTRUCT, "bot", {
                        "task": "prefs", "text": "ENV", "command_id": "follow"}, actor="user")
                assert result["ok"]

                async def ended():
                    return (await tasks(host))["prefs"].status == "ended"

                await until(ended)
                observed = json.loads((tmp_path / "env.json").read_text(encoding="utf-8"))
                assert observed["selection"] == {"engine": "plus", "depth": "deep"}
                assert observed["modes_set"] == ["readonly"]
                (tmp_path / "env.json").unlink()
        finally:
            await execution.close()

    asyncio.run(scenario())


def test_optional_mode_skips_set_mode_and_strips_host_antigravity_env(tmp_path):
    """Protect generic ACP agents with mode=None and ensure host ANTIGRAVITY_* vars do not leak to child agents."""
    async def scenario():
        host = Host(tmp_path)
        host.command_environment = {**os.environ, "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9999"}
        await host.store.create("bot", directory=tmp_path)
        execution = ExternalExecution(host)
        agent = ExternalAgent(
            id="fixture",
            name="Fixture",
            command=[sys.executable, "-u", str(Path(__file__).resolve().parents[1] / "fixtures/acp_agent.py")],
            mode=None,
            env={"CUSTOM_TOKEN": "scoped-secret"},
        )
        execution.registry.save(ExternalAgents(agents=[agent], default="fixture"))
        try:
            checked = await execution.check(agent)
            assert checked["ok"] is True
            assert "默认权限配置" in checked["message"]
            result = await execution.operate(DELEGATE, "bot", {"agent": None, "cwd": str(tmp_path), "brief": "ENV", "command_id": "env-run"})
            assert result["ok"] is True

            async def ended():
                return (await tasks(host))["env-run"].status == "ended"
            await until(ended)
            observed = json.loads((tmp_path / "env.json").read_text(encoding="utf-8"))
            assert observed["antigravity_host"] is None
            assert observed["custom_token"] == "scoped-secret"
            assert observed["modes_set"] == []
        finally:
            await execution.close()

    asyncio.run(scenario())
