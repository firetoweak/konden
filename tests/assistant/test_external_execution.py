"""Durable recovery and model contracts independent of a live execution process."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from konden.assistant.builtin_tools import bind_files
from konden.assistant.external_execution import (
    CATALOG,
    DELEGATE,
    SOURCE,
    TOOLS,
    bindings,
    fact_for_model,
    project_tasks,
    schemas,
)
from konden.assistant.host.external_execution import ExternalExecution
from konden.assistant.host.session_store import SessionStore
from konden.channels.web.hub import WebEventHub
from konden.external_execution.connection import parse
from konden.external_execution.protocol import (
    AcpProtocolError,
    InitializeResult,
    PermissionRequest,
    SessionUpdate,
)
from konden.external_execution.registry import ExternalAgent, ExternalAgents
from konden.filesystem.workspace import FileWorkspace
from konden.paths import KondenHome
from konden.runtime import AgentRuntime, DomainFactCommitted


def test_restart_expires_approval_reports_unknown_and_does_not_reissue_input(tmp_path):
    async def scenario():
        home = KondenHome(tmp_path)
        home.initialize()
        store = SessionStore(home.runtime_sessions_root)
        await store.create("bot", directory=tmp_path)
        runtime = AgentRuntime(store.journal("bot"), None, {})
        async def fact(action, data):
            return await runtime.receive_domain_fact("bot", f"{SOURCE}.{action}", {"task": "original", **data},
                source=SOURCE, delivery_id=action, causation_id="original", requests_decision=False)
        await fact("delegated", {"agent": "codex", "agent_name": "Codex", "project": "demo", "directory": str(tmp_path), "brief": "work"})
        await fact("input", {"round": 1, "text": "work", "actor": "bot"})
        await fact("started", {"round": 1, "session_id": "native", "resumable": True})
        await fact("permission", {"round": 1, "request": "original:1:request", "operation": {"title": "写入"},
            "options": [{"optionId": "yes", "name": "yes", "kind": "allow_once"}]})
        await fact("decision", {"round": 1, "request": "original:1:request", "decision": "user", "actor": "bot", "reason": "确认"})
        before = await runtime.snapshot("bot")
        execution = ExternalExecution(SimpleNamespace(home=home, store=store))
        assert await execution.restore("bot", before)
        after = await runtime.snapshot("bot")
        assert after[:len(before)] == before
        task = project_tasks(after)["original"]
        assert task.status == "unknown" and task.round == 1 and task.session_id == "native"
        assert task.requests["original:1:request"].status == "expired"
        assert after[-1].payload.requests_decision
        assert not execution.live
        assert not await execution.restore("bot", after)
        assert await runtime.snapshot("bot") == after
        assert {schema["function"]["name"] for schema in schemas(after)} == set(TOOLS) - {"delegate_external"}
    asyncio.run(scenario())


def test_model_surface_uses_committed_catalog_and_omits_launch_details(tmp_path):
    async def scenario():
        store = SessionStore(tmp_path)
        await store.create("bot", directory=tmp_path)
        runtime = AgentRuntime(store.journal("bot"), None, {})
        assert schemas(await runtime.snapshot("bot")) == []
        assert schemas(await runtime.snapshot("bot"), child=True) == []
        await runtime.receive_domain_fact("bot", CATALOG, {"agents": [{"agent": "codex", "name": "Codex"}]},
            source=SOURCE, delivery_id="catalog", requests_decision=False)
        events = await runtime.snapshot("bot")
        assert [schema["function"]["name"] for schema in schemas(events)] == ["delegate_external"]
        assert {schema["function"]["name"] for schema in schemas(events, child=True)} == set(TOOLS)
        assert fact_for_model(DomainFactCommitted(f"{SOURCE}.started", {
            "task": "original", "round": 1, "session_id": "native", "resumable": True})) == {"task": "original", "round": 1}
    asyncio.run(scenario())


def test_acp_nullable_updates_leave_display_unchanged_and_no_paths_reported():
    async def scenario():
        initialized = parse(InitializeResult, {"protocolVersion": 1,
            "agentCapabilities": {"sessionCapabilities": {"resume": {}, "close": None}}})
        assert initialized.resumable and not initialized.closeable
        hub = WebEventHub()
        queue = hub.subscribe()
        await hub.external_progress("bot", {"task": "task", "round": 1, "update": {
            "sessionUpdate": "tool_call", "toolCallId": "operation", "title": "写入", "kind": "edit", "status": "pending"}})
        queue.get_nowait()
        update = parse(SessionUpdate, {"sessionId": "native", "update": {
            "sessionUpdate": "tool_call_update", "toolCallId": "operation", "title": None,
            "kind": None, "status": None, "locations": None, "content": None}})
        await hub.external_progress("bot", {"task": "task", "round": 1, "update": update.update})
        assert queue.get_nowait().data["progress"]["tool"] == {
            "id": "operation", "title": "写入", "kind": "edit", "status": "pending"}
        request = parse(PermissionRequest, {"sessionId": "native", "toolCall": {
            "toolCallId": "operation", "locations": [{"path": "/project/file", "line": None}], "content": None},
            "options": [{"optionId": "yes", "name": "允许一次", "kind": "allow_once"}]})
        assert request.toolCall.model_dump(exclude_none=True, exclude_unset=True) == {
            "toolCallId": "operation", "locations": [{"path": "/project/file"}]}
    asyncio.run(scenario())


@pytest.mark.parametrize("update", [
    {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": 42}},
    {"sessionUpdate": "tool_call_update", "toolCallId": "operation", "locations": ["bad"]},
    {"sessionUpdate": "tool_call_update", "toolCallId": "operation", "content": [{"type": "diff"}]},
    {"sessionUpdate": "plan", "entries": [{"content": "step", "status": 42}]},
])
def test_invalid_acp_progress_is_classified_at_protocol_boundary(update):
    with pytest.raises(AcpProtocolError):
        parse(SessionUpdate, {"sessionId": "native", "update": update})


def test_delegate_resolves_cwd_with_command_permissions_and_validates_before_dispatch(tmp_path):
    async def scenario():
        work = tmp_path / "work"
        work.mkdir()
        (work / "child").mkdir()
        (work / "file").touch()
        materials = tmp_path / "materials"
        colleagues = tmp_path / "colleagues"
        peer = colleagues / "peer"
        peer.mkdir(parents=True)
        files = bind_files(FileWorkspace(work), materials_root=materials, colleague_roots=(colleagues,))
        transport = AsyncMock(return_value={"ok": True})
        delegate = bindings(transport, files)[DELEGATE].handler
        context = SimpleNamespace(session_id="bot", command_id="dispatch")
        for cwd, expected in ((None, work), ("child", work / "child"), (str(work), work)):
            assert (await delegate(context, {"brief": "write", "cwd": cwd}))["ok"]
            assert transport.call_args.args[2]["cwd"] == str(expected.resolve())
            assert transport.call_args.args[2]["agent"] is None
        for arguments, code in (({"cwd": "missing"}, "CWD_NOT_FOUND"),
                                ({"cwd": "file"}, "CWD_NOT_A_DIRECTORY"),
                                ({"cwd": str(materials)}, "ENVIRONMENT_PERMISSION_DENIED"),
                                ({"cwd": str(peer)}, "ENVIRONMENT_PERMISSION_DENIED"),
                                ({"brief": "   "}, "INVALID_ARGUMENT"),
                                ({"project": "old"}, "INVALID_ARGUMENT")):
            transport.reset_mock()
            result = await delegate(context, {"brief": "write", **arguments})
            assert result["ok"] is False and result["code"] == code
            transport.assert_not_awaited()
    asyncio.run(scenario())


def test_delegate_requires_agent_choice_only_when_multiple_enabled(tmp_path):
    async def scenario():
        home = KondenHome(tmp_path)
        home.initialize()
        store = SessionStore(home.runtime_sessions_root)
        await store.create("bot", directory=tmp_path)
        bot = SimpleNamespace(name="Bot", projects=[])
        execution = ExternalExecution(SimpleNamespace(home=home, store=store,
            agents=SimpleNamespace(by_session=AsyncMock(return_value=bot))))
        execution._launch = AsyncMock(return_value={"ok": True})
        one = ExternalAgent(id="one", name="One", command=["unused"])
        two = ExternalAgent(id="two", name="Two", command=["unused"])
        arguments = {"brief": "work", "agent": None, "cwd": str(tmp_path), "command_id": "dispatch"}
        execution.registry.save(ExternalAgents(agents=[]))
        assert (await execution.delegate("bot", arguments))["code"] == "EXTERNAL_AGENT_NOT_FOUND"
        execution.registry.save(ExternalAgents(agents=[one, two]))
        result = await execution.delegate("bot", arguments)
        assert result["code"] == "EXTERNAL_AGENT_REQUIRED"
        assert result["data"]["agents"] == ["one", "two"]
        assert all(identity in result["error"] for identity in ("one", "two"))
        assert not project_tasks(await store.journal("bot").snapshot("bot"))
        assert (await execution.delegate("bot", {**arguments, "agent": "missing"}))["code"] == "EXTERNAL_AGENT_NOT_FOUND"
        assert (await execution.delegate("bot", {**arguments, "agent": "two"}))["ok"]
        task = project_tasks(await store.journal("bot").snapshot("bot"))["dispatch"]
        assert task.agent == "two" and task.directory == str(tmp_path)
        assert task.for_web()["directory"] == str(tmp_path)
        execution.registry.save(ExternalAgents(agents=[one, two.model_copy(update={"enabled": False})]))
        assert (await execution.delegate("bot", {**arguments, "command_id": "single"}))["ok"]
        assert project_tasks(await store.journal("bot").snapshot("bot"))["single"].agent == "one"
    asyncio.run(scenario())
