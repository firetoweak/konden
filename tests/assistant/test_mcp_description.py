"""A catalog correction must not reconfigure a service or break the tools already in use."""
import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

from mcp.types import CallToolResult, TextContent, Tool

from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.catalog import project_catalog
from konden.config import AssistantConfig
from konden.filesystem import FileWorkspace
from konden.mcp.adapter import encode_tool_name
from konden.mcp.client_manager import McpClientManager
from konden.mcp.management_tools import UPDATE_DESCRIPTION
from konden.mcp.models import McpServerRecord, StdioTransportConfig, TransportKind
from konden.mcp.registry import McpRegistry
from konden.paths import KondenHome
from tests.assistant.test_fork import result
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.sessions import session_journal


def test_external_tool_description_follows_discovery_without_reconnecting(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        home.initialize()
        registry = McpRegistry.from_home(home)
        record = McpServerRecord(
            id="library", display_name="Library", description="stdio",
            transport=TransportKind.STDIO, transport_config=StdioTransportConfig(command="library"), enabled=True,
        )
        await registry.replace_all({record.id: record})
        discover = AsyncMock(return_value=((Tool(name="find", description="查书", inputSchema={"type": "object"}),), None))
        invoke = AsyncMock(return_value=CallToolResult(content=[TextContent(type="text", text="found")]))
        monkeypatch.setattr(McpClientManager, "discover", discover)
        monkeypatch.setattr(McpClientManager, "call_tool", invoke)
        llm = AsyncMock()
        journal = await session_journal(MemoryJournal(), "main", tmp_path)
        assembly = await build_assistant_assembly(
            AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None, journal, session_id="main",
            personal_directory=tmp_path, workspace=FileWorkspace(tmp_path), home=home,
        )
        runtime = assembly.runtime

        async def turn(name, **args):
            await assembly.catalog.sync(runtime, "main")
            await runtime.receive_user_message("main", "继续", delivery_id=str(llm.chat.await_count))
            llm.chat.return_value = result(name, **args)
            await runtime.advance("main")
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
            return llm.chat.await_args

        try:
            first = await turn("load_toolset", toolset_id=record.toolset_id)
            assert UPDATE_DESCRIPTION not in str(first.kwargs["tools"])
            second = await turn(UPDATE_DESCRIPTION, toolset_id=record.toolset_id, description="按关键词查找书籍。")
            assert UPDATE_DESCRIPTION in str(second.kwargs["tools"])
            assert any(m["role"] == "tool" and "Library: stdio" in str(m) for m in second.args[0])
            updated = await registry.get(record.id)
            assert updated == replace(record, description="按关键词查找书籍。", updated_at=updated.updated_at)
            await assembly.surface.rehydrate("main", await journal.snapshot("main"))
            await turn(encode_tool_name(record.id, "find"))
            current = project_catalog(await journal.snapshot("main"))
            assert next(t for t in current.toolsets if t.id == record.toolset_id).description == "Library: 按关键词查找书籍。"
            discover.assert_awaited_once()
            invoke.assert_awaited_once()
        finally:
            await assembly.scheduler.close()

    asyncio.run(run())
