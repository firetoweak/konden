"""Durable recovery and model contracts independent of a live execution process."""
import asyncio
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from konden.assistant.builtin_tools import bind_files
from konden.assistant.context.projection import visible_fact
from konden.assistant.external_execution import (
    CATALOG,
    DELEGATE,
    SOURCE,
    TOOLS,
    bindings,
    fact_for_model,
    observe_catalog,
    project_tasks,
    schemas,
)
from konden.assistant.host.external_execution import (
    ExternalExecution,
    _normalize_file_path,
)
from konden.assistant.host.session_store import SessionStore
from konden.external_execution.connection import parse
from konden.external_execution.protocol import (
    AcpProtocolError,
    SessionUpdate,
)
from konden.external_execution.registry import (
    ExternalAgent,
    ExternalAgentNotFound,
    ExternalAgentRegistry,
    ExternalAgents,
    ExternalAgentUnavailable,
)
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
        await runtime.receive_domain_fact("bot", CATALOG, {"agents": [{"agent": "codex", "name": "Codex"}]},
            source=SOURCE, delivery_id="catalog", requests_decision=False)
        events = await runtime.snapshot("bot")
        tool, = schemas(events)
        assert visible_fact(events[-1].payload, None, None) is None
        assert tool["function"]["name"] == "delegate_external"
        params = tool["function"]["parameters"]
        assert params["properties"]["agent"]["enum"] == ["codex"]
        assert "agent" not in params["required"]
        await runtime.receive_domain_fact("bot", CATALOG, {"agents": [
            {"agent": "a", "name": "助手甲"}, {"agent": "b", "name": "助手乙"},
        ]}, source=SOURCE, delivery_id="changed", requests_decision=False)
        tool, = schemas(await runtime.snapshot("bot"))
        params = tool["function"]["parameters"]
        assert params["properties"]["agent"]["enum"] == ["a", "b"]
        assert "agent" in params["required"]
        assert "助手甲" in params["properties"]["agent"]["description"]
        await runtime.receive_domain_fact("bot", CATALOG, {"agents": [
            {"agent": "a", "name": "助手甲"}, {"agent": "b", "name": "助手乙"},
        ], "default": "b"}, source=SOURCE, delivery_id="defaulted", requests_decision=False)
        tool, = schemas(await runtime.snapshot("bot"))
        params = tool["function"]["parameters"]
        assert params["properties"]["agent"]["enum"] == ["a", "b"]
        assert "agent" not in params["required"]
        assert "当前默认：b（助手乙）" in params["properties"]["agent"]["description"]
        await runtime.receive_domain_fact("bot", CATALOG, {"agents": [], "default": None}, source=SOURCE,
                                          delivery_id="removed", requests_decision=False)
        assert schemas(await runtime.snapshot("bot")) == []
        assert fact_for_model(DomainFactCommitted(f"{SOURCE}.started", {
            "task": "original", "round": 1, "session_id": "native", "resumable": True})) == {"task": "original", "round": 1}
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
        peer = tmp_path / "unbound"
        peer.mkdir(parents=True)
        files = bind_files(FileWorkspace(work), materials_root=materials)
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
                                ({"cwd": str(peer)}, "PATH_OUTSIDE_WORKSPACE_VIEW"),
                                ({"brief": "   "}, "INVALID_ARGUMENT"),
                                ({"project": "old"}, "INVALID_ARGUMENT")):
            transport.reset_mock()
            result = await delegate(context, {"brief": "write", **arguments})
            assert result["ok"] is False and result["code"] == code
            transport.assert_not_awaited()
    asyncio.run(scenario())


def test_delegate_requires_agent_choice_only_when_multiple_enabled(tmp_path):
    """Protect default routing, explicit override, and honest reporting when nothing is installed."""
    async def scenario():
        home = KondenHome(tmp_path)
        home.initialize()
        store = SessionStore(home.runtime_sessions_root)
        await store.create("bot", directory=tmp_path)
        execution = ExternalExecution(SimpleNamespace(home=home, store=store, command_environment={"PATH": ""}))
        execution._launch = AsyncMock(return_value={"ok": True})
        one = ExternalAgent(id="one", name="One", command=[sys.executable])
        two = ExternalAgent(id="two", name="Two", command=[sys.executable])
        missing = ExternalAgent(id="ghost", name="Ghost", command=["definitely-missing-acp-binary"])
        arguments = {"brief": "work", "agent": None, "cwd": str(tmp_path), "command_id": "dispatch"}
        execution.registry.save(ExternalAgents(agents=[]))
        empty = await execution.delegate("bot", arguments)
        assert empty["code"] == "EXTERNAL_AGENT_NOT_FOUND"
        assert "未提供" in empty["error"]
        execution.registry.save(ExternalAgents(agents=[one, two, missing]))
        assert [a["agent"] for a in execution.registry.catalog(path="")["agents"]] == ["one", "two"]
        result = await execution.delegate("bot", arguments)
        assert result["code"] == "EXTERNAL_AGENT_REQUIRED"
        assert result["data"]["agents"] == ["one", "two"]
        assert all(identity in result["error"] for identity in ("one", "two"))
        assert not project_tasks(await store.journal("bot").snapshot("bot"))
        unavailable = await execution.delegate("bot", {**arguments, "agent": "ghost"})
        assert unavailable["code"] == "EXTERNAL_UNAVAILABLE"
        assert "未安装" in unavailable["error"]
        assert (await execution.delegate("bot", {**arguments, "agent": "missing"}))["code"] == "EXTERNAL_AGENT_NOT_FOUND"
        execution.registry.save(ExternalAgents(agents=[one, two], default="two"))
        assert (await execution.delegate("bot", arguments))["ok"]
        task = project_tasks(await store.journal("bot").snapshot("bot"))["dispatch"]
        assert task.agent == "two" and task.directory == str(tmp_path)
        assert task.for_web()["directory"] == str(tmp_path)
        assert (await execution.delegate("bot", {**arguments, "agent": "one", "command_id": "explicit"}))["ok"]
        assert project_tasks(await store.journal("bot").snapshot("bot"))["explicit"].agent == "one"
        execution.registry.save(ExternalAgents(agents=[one, two.model_copy(update={"enabled": False})]))
        assert (await execution.delegate("bot", {**arguments, "command_id": "single"}))["ok"]
        assert project_tasks(await store.journal("bot").snapshot("bot"))["single"].agent == "one"
    asyncio.run(scenario())


