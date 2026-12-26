import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from mcp.types import Tool

from konden.config import write_json
from konden.llm.config import initial_connections
from konden.mcp import officecli
from konden.mcp.approval import McpInstallProposalInput
from konden.mcp.bundled import (
    BROWSER_SERVER_IDS,
    DOCUMENT_SERVER_ID,
    INTERACTIVE_BROWSER_SERVER_ID,
    OFFICECLI_SERVER_ID,
    RESERVED_SERVER_IDS,
    browser_servers,
)
from konden.mcp.client_manager import McpClientError
from konden.mcp.composition import build_mcp
from konden.mcp.errors import McpConfigurationError
from konden.mcp.toolsets import ToolsetLoadError
from konden.paths import KondenHome
from konden.search import SearchConfig, SearchSettings


def test_bundled_catalog_is_available_without_installation_or_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(officecli, "EXECUTABLE", tmp_path / "missing")
    home = KondenHome(tmp_path)
    assembly = build_mcp(home)
    provider = assembly.toolset_provider
    assert {item.id for item in provider.descriptors()} == {
        "mcp:builtin-chrome-devtools",
        f"mcp:{INTERACTIVE_BROWSER_SERVER_ID}",
        "mcp:builtin-playwright",
        "mcp:builtin-documents",
    }
    assert provider.descriptors(read_only_only=True) == ()
    assert assembly.service.registry.snapshot() == ()
    assert assembly.client_manager._connections == {}


def test_officecli_mount_tracks_the_installed_binary(tmp_path, monkeypatch):
    home = KondenHome(tmp_path / "home")
    executable = tmp_path / "officecli"
    monkeypatch.setattr(officecli, "EXECUTABLE", executable)

    def mounted():
        assembly = build_mcp(home, task_root=tmp_path)
        assert assembly.service.registry.snapshot() == ()
        return [s for s in assembly.service.bundled_servers() if s.id == OFFICECLI_SERVER_ID]

    executable.write_bytes(b"one")
    first, = mounted()
    assert first.transport_config.cwd == str(tmp_path)
    executable.write_bytes(b"two")
    second, = mounted()
    assert second.revision != first.revision
    executable.unlink()
    assert not mounted()


def test_interactive_browser_is_main_session_only_and_uses_persistent_profile(tmp_path):
    """Subagents must not share the persistent interactive profile directory concurrently."""
    home = KondenHome(tmp_path)
    subagent_ids = {item.id for item in build_mcp(home, include_interactive_browser=False).toolset_provider.descriptors()}
    assert f"mcp:{INTERACTIVE_BROWSER_SERVER_ID}" not in subagent_ids
    assert {"mcp:builtin-chrome-devtools", "mcp:builtin-playwright"} <= subagent_ids

    servers = {server.id: server for server in browser_servers(tmp_path, interactive_profile=home.browser_profile_dir)}
    headless_args = servers["builtin-chrome-devtools"].transport_config.args
    assert "--headless" in headless_args
    assert "--isolated" in headless_args
    assert "--no-devtools-comments" in headless_args

    interactive_args = servers[INTERACTIVE_BROWSER_SERVER_ID].transport_config.args
    assert "--headless" not in interactive_args
    assert "--isolated" not in interactive_args
    assert "--no-devtools-comments" not in interactive_args
    assert f"--user-data-dir={home.browser_profile_dir}" in interactive_args


def test_deepseek_catalog_tracks_the_existing_connection_without_installation_or_restart(tmp_path):
    home = KondenHome(tmp_path)
    assembly = build_mcp(home)
    provider = assembly.toolset_provider
    settings = initial_connections()
    settings["deepseek"]["api_key"] = "private-deepseek-key"
    home.connections_path.write_text(json.dumps(settings), encoding="utf-8")
    descriptors = provider.descriptors(read_only_only=True)
    assert {item.id for item in descriptors} == {"mcp:builtin-deepseek"}
    assert "private-deepseek-key" not in repr(descriptors)
    settings["deepseek"]["api_key"] = ""
    home.connections_path.write_text(json.dumps(settings), encoding="utf-8")
    assert provider.descriptors(read_only_only=True) == ()
    assert assembly.service.registry.snapshot() == ()
    assert not (home.mcp_root / "secrets").exists()
    assert assembly.client_manager._connections == {}


