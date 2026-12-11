"""Durable child close stops resources and preserves caller-owned directories."""
import asyncio
from pathlib import Path
import sys
from unittest.mock import AsyncMock

import pytest

from konden.assistant.agents import AgentCreated, fact_arguments
from konden.assistant.external_execution import DELEGATE, project_tasks
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.subtasks import (
    FINISH_REQUESTED,
    REPLY_FACT,
    DelegateIntent,
    project_returned,
    task_fact_arguments,
)
from konden.external_execution.registry import ExternalAgent, ExternalAgents
from konden.paths import KondenHome
from konden.runtime import AgentRuntime, DomainFactCommitted

pytestmark = pytest.mark.process


async def setup(tmp_path):
    directory = tmp_path / "work"
    directory.mkdir()
    home = KondenHome(tmp_path / "home")
    store = SessionStore(home.runtime_sessions_root)
    host = HostSupervisor(store, None, home, None, llm=None)
    await store.create("bot", directory=directory, initial_fact=fact_arguments(
        AgentCreated(name="Bot", directory=str(directory)), delivery_id="created"))
    child = "bot/sub-work"
    await store.create(child, directory=directory, initial_fact=task_fact_arguments(
        DelegateIntent("work", "bot", child, "核对", handoff="只做已授权的工作。")))
    # Historical worktree records must neither block closing nor cause deletion.
    await host.child_fact(child, "subtask.worktree", "old", {
        "workspace_id": "old", "name": "old", "worktree": str(directory), "branch": "subtask/old"})
    async def deliver(operation, session_id, arguments):
        assert operation == "fact"
        await AgentRuntime(store.journal(session_id), None, {}).receive_domain_fact(session_id, **arguments)
    host.request = AsyncMock(side_effect=deliver)
    return host, child, directory


def test_finish_preserves_files_stops_commands_and_returns_once(tmp_path):
    async def scenario():
        host, child, path = await setup(tmp_path)
        try:
            (path / "note").write_text("uncommitted")
            (path / ".env").write_text("local=preserved")
            host.external_execution.registry.save(ExternalAgents(agents=[ExternalAgent(
                id="fixture", name="Fixture", command=[sys.executable, "-u",
                str(Path(__file__).resolve().parents[1] / "fixtures/acp_agent.py")])]))
            accepted = await host.external_execution.operate(DELEGATE, child, {
                "agent": None, "cwd": str(path), "brief": "COMMAND", "command_id": "external"})
            assert accepted["ok"]
            assert project_tasks(await host.store.journal(child).snapshot(child))["external"].directory == str(path)
            async with asyncio.timeout(10):
                while not (path / "command-started").exists():
                    await asyncio.sleep(.02)
            await host.commands.manager.execute(child, "running", "python -c \"import time;from pathlib import Path;Path('started').touch();time.sleep(2);Path('late').touch()\"", path, 0)
            async with asyncio.timeout(10):
                while not (path / "started").exists():
                    await asyncio.sleep(.02)
            final = {"command_id": "finish", "text": "完成并核对"}
            assert (await host._finish_child(child, final))["code"] == "SUBTASK_FINISHING"
            await host._finishing[child]
            assert project_returned(await host.store.journal(child).snapshot(child))
            assert (path / "note").read_text() == "uncommitted"
            await asyncio.sleep(2.1)
            assert not (path / "late").exists()
            assert not (path / "late-write").exists()
            assert (path / ".env").read_text() == "local=preserved"
            assert not host.external_execution.live
            assert (await host._finish_child(child, final))["code"] == "SUBTASK_FINISHED"
            parent = await host.store.journal("bot").snapshot("bot")
            assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REPLY_FACT for e in parent) == 1
            with pytest.raises(ValueError, match="不能继续发送"):
                await host.accept_input(child, "继续", delivery_id="too-late")
        finally:
            await host.close()
    asyncio.run(scenario())


def test_finish_request_recovers_without_an_in_memory_waiter(tmp_path):
    async def scenario():
        host, child, path = await setup(tmp_path)
        try:
            await host.child_fact(child, FINISH_REQUESTED, "finish", {
                "command_id": "finish", "parent_session_id": "bot", "text": "核对完成", "reason": "完成"})
            assert not host._finishing
            await host.resume_unfinished_sessions()
            assert project_returned(await host.store.journal(child).snapshot(child))
            assert path.exists()
            await host._complete_child_finish(child)
            parent = await host.store.journal("bot").snapshot("bot")
            assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REPLY_FACT for e in parent) == 1
        finally:
            await host.close()
    asyncio.run(scenario())


def test_concurrent_finish_and_human_stop_share_cleanup_and_preserve_finish_identity(tmp_path):
    async def scenario():
        host, child, path = await setup(tmp_path)
        stopping, release = asyncio.Event(), asyncio.Event()
        async def stop_external(_owner):
            stopping.set()
            await release.wait()
        host.external_execution.stop_owner = AsyncMock(side_effect=stop_external)
        try:
            (path / "note").write_text("preserve this work")
            await host._finish_child(child, {"command_id": "original", "text": "交回"})
            await stopping.wait()
            original = host._finishing[child]
            stopped = asyncio.create_task(host._request_child_reclaim(child, {
                "parent_session_id": "bot", "command_id": "human-stop"}))
            await asyncio.sleep(0)
            release.set()
            await original
            await stopped
            events = await host.store.journal(child).snapshot(child)
            assert project_returned(events)
            assert (path / "note").read_text() == "preserve this work"
            requested = [e.payload.data["command_id"] for e in events
                if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == FINISH_REQUESTED]
            assert requested == ["original"]
            host.external_execution.stop_owner.assert_awaited_once_with(child)
        finally:
            release.set()
            await host.close()
    asyncio.run(scenario())