def test_registry_discovery_default_mutations_and_no_phantom_catalog(tmp_path, monkeypatch):
    """Ensure empty machines expose no tool, agy discovery omits --agent, and disabling default never silently switches quota."""
    import konden.external_execution.registry as registry_mod

    monkeypatch.setattr(registry_mod, "CODEX_ENTRY", tmp_path / "missing-codex.js")
    reg = ExternalAgentRegistry(tmp_path / "external_agents.json")
    empty_env = {"PATH": "", "LOCALAPPDATA": str(tmp_path / "empty-local"), "HOME": str(tmp_path / "empty-home")}
    assert reg.read(env=empty_env) == ExternalAgents(agents=[], default=None)
    assert reg.catalog(env=empty_env) == {"agents": [], "default": None}

    async def verify_empty_catalog_commits_nothing():
        store = SessionStore(tmp_path / "sessions")
        await store.create("bot", directory=tmp_path)
        runtime = AgentRuntime(store.journal("bot"), None, {})
        await observe_catalog(runtime, "bot", reg, env=empty_env)
        assert schemas(await runtime.snapshot("bot")) == []
    asyncio.run(verify_empty_catalog_commits_nothing())

    if os.name == "nt":
        fake_agy = tmp_path / "local" / "agy" / "bin" / "agy.exe"
    else:
        fake_agy = tmp_path / "home" / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text("stub", encoding="utf-8")
    agy_env = {"PATH": "", "LOCALAPPDATA": str(tmp_path / "local"), "HOME": str(tmp_path / "home")}

    discovered = reg.read(env=agy_env)
    assert [a.id for a in discovered.agents] == ["antigravity"]
    assert discovered.default == "antigravity"
    agy_agent = discovered.agents[0]
    assert agy_agent.command == [str(fake_agy), "acp", "--process-per-session"]
    assert agy_agent.mode == "accept-edits"
    assert "--agent" not in agy_agent.command

    # Existing user file is strictly respected; newly discovered agy is surfaced under web_view()["discovered"].
    custom = ExternalAgent(id="custom", name="Custom", command=[sys.executable], mode=None)
    reg.save(ExternalAgents(agents=[custom], default="custom"))
    view = reg.web_view(env=agy_env)
    assert [a["id"] for a in view["agents"]] == ["custom"]
    assert [d["id"] for d in view["discovered"]] == ["antigravity"]

    added = reg.add_discovered("antigravity", env=agy_env)
    assert [a.id for a in added.agents] == ["custom", "antigravity"]
    assert added.default == "custom"

    # Disabling the current default clears default instead of silently moving quota to another agent.
    after_disable = reg.set_enabled("custom", False, env=agy_env)
    assert after_disable.default is None
    with pytest.raises(ExternalAgentNotFound):
        reg.set_default("custom", env=agy_env)
    with pytest.raises(ValueError):
        ExternalAgents(agents=[custom.model_copy(update={"enabled": False})], default="custom")

    # Missing executable cannot be set as default or required.
    broken = ExternalAgent(id="broken", name="Broken", command=["nonexistent-acp-bin"])
    reg.save(ExternalAgents(agents=[broken], default=None))
    with pytest.raises(ExternalAgentUnavailable):
        reg.set_default("broken", env=agy_env)
    with pytest.raises(ExternalAgentUnavailable):
        reg.require("broken", env=agy_env)


def test_windows_file_path_normalization_deduplicates_leading_slash():
    """agy acp emits both E:\\... and /E:/... on Windows; ensure task.files deduplicates them."""
    if os.name == "nt":
        assert _normalize_file_path("/E:/myCard/konden/hello.txt") == os.path.normpath("E:/myCard/konden/hello.txt")
        assert _normalize_file_path("E:/myCard/konden/hello.txt") == os.path.normpath("E:/myCard/konden/hello.txt")
    else:
        assert _normalize_file_path("/tmp/hello.txt") == "/tmp/hello.txt"
