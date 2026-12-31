import asyncio
from unittest.mock import AsyncMock

from mcp.types import CallToolResult, TextContent, Tool

from konden.assistant import realtime
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.attention import ConversationProjection
from konden.assistant.panel import INSPECT, PRESENT
from konden.config import AssistantConfig
from konden.filesystem import FileWorkspace
from konden.mcp.adapter import encode_tool_name
from konden.mcp.bundled import WORKSPACE_SERVER_ID
from konden.mcp.client_manager import McpClientManager
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.assistant.test_session_commands_process import action as single_action
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.sessions import session_journal


def test_panel_card_and_annotation_replay(tmp_path, monkeypatch):
    """A successful presentation is delivered once without a second model message or a delegate."""
    monkeypatch.setenv("KONDEN_DESKTOP_LINK", str(tmp_path / "desktop.json"))
    card = "[计划](#workspace?path=demo.html&version=v1)"
    schema = {"type": "object", "properties": {"path": {"type": "string"}}}
    instructions = "展示前先核对工作区文件版本。"
    tools = tuple(
        Tool(name=name, description=name, inputSchema=schema)
        for name in ("workspace_present", "workspace_inspect")
    )
    monkeypatch.setattr(McpClientManager, "discover", AsyncMock(return_value=(tools, instructions)))
    invoke = AsyncMock(side_effect=[
        CallToolResult(content=[TextContent(type="text", text="仅发送了对话卡片，尚未打开。")],
                       structuredContent={"delivery": "card"}, _meta={"card": card}),
        CallToolResult(content=[TextContent(type="text", text="failed")], isError=True, _meta={"card": card}),
    ])
    monkeypatch.setattr(McpClientManager, "call_tool", invoke)

    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        journal = await session_journal(MemoryJournal(), "main", tmp_path)
        assembly = await build_assistant_assembly(
            config, None, journal, session_id="main", personal_directory=tmp_path,
            workspace=FileWorkspace(tmp_path), home=home,
        )
        runtime = assembly.runtime
        try:
            await assembly.catalog.sync(runtime, "main")
            await runtime.receive_user_message("main", '> [工作区文件，批注 1] {"path":"demo.html"}\n>— 周末\n> — 先聊聊\n\n', delivery_id="a")
            seq = (await journal.snapshot("main"))[-1].sequence
            for i, action in enumerate((
                result("load_toolset", toolset_id=f"mcp:{WORKSPACE_SERVER_ID}"),
                result(PRESENT, path="demo.html"),
                result(INSPECT, annotation={"sequence": seq, "index": 1}),
                result(PRESENT, path="missing.html"),
            )):
                if i:
                    original = '> [工作副本，批注 1] {"path":"original.html"}\n> 改这里\n\n'
                    other = '> [工作区文件，批注 2] {"path":"second.html"}\n> 另一个\n\n'
                    prompt = {1: original, 2: "继续", 3: original + other}
                    await runtime.receive_user_message("main", prompt[i], delivery_id=str(i))
                llm.chat.return_value = action
                await runtime.advance("main")
                while runtime.dispatcher.active_count:
                    await asyncio.sleep(0)
                if i == 1:
                    await assembly.surface.rehydrate("main", await journal.snapshot("main"))
            assert instructions not in str(llm.chat.await_args_list[0])
            for call in llm.chat.await_args_list[1:]:
                visible = [msg for msg in call.args[0] if instructions in str(msg)]
                assert len(visible) == 1 and visible[0]["role"] == "tool"
                assert instructions not in str(call.kwargs["tools"])
            view = ConversationProjection()
            view.update(await journal.snapshot("main"))
            assert [row["text"] for row in view.history.messages.values() if not row["user"]] == [card]
            annotation, = [msg for msg in llm.chat.await_args.args[0]
                           if msg["role"] == "tool" and "ANNOTATION_READ" in str(msg)]
            assert "— 周末" in str(annotation)
            assert "仅发送了对话卡片，尚未打开" in str(llm.chat.await_args)
            assert [call.args[-1] for call in invoke.await_args_list] == [
                {"path": "demo.html", "replaces": "original.html"},
                {"path": "missing.html"},
            ]
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())


def test_background_turn_opens_and_reuses_a_tab_without_user_delivery(tmp_path, monkeypatch):
    """A main-session wakeup can work in the same tab repeatedly without a user message."""
    monkeypatch.setenv("KONDEN_DESKTOP_LINK", str(tmp_path / "desktop.json"))
    tools = (
        Tool(name="workspace_open", description="打开", inputSchema={"type": "object", "properties": {
            "url": {"type": "string"}, "foreground": {"type": "boolean"}}}),
        Tool(name="workspace_act", description="操作", inputSchema={"type": "object", "properties": {
            "tab": {"type": "string"}, "actions": {"type": "array", "items": {"type": "object"}}}}),
    )
    monkeypatch.setattr(McpClientManager, "discover", AsyncMock(return_value=(tools, "")))
    invoke = AsyncMock(return_value=CallToolResult(content=[TextContent(type="text", text='{"tab":"B"}')]))
    monkeypatch.setattr(McpClientManager, "call_tool", invoke)

    async def run():
        llm = AsyncMock()
        journal = await session_journal(MemoryJournal(), "main", tmp_path)
        assembly = await build_assistant_assembly(
            AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None, journal,
            session_id="main", personal_directory=tmp_path,
            workspace=FileWorkspace(tmp_path), home=KondenHome(tmp_path),
        )
        runtime = assembly.runtime

        try:
            await assembly.catalog.sync(runtime, "main")
            await runtime.receive_domain_fact("main", realtime.OBSERVATION, {"kind": "start"},
                                              source=realtime.OBSERVATION, delivery_id="start")
            await runtime.receive_domain_fact("main", realtime.OBSERVATION, {"kind": "change"},
                                              source=realtime.OBSERVATION, delivery_id="click", requests_decision=True)
            open_tab = encode_tool_name(WORKSPACE_SERVER_ID, "workspace_open")
            act = encode_tool_name(WORKSPACE_SERVER_ID, "workspace_act")
            llm.chat.side_effect = [
                single_action(open_tab, url="https://example.org/", foreground=False),
                single_action(act, tab="B", actions=[{"click": 1}]),
                result(act, tab="B", actions=[{"scroll": 250}]),
            ]
            for _ in range(3):
                await runtime.advance("main")
                while runtime.dispatcher.active_count:
                    await asyncio.sleep(0)
            assert act in str(llm.chat.await_args_list[0].kwargs["tools"])

            async def interrupted(*_args, **_kwargs):
                await runtime.receive_domain_fact("main", realtime.OBSERVATION, {"kind": "stop"},
                                                  source=realtime.OBSERVATION, delivery_id="stop")
                return result(act, tab="B", actions=[{"click": 2}])

            llm.chat.side_effect = interrupted
            await runtime.receive_domain_fact("main", realtime.OBSERVATION, {"kind": "change"},
                                              source=realtime.OBSERVATION, delivery_id="click2", requests_decision=True)
            await runtime.advance("main")
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
            assert "WORKSPACE_STOPPED" in str((await journal.snapshot("main"))[-3:])
            assert [call.args[-1] for call in invoke.await_args_list] == [
                {"url": "https://example.org/", "foreground": False},
                {"tab": "B", "actions": [{"click": 1}]},
                {"tab": "B", "actions": [{"scroll": 250}]},
            ]
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())
