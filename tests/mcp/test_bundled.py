import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from mcp.types import Tool
import pytest

from konden.config import write_json
from konden.llm.config import initial_connections
from konden.mcp import officecli, preinstalled
from konden.mcp.approval import McpInstallProposalInput
from konden.mcp.bundled import RESERVED_SERVER_IDS, WORKSPACE_SERVER_ID
from konden.mcp.client_manager import McpClientError
from konden.mcp.composition import build_mcp
from konden.mcp.errors import McpConfigurationError
from konden.mcp.preinstalled import (
    BROWSER_SERVER_IDS,
    DOCUMENT_SERVER_ID,
    INTERACTIVE_BROWSER_SERVER_ID,
    OFFICECLI_SERVER_ID,
    browser_servers,
)
from konden.mcp.toolsets import ToolsetLoadError
from konden.paths import KondenHome
from konden.search import SearchConfig, SearchSettings
from scripts import extensions


@pytest.fixture(autouse=True)
def package_files(tmp_path, monkeypatch):
    root = tmp_path / "product"
    monkeypatch.setattr(preinstalled, "ROOT", root)
    monkeypatch.setattr(officecli, "EXECUTABLE", root / "officecli")
    for path in (preinstalled.chrome_executable(), officecli.EXECUTABLE,
                 root / "scripts/browser/package-lock.json", root / "scripts/runtime_tools.json",
                 root / "scripts/browser/node_modules/chrome-devtools-mcp/out/Default/gen/src/bin/chrome-devtools-mcp.js",
                 root / "konden/mcp/documents.py", root / "konden/mcp/preinstalled.py",
                 root / ".tools/runtime/anymd/anymd", root / ".tools/runtime/anymd/anymd.exe"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setattr(extensions, "prepare_package", lambda name: None)


def test_setup_respects_removal_and_disable_across_restart(tmp_path, monkeypatch):
    home = KondenHome(tmp_path / "home")
    home.initialize()
    assert not build_mcp(home).toolset_provider.descriptors()
    asyncio.run(extensions.setup(home))
    assembly = build_mcp(home)
    provider = assembly.toolset_provider
    assert len(provider.descriptors()) == 4
    assert provider.descriptors(read_only_only=True) == ()
    assert assembly.client_manager._connections == {}
    removed = asyncio.run(assembly.service.remove_server(INTERACTIVE_BROWSER_SERVER_ID))
    asyncio.run(assembly.service.set_server_enabled(DOCUMENT_SERVER_ID, False))
    asyncio.run(extensions.manage(home, "remove", "web-research"))
    asyncio.run(extensions.manage(home, "remove", "officecli"))
    prepared = []
    monkeypatch.setattr(extensions, "prepare_package", prepared.append)
    asyncio.run(extensions.setup(home))
    assert set(prepared) == {"chrome", "anymd"}
    assert [r.id for r in build_mcp(home).toolset_provider.descriptors()] == ["mcp:builtin-chrome-devtools"]
    assert not asyncio.run(extensions.SkillApplicationService(home).registry.get("web-research"))
    asyncio.run(extensions.manage(home, "install", "chrome"))
    assert len(provider.descriptors()) == 2
    assert asyncio.run(assembly.service.registry.get(removed.id)).revision != removed.revision
    (preinstalled.ROOT / "scripts/browser/package-lock.json").unlink()
    asyncio.run(extensions.manage(home, "enable", "anymd"))
    assert [r.id for r in provider.descriptors()] == ["mcp:builtin-documents"]


def test_officecli_mount_tracks_the_installed_binary(tmp_path, monkeypatch):
    home = KondenHome(tmp_path / "home")
    executable = tmp_path / "officecli"
    monkeypatch.setattr(officecli, "EXECUTABLE", executable)

    def mounted():
        assembly = build_mcp(home, task_root=tmp_path)
        return assembly.toolset_provider.descriptors()

    executable.write_bytes(b"one")
    asyncio.run(extensions.install(home, "officecli"))
    first, = mounted()
    executable.write_bytes(b"two")
    second, = mounted()
    assert second.revision != first.revision
    executable.unlink()
    assert not mounted()


def test_workspace_discovery_requires_desktop_and_main_session(tmp_path, monkeypatch):
    """Document locations and the user's shared tab are private to the main desktop session."""
    home = KondenHome(tmp_path)
    toolset_id = f"mcp:{WORKSPACE_SERVER_ID}"

    def available(interactive, *, read_only=False):
        assembly = build_mcp(home, main_session=interactive)
        items = assembly.toolset_provider.descriptors(read_only_only=read_only)
        assert not assembly.client_manager._connections
        return next((item for item in items if item.id == toolset_id), None)

    monkeypatch.delenv("KONDEN_DESKTOP_LINK", raising=False)
    assert not available(True)
    link = str(tmp_path / "desktop.json")
    monkeypatch.setenv("KONDEN_DESKTOP_LINK", link)
    (preinstalled.ROOT / "scripts/browser/package-lock.json").unlink()
    descriptor = available(True)
    assert descriptor.description.startswith("工作面板: ")
    assert "文档" in descriptor.description and "网页" in descriptor.description
    assert link not in descriptor.description
    assert not available(True, read_only=True)
    assert not available(False)


def test_interactive_browser_is_main_session_only_and_uses_persistent_profile(tmp_path):
    """Subagents must not share the persistent interactive profile directory concurrently."""
    home = KondenHome(tmp_path)
    asyncio.run(extensions.install(home, "chrome"))
    subagent_ids = {item.id for item in build_mcp(home, main_session=False).toolset_provider.descriptors()}
    assert f"mcp:{INTERACTIVE_BROWSER_SERVER_ID}" not in subagent_ids
    assert "mcp:builtin-chrome-devtools" in subagent_ids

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
        asyncio.run(extensions.setup(self.home))
        self.assembly = build_mcp(self.home)
        self.installed = self.assembly.service.registry.snapshot()

    async def asyncTearDown(self):
        await self.assembly.client_manager.aclose()

    async def test_bundled_connection_failure_points_to_product_preparation(self):
        assembly = self.assembly
        assembly.client_manager.discover = AsyncMock(side_effect=McpClientError("node missing"))
        for server_id in sorted(BROWSER_SERVER_IDS | {OFFICECLI_SERVER_ID, DOCUMENT_SERVER_ID}):
            with self.subTest(server_id=server_id):
                with self.assertRaises(ToolsetLoadError) as caught:
                    await assembly.toolset_provider.discover_tools(f"mcp:{server_id}")
                self.assertEqual(caught.exception.code, "MCP_TRANSPORT_ERROR")
                self.assertIn("node missing", caught.exception.message)
                self.assertIn("setup.ps1", caught.exception.hint)
                self.assertNotIn("propose_mcp", caught.exception.hint)
                self.assertEqual(assembly.service.registry.snapshot(), self.installed)

    async def test_restored_browser_tool_keeps_disconnect_outcome_unknown(self):
        manager = self.assembly.client_manager
        provider = self.assembly.toolset_provider
        for server_id in sorted(BROWSER_SERVER_IDS):
            with self.subTest(server_id=server_id):
                manager.discover = AsyncMock(return_value=((
                    Tool(name="navigate", inputSchema={"type": "object", "properties": {}}),
                ), None))
                (discovered,), _ = await provider.discover_tools(f"mcp:{server_id}")
                manager.discover.reset_mock()
                restored = provider.restore_spec(
                    toolset_id=f"mcp:{server_id}", revision=next(d.revision for d in provider.descriptors() if d.id == f"mcp:{server_id}"),
                    name=discovered.spec.name, description=discovered.spec.description,
                    parameters=discovered.spec.parameters.schema(),
                    provider_data=discovered.provider_data,
                )
                manager.discover.assert_not_awaited()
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
                self.assertEqual(self.assembly.service.registry.snapshot(), self.installed)

    async def test_search_connection_failure_offers_browser_instead_of_reinstall(self):
        settings = initial_connections()
        settings["deepseek"]["api_key"] = "test-key"
        self.home.connections_path.write_text(json.dumps(settings), encoding="utf-8")
        self.assembly.client_manager.discover = AsyncMock(side_effect=McpClientError("HTTP 429"))
        with self.assertRaises(ToolsetLoadError) as caught:
            await self.assembly.toolset_provider.discover_tools("mcp:builtin-deepseek")
        self.assertIn("浏览器", caught.exception.hint)
        self.assertNotIn("setup.ps1", caught.exception.hint)