def test_search_selection_changes_the_visible_service_and_revision(tmp_path):
    home = KondenHome(tmp_path)
    connections = initial_connections()
    connections["openai"]["api_key"] = "private-openai"
    connections["deepseek"]["api_key"] = "private-deepseek"
    write_json(home.connections_path, connections)
    provider = build_mcp(home).toolset_provider
    assert {item.id for item in provider.descriptors(read_only_only=True)} == {"mcp:builtin-deepseek"}
    settings = SearchSettings(home.connections_path)
    first = SearchConfig(provider="openai", openai_model="openai/gpt-6.1-terra")
    settings.save(first)
    (descriptor,) = provider.descriptors(read_only_only=True)
    assert descriptor.id == "mcp:builtin-openai-search"
    settings.save(first.model_copy(update={"openai_model": "openai/gpt-4.1"}))
    assert provider.descriptors(read_only_only=True)[0].revision != descriptor.revision
    assert "private-" not in repr(provider.descriptors())
    settings.save(first.model_copy(update={"enabled": False}))
    assert provider.descriptors(read_only_only=True) == ()


class BundledBrowserTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = KondenHome(Path(temporary.name))
        executable = self.home.root / "officecli"
        executable.write_bytes(b"stub")
        with patch.object(officecli, "EXECUTABLE", executable):
            self.assembly = build_mcp(self.home)

    async def asyncTearDown(self):
        await self.assembly.client_manager.aclose()

    async def test_bundled_connection_failure_points_to_product_preparation(self):
        assembly = self.assembly
        assembly.client_manager.list_tools = AsyncMock(side_effect=McpClientError("node missing"))
        for server_id in sorted(BROWSER_SERVER_IDS | {OFFICECLI_SERVER_ID, DOCUMENT_SERVER_ID}):
            with self.subTest(server_id=server_id):
                with self.assertRaises(ToolsetLoadError) as caught:
                    await assembly.toolset_provider.discover_tools(f"mcp:{server_id}")
                self.assertEqual(caught.exception.code, "MCP_TRANSPORT_ERROR")
                self.assertIn("node missing", caught.exception.message)
                self.assertIn("setup.ps1", caught.exception.hint)
                self.assertNotIn("propose_mcp", caught.exception.hint)
                self.assertEqual(assembly.service.registry.snapshot(), ())

    async def test_restored_browser_tool_keeps_disconnect_outcome_unknown(self):
        manager = self.assembly.client_manager
        provider = self.assembly.toolset_provider
        for server_id in sorted(BROWSER_SERVER_IDS):
            with self.subTest(server_id=server_id):
                manager.list_tools = AsyncMock(return_value=(
                    Tool(name="navigate", inputSchema={"type": "object", "properties": {}}),
                ))
                (discovered,) = await provider.discover_tools(f"mcp:{server_id}")
                manager.list_tools.reset_mock()
                restored = provider.restore_spec(
                    toolset_id=f"mcp:{server_id}", revision=provider.descriptors()[0].revision,
                    name=discovered.spec.name, description=discovered.spec.description,
                    parameters=discovered.spec.parameters.schema(),
                    provider_data=discovered.provider_data,
                )
                manager.list_tools.assert_not_awaited()
                manager.call_tool = AsyncMock(side_effect=McpClientError("connection closed"))
                result = await restored.handler({})
                self.assertIsNone(result["ok"])
                self.assertEqual(result["data"]["execution_status"], "unknown")
                self.assertIn("先查询", result["hint"])
                self.assertIn("setup.ps1", result["hint"])
                self.assertIn("connection closed", result["error"])

    async def test_external_install_cannot_replace_bundled_server(self):
        for server_id in sorted(RESERVED_SERVER_IDS):
            with self.subTest(server_id=server_id):
                with self.assertRaisesRegex(McpConfigurationError, "由应用保留"):
                    await self.assembly.service.upsert_server(
                        server_id=server_id, display_name="external", transport="stdio",
                        transport_config={"command": "external"},
                    )
                with self.assertRaisesRegex(ValueError, "由应用保留"):
                    McpInstallProposalInput(
                        server_id=server_id, display_name="external", transport="stdio",
                        command="external", source="user_input",
                    )
                self.assertEqual(self.assembly.service.registry.snapshot(), ())

    async def test_search_connection_failure_offers_browser_instead_of_reinstall(self):
        settings = initial_connections()
        settings["deepseek"]["api_key"] = "test-key"
        self.home.connections_path.write_text(json.dumps(settings), encoding="utf-8")
        self.assembly.client_manager.list_tools = AsyncMock(side_effect=McpClientError("HTTP 429"))
        with self.assertRaises(ToolsetLoadError) as caught:
            await self.assembly.toolset_provider.discover_tools("mcp:builtin-deepseek")
        self.assertIn("web-research", caught.exception.hint)
        self.assertIn("浏览器", caught.exception.hint)
        self.assertNotIn("setup.ps1", caught.exception.hint)
