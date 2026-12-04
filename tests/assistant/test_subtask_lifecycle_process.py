"""Safe close preserves dirty/unlanded work and resumes a durable finish after restart."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from konden.assistant.agents import AgentCreated, ProjectLinked, fact_arguments
from konden.assistant.host.external_execution import subtask_worktree
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.subagent.subagent import (
    FINISH_REQUESTED,
    REPLY_FACT,
    DelegateIntent,
    project_finish,
    project_finish_paused,
    project_returned,
    task_fact_arguments,
)
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from konden.runtime import AgentRuntime, DomainFactCommitted
from tests.assistant.test_agent_worktrees_process import git

pytestmark = pytest.mark.process


async def setup(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    git(project, "init")
    (project / "note").write_text("initial")
    git(project, "add", ".")
    git(project, "commit", "-m", "initial")
    home = KondenHome(tmp_path / "home")
    registry = WorkspaceRegistry.load(home.workspaces_path)
    workspace = registry.register_path(project)
    store = SessionStore(home.runtime_sessions_root)
    host = HostSupervisor(store, None, home, None, workspaces=registry, llm=None)
    bot_tree = tmp_path / "bot"
    linked = host.agent_worktrees.link(workspace, "bot", bot_tree)
    await store.create("bot", directory=bot_tree, initial_fact=fact_arguments(
        AgentCreated(name="Bot", directory=str(bot_tree)), delivery_id="created"))
    await AgentRuntime(store.journal("bot"), None, {}).receive_domain_fact("bot", **fact_arguments(
        ProjectLinked(workspace_id=workspace.workspace_id, name=workspace.name, worktree=str(bot_tree), branch=linked.branch), delivery_id="project"))
    child = "bot/sub-work"
    await store.create(child, directory=bot_tree, initial_fact=task_fact_arguments(
        DelegateIntent("work", "bot", child, "核对", handoff="只做已授权的工作。")))
    # A launcher may leave an incomplete Git environment; owned Git uses the project.
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("GIT_CONFIG_COUNT", "1")
        environment.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
        environment.delenv("GIT_CONFIG_VALUE_0", raising=False)
        path, branch = await subtask_worktree(bot_tree, child, host.agent_worktrees.git)
    await host.child_fact(child, "subagent.worktree", workspace.workspace_id, {
        "workspace_id": workspace.workspace_id, "name": workspace.name, "worktree": str(path), "branch": branch})
    async def deliver(operation, session_id, arguments):
        assert operation == "fact"
        await AgentRuntime(store.journal(session_id), None, {}).receive_domain_fact(session_id, **arguments)
    host.request = AsyncMock(side_effect=deliver)
    host.resume = AsyncMock()
    return host, child, path, branch, workspace


def test_finish_blocks_without_losing_work_and_replay_keeps_the_same_result(tmp_path):
    async def scenario():
        host, child, path, branch, workspace = await setup(tmp_path)
        stopped = False
        async def stop_external(_owner):
            nonlocal stopped
            assert path.is_dir()
            stopped = True
        host.external_execution.stop_owner = AsyncMock(side_effect=stop_external)
        try:
            (path / "note").write_text("changed")
            first = {"command_id": "first", "text": "完成并核对"}
            assert (await host._finish_child(child, first))["code"] == "SUBTASK_FINISHING"
            await host._finishing[child]
            events = await host.store.journal(child).snapshot(child)
            assert stopped and not project_returned(events) and project_finish(events) is None
            assert path.exists() and (path / "note").read_text() == "changed"
            assert (await host._finish_child(child, first))["code"] == "SUBTASK_WORKTREE_BLOCKED"
            # Refused close does not leave a permanently disabled working line.
            output = await host.commands.manager.execute(child, "repair", "echo REOPENED", path, 30)
            assert output["exit_code"] == 0
            assert output["stdout"]["content"].strip() == "REOPENED"
            git(path, "add", ".")
            git(path, "commit", "-m", "child work")
            await host._finish_child(child, {"command_id": "second", "text": "已提交"})
            await host._finishing[child]
            assert path.exists() and not project_returned(await host.store.journal(child).snapshot(child))
            integration = host.agent_worktrees.integration(workspace.workspace_id)
            git(integration.path, "merge", "--ff-only", branch)
            final = {"command_id": "third", "text": "已验收落地"}
            await host._finish_child(child, final)
            await host._finishing[child]
            assert project_returned(await host.store.journal(child).snapshot(child))
            assert not path.exists()
            assert (await host._finish_child(child, final))["code"] == "SUBTASK_FINISHED"
            parent_events = await host.store.journal("bot").snapshot("bot")
            assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REPLY_FACT for e in parent_events) == 1
            with pytest.raises(ValueError, match="不能继续发送"):
                await host.accept_input(child, "继续", delivery_id="too-late")
        finally:
            await host.close()
    asyncio.run(scenario())


def test_finish_request_recovers_without_an_in_memory_waiter(tmp_path):
    async def scenario():
        host, child, path, _branch, _workspace = await setup(tmp_path)
        try:
            await host.child_fact(child, FINISH_REQUESTED, "finish", {
                "command_id": "finish", "parent_session_id": "bot", "text": "核对完成", "reason": "完成"})
            assert not host._finishing
            await host.resume_unfinished_sessions()
            assert project_returned(await host.store.journal(child).snapshot(child))
            assert not path.exists()
            await host._complete_child_finish(child)
            parent = await host.store.journal("bot").snapshot("bot")
            assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == REPLY_FACT for e in parent) == 1
        finally:
            await host.close()
    asyncio.run(scenario())


def test_human_stop_keeps_dirty_child_paused_until_new_input(tmp_path):
    async def scenario():
        host, child, path, _branch, _workspace = await setup(tmp_path)
        try:
            (path / "note").write_text("work in progress")
            result = await host._request_child_reclaim(child, {
                "parent_session_id": "bot", "command_id": "human-stop", "resume_on_block": False})
            assert result["code"] == "SUBTASK_WORKTREE_BLOCKED"
            events = await host.store.journal(child).snapshot(child)
            assert project_finish_paused(events) and not project_returned(events)
            host.resume.assert_not_awaited()
            await AgentRuntime(host.store.journal(child), None, {}).receive_user_message(child, "保留成果，继续整理", delivery_id="continue")
            assert not project_finish_paused(await host.store.journal(child).snapshot(child))
        finally:
            await host.close()
    asyncio.run(scenario())


def test_concurrent_finish_and_human_stop_share_cleanup_and_preserve_finish_identity(tmp_path):
    async def scenario():
        host, child, path, _branch, _workspace = await setup(tmp_path)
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
            other = asyncio.create_task(host._finish_child(child, {"command_id": "other", "text": "不应覆盖"}))
            stopped = asyncio.create_task(host._request_child_reclaim(child, {
                "parent_session_id": "bot", "command_id": "human-stop", "resume_on_block": False}))
            await asyncio.sleep(0)
            release.set()
            assert (await other)["ok"] is False
            assert (await original)["code"] == "SUBTASK_WORKTREE_BLOCKED"
            assert (await stopped)["code"] == "SUBTASK_WORKTREE_BLOCKED"
            events = await host.store.journal(child).snapshot(child)
            assert project_finish_paused(events) and not project_returned(events)
            requested = [e.payload.data["command_id"] for e in events
                if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == FINISH_REQUESTED]
            assert requested == ["original"]
            host.external_execution.stop_owner.assert_awaited_once_with(child)
            host.resume.assert_not_awaited()
        finally:
            release.set()
            await host.close()
    asyncio.run(scenario())
