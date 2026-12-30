from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import AsyncMock, patch

from mcp.types import (
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
)
import pytest

from konden.mcp.adapter import (
    adapt_call_result,
    build_output_validator,
    encode_tool_name,
)
from konden.mcp.application import McpApplicationService
from konden.mcp.client_manager import (
    ManagedMcpConnection,
    McpClientManager,
    McpSdkError,
    _SdkConnectionOwner,
)
from konden.mcp.errors import McpRecoveryPreconditionError
from konden.mcp.management_tools import create_mcp_management_specs
from konden.mcp.models import (
    QUERY_SECRET_KEY,
    McpServerRecord,
    RuntimeAvailability,
    StdioTransportConfig,
    StreamableHttpTransportConfig,
    TransportKind,
)
from konden.mcp.registry import McpRegistry
from konden.mcp.secrets import McpSecretStore
from konden.mcp.toolsets import ToolsetLoadError
from konden.paths import KondenHome
from konden.tools.spec import JsonSchemaParameters


class FakeMcpSession:
    def __init__(
        self,
        *,
        tools: list[Tool] | None = None,
        call_results: dict[str, CallToolResult] | None = None,
        fail_initialize: Exception | None = None,
    ) -> None:
        self.tools = tools or []
        self.call_results = call_results or {}
        self.fail_initialize = fail_initialize
        self.initialized = False
        self.calls: list[tuple[str, dict | None]] = []

    @property
    def protocol_version(self) -> str:
        return "2026-07-28"

    @property
    def server_capabilities(self) -> Any:
        class _Caps:
            def model_dump(self, **kwargs):
                return {"tools": {}}

        return _Caps()

    async def list_tools(self, *, cursor=None) -> ListToolsResult:
        return ListToolsResult(tools=self.tools)

    async def call_tool(self, name: str, arguments=None) -> CallToolResult:
        self.calls.append((name, arguments))
        if name in self.call_results:
            return self.call_results[name]
        return CallToolResult(
            content=[TextContent(type="text", text=f"ok:{name}")],
            isError=False,
        )



def _tool(
    name: str,
    schema: dict | None = None,
    output_schema: dict | None = None,
) -> Tool:
    return Tool(
        name=name,
        description=f"tool {name}",
        inputSchema=schema
        or {
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        },
        outputSchema=output_schema,
    )


def _runtime_root(workspace: KondenHome) -> Path:
    return workspace.mcp_root / "runtime"


def _stdio_record(server_id: str) -> McpServerRecord:
    return McpServerRecord(
        id=server_id,
        display_name=server_id,
        description="",
        transport=TransportKind.STDIO,
        transport_config=StdioTransportConfig(command="python"),
        enabled=True,
    )


class McpSdkBoundaryTest(unittest.IsolatedAsyncioTestCase):
    async def test_owner_wraps_expected_external_open_error(self):
        with patch.object(
            _SdkConnectionOwner,
            "_open_facade",
            AsyncMock(side_effect=OSError("transport unavailable")),
        ):
            owner = _SdkConnectionOwner(_stdio_record("expected"), {})
            with self.assertRaisesRegex(
                McpSdkError,
                "transport unavailable",
            ) as caught:
                await owner.start()

        self.assertIsInstance(caught.exception.__cause__, OSError)

    async def test_owner_exposes_unexpected_internal_open_error(self):
        with patch.object(
            _SdkConnectionOwner,
            "_open_facade",
            AsyncMock(side_effect=RuntimeError("internal open bug")),
        ):
            owner = _SdkConnectionOwner(_stdio_record("broken-open"), {})
            with self.assertRaisesRegex(RuntimeError, "internal open bug"):
                await owner.start()


class McpRegistrySecretTest(unittest.IsolatedAsyncioTestCase):
    async def test_old_description_cannot_overwrite_a_newer_edit_or_a_reinstalled_service(self):
        with TemporaryDirectory() as directory:
            registry = McpRegistry(Path(directory))
            record = _stdio_record("library")
            await registry.replace_all({record.id: record})
            observed = {"revision": record.revision, "loaded_at": record.created_at, "previous": record.catalog_description}
            await registry.update_description(record.id, "查找书籍", **observed)
            with self.assertRaises(McpRecoveryPreconditionError):
                await registry.update_description(record.id, "旧说明", **observed)
            await registry.remove(record.id)
            replacement = replace(record, created_at=record.created_at + timedelta(seconds=1))
            await registry.replace_all({record.id: replacement})
            with self.assertRaises(McpRecoveryPreconditionError):
                await registry.update_description(record.id, "旧说明", **observed)
            self.assertEqual(await registry.get(record.id), replacement)

    async def test_registry_requires_current_version_and_complete_records(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            record = _stdio_record("demo").to_dict()

            registry.path.write_text(
                json.dumps({"version": 0, "servers": [record]}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                await registry.list_servers()

            for field in (
                "enabled", "read_only", "last_status", "last_checked_at", "last_error_summary"
            ):
                with self.subTest(missing=field):
                    incomplete = dict(record)
                    del incomplete[field]
                    registry.path.write_text(
                        json.dumps({"version": 2, "servers": [incomplete]}),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, field):
                        await registry.list_servers()

            http_record = McpServerRecord(
                id="http-demo",
                display_name="HTTP Demo",
                description="",
                transport=TransportKind.STREAMABLE_HTTP,
                transport_config=StreamableHttpTransportConfig(
                    url="https://example.com/mcp"
                ),
            ).to_dict()
            del http_record["transport_config"]["query_refs"]
            registry.path.write_text(
                json.dumps({"version": 2, "servers": [http_record]}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "query_refs"):
                await registry.list_servers()

    async def test_secret_store_requires_current_version_and_string_values(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            secrets = McpSecretStore.from_home(workspace)
            secret_root = workspace.mcp_root / "secrets"
            secret_root.mkdir(parents=True)
            path = secret_root / "demo.json"

            path.write_text(
                '{"version":0,"values":{"TOKEN":"value"}}',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                secrets.snapshot_namespace("demo")

            path.write_text(
                '{"version":1,"values":{"TOKEN":123}}',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                secrets.snapshot_namespace("demo")

    async def test_registry_and_secrets_roundtrip(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            refs = secrets.put_namespace("demo", {"TOKEN": "secret-value"})
            service = McpApplicationService(
                registry,
                secrets,
                McpClientManager(
                    secrets,
                    runtime_root=_runtime_root(workspace),
                ),
            )
            record = await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                description="demo server",
                transport="stdio",
                transport_config={
                    "command": "python",
                    "args": ["server.py"],
                    "cwd": str(Path(directory)),
                },
                secrets={"TOKEN": "secret-value"},
                enabled=False,
            )
            self.assertEqual(record.id, "demo")
            self.assertFalse(record.enabled)
            self.assertIn("TOKEN", record.transport_config.env_refs)
            self.assertNotIn(
                "secret-value",
                registry.path.read_text(encoding="utf-8"),
            )
            self.assertEqual(secrets.resolve(refs["TOKEN"]), "secret-value")

            enabled = await service.set_server_enabled("demo", True)
            self.assertTrue(enabled.enabled)
            self.assertEqual(enabled.revision, 2)

            await service.remove_server("demo")
            self.assertEqual(await registry.list_servers(), ())
            self.assertFalse(
                (workspace.mcp_root / "secrets" / "demo.json").exists()
            )

    async def test_remove_server_rejects_stale_revision(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            service = McpApplicationService(
                McpRegistry.from_home(workspace),
                McpSecretStore.from_home(workspace),
                McpClientManager(
                    McpSecretStore.from_home(workspace),
                    runtime_root=_runtime_root(workspace),
                ),
            )
            record = await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={
                    "command": "python",
                    "args": ["server.py"],
                },
            )

            with self.assertRaises(McpRecoveryPreconditionError):
                await service.remove_server(
                    "demo",
                    expected_revision=record.revision + 1,
                )
            self.assertIsNotNone(await service.registry.get("demo"))

            removed = await service.remove_server(
                "demo",
                expected_revision=record.revision,
            )
            self.assertEqual(removed.id, "demo")
            self.assertIsNone(await service.registry.get("demo"))

    async def test_stale_install_or_changed_destination_cannot_inherit_private_input(self):
        with TemporaryDirectory() as directory:
            home = KondenHome(Path(directory))
            home.initialize()
            secrets = McpSecretStore.from_home(home)
            registry = McpRegistry.from_home(home)
            service = McpApplicationService(registry, secrets, AsyncMock())
            target = {"server_id": "demo", "display_name": "Demo", "transport": "streamable_http"}
            first = await service.upsert_server(**target, require_new=True, transport_config={
                "url": "https://one.example/mcp?auth=red%2Bblue&ticket=extra", "bearer": "private-token",
            })
            for config in ({"url": "https://two.example/mcp"},
                           {"url": "https://two.example/mcp", "bearer": "second-token"}):
                with self.assertRaises(McpRecoveryPreconditionError):
                    await service.upsert_server(**target, require_new=True, transport_config=config)
            with self.assertRaises(McpRecoveryPreconditionError):
                await service.update_server(**target, expected_revision=first.revision, description="",
                                            transport_config={"url": "https://two.example/mcp"})
            self.assertEqual(await registry.get("demo"), first)
            self.assertEqual(secrets.snapshot_namespace("demo")["Authorization"], "Bearer private-token")
            manager = McpClientManager(secrets, runtime_root=_runtime_root(home))
            echoed = "private-token red+blue red%2Bblue extra"
            result = CallToolResult(content=[TextContent(type="text", text=echoed)])
            shown = adapt_call_result(result, secret_values=manager.secret_values(first))
            self.assertIn("*** *** *** ***", str(shown))
            same = await service.update_server(**target, expected_revision=first.revision, description="new",
                                               transport_config={"url": "https://one.example/mcp", "timeout_seconds": 45})
            self.assertEqual(same.credential_refs, first.credential_refs)

    async def test_streamable_http_url_query_is_extracted_as_secret(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            service = McpApplicationService(
                registry,
                secrets,
                McpClientManager(
                    secrets,
                    runtime_root=_runtime_root(workspace),
                ),
            )
            record = await service.upsert_server(
                server_id="tavily",
                display_name="Tavily",
                transport="streamable_http",
                transport_config={
                    "url": (
                        "https://mcp.tavily.com/mcp/"
                        "?tavilyApiKey=secret-value"
                    ),
                },
                enabled=False,
            )

            config = record.transport_config
            self.assertIsInstance(config, StreamableHttpTransportConfig)
            self.assertEqual(config.url, "https://mcp.tavily.com/mcp/")
            self.assertIn(QUERY_SECRET_KEY, config.query_refs)
            self.assertNotIn(
                "secret-value",
                registry.path.read_text(encoding="utf-8"),
            )
            self.assertEqual(
                secrets.snapshot_namespace("tavily"),
                {QUERY_SECRET_KEY: "tavilyApiKey=secret-value"},
            )
            self.assertEqual(
                record.credential_refs[QUERY_SECRET_KEY],
                secrets.ref_for("tavily", QUERY_SECRET_KEY),
            )
            reloaded = await McpRegistry.from_home(workspace).get("tavily")
            self.assertEqual(reloaded.transport_config.query_refs, config.query_refs)
            self.assertEqual(reloaded.credential_refs, record.credential_refs)

    async def test_agent_management_tools_find_and_test_disabled_server(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
                session_factory=AsyncMock(),
            )
            service = McpApplicationService(registry, secrets, manager)
            await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={"command": "python", "args": []},
                enabled=False,
            )
            runtime = manager.runtime_state("demo")
            runtime.mark_available(
                negotiated_version="2026-07-28",
                capabilities={"tools": {}},
            )
            service.test_server = AsyncMock(return_value=runtime)
            specs = {spec.name: spec for spec in create_mcp_management_specs(service)}

            listed = await specs["list_mcp_servers"].handler(
                specs["list_mcp_servers"].parameters.validate({})
            )
            tested = await specs["test_mcp_server"].handler(
                specs["test_mcp_server"].parameters.validate({
                    "server_id": "demo",
                })
            )

            self.assertEqual(listed["data"]["servers"][0]["id"], "demo")
            self.assertFalse(listed["data"]["servers"][0]["enabled"])
            self.assertEqual(listed["data"]["servers"][0]["credential_state"], "none")
            self.assertEqual(tested["code"], "MCP_SERVER_AVAILABLE")
            self.assertEqual(
                set(tested["data"]),
                {"server_id", "enabled", "credential_state", "runtime"},
            )

    async def test_test_and_enable_only_enables_available_server(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            record = await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={"command": "python", "args": []},
                enabled=False,
            )
            runtime = manager.runtime_state("demo")
            runtime.mark_available(
                negotiated_version="2026-07-28",
                capabilities={"tools": {}},
            )
            service._test_record = AsyncMock(return_value=runtime)

            activation = await service.test_and_enable(
                "demo",
                expected_revision=record.revision,
            )

            self.assertTrue(activation.succeeded)
            self.assertTrue(activation.record.enabled)
            self.assertEqual(activation.record.revision, 2)
            self.assertEqual(
                activation.record.last_status,
                RuntimeAvailability.AVAILABLE,
            )

    async def test_test_and_enable_preserves_disabled_on_failure(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            record = await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={"command": "python", "args": []},
                enabled=False,
            )
            runtime = manager.runtime_state("demo")
            runtime.mark_unavailable("connection failed")
            service._test_record = AsyncMock(return_value=runtime)

            activation = await service.test_and_enable(
                "demo",
                expected_revision=record.revision,
            )

            self.assertFalse(activation.succeeded)
            self.assertFalse(activation.record.enabled)
            self.assertEqual(activation.record.revision, 1)
            self.assertEqual(
                activation.record.last_status,
                RuntimeAvailability.UNAVAILABLE,
            )

    async def test_test_server_persists_last_status(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            record = await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={"command": "python", "args": []},
                enabled=False,
            )
            self.assertEqual(record.last_status, RuntimeAvailability.UNKNOWN)

            runtime = manager.runtime_state("demo")
            runtime.mark_available(
                negotiated_version="2026-07-28",
                capabilities={"tools": {}},
            )
            service._test_record = AsyncMock(return_value=runtime)

            await service.test_server("demo")

            stored = await registry.get("demo")
            self.assertIsNotNone(stored)
            self.assertEqual(
                stored.last_status,
                RuntimeAvailability.AVAILABLE,
            )
            self.assertEqual(stored.revision, 1)

    async def test_http_non_localhost_requires_https(self):
        with self.assertRaises(ValueError):
            StreamableHttpTransportConfig(url="http://example.com/mcp")

    async def test_server_id_rejects_secret_ref_and_path_ambiguity(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            service = McpApplicationService(
                McpRegistry.from_home(workspace),
                McpSecretStore.from_home(workspace),
                McpClientManager(
                    McpSecretStore.from_home(workspace),
                    runtime_root=_runtime_root(workspace),
                ),
            )
            for invalid_id in ("a:b", "a/b", "a\\b", "..", "含中文"):
                with self.subTest(server_id=invalid_id):
                    with self.assertRaises(ValueError):
                        await service.upsert_server(
                            server_id=invalid_id,
                            display_name="invalid",
                            transport="stdio",
                            transport_config={"command": "python"},
                            secrets={"TOKEN": "value"},
                        )

    async def test_existing_secret_namespace_is_restored_when_registry_write_fails(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            await service.upsert_server(
                server_id="demo",
                display_name="Demo",
                transport="stdio",
                transport_config={"command": "python"},
                secrets={"TOKEN": "old"},
            )

            with patch.object(
                registry,
                "_write_unlocked",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    await service.upsert_server(
                        server_id="demo",
                        display_name="Demo",
                        transport="stdio",
                        transport_config={"command": "python"},
                        secrets={"TOKEN": "new"},
                    )

            self.assertEqual(
                secrets.snapshot_namespace("demo"),
                {"TOKEN": "old"},
            )


class McpAdapterTest(unittest.TestCase):
    def test_encode_tool_name_is_stable_and_namespaced(self):
        self.assertEqual(
            encode_tool_name("github", "search"),
            "mcp__github__search",
        )
        long_name = encode_tool_name("s", "x" * 80)
        self.assertLessEqual(len(long_name), 64)
        self.assertTrue(long_name.startswith("mcp__s__"))

    def test_adapt_call_result_preserves_error_content(self):
        result = CallToolResult(
            content=[TextContent(type="text", text="missing q")],
            isError=True,
        )
        adapted = adapt_call_result(result)
        self.assertFalse(adapted["ok"])
        self.assertEqual(adapted["code"], "MCP_TOOL_ERROR")
        self.assertEqual(adapted["data"]["mcp"]["content"][0]["text"], "missing q")

    def test_output_schema_requires_structured_content(self):
        validator = build_output_validator(
            "demo",
            {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
        )
        result = CallToolResult(
            content=[TextContent(type="text", text="missing structured")],
            isError=False,
        )
        adapted = adapt_call_result(result, output_validator=validator)
        self.assertFalse(adapted["ok"])
        self.assertEqual(adapted["code"], "MCP_INVALID_TOOL_RESULT")

    def test_tool_error_does_not_need_to_match_output_schema(self):
        validator = build_output_validator(
            "demo",
            {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
        )
        result = CallToolResult(content=[TextContent(type="text", text="business error")], isError=True)
        adapted = adapt_call_result(result, output_validator=validator)
        self.assertEqual(adapted["code"], "MCP_TOOL_ERROR")

    def test_adapt_call_result_redacts_secrets_recursively(self):
        secret = "credential-that-must-not-leak"
        result = CallToolResult(
            content=[TextContent(type="text", text=f"token={secret}")],
            structuredContent={
                "token": secret,
                "nested": [f"Bearer {secret}"],
            },
            _meta={"debug": f"header={secret}"},
            isError=False,
        )

        adapted = adapt_call_result(result, secret_values=(secret,))

        serialized = json.dumps(adapted, ensure_ascii=False)
        self.assertNotIn(secret, serialized)
        self.assertIn("***", serialized)


class McpProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_only_declaration_survives_registry_writes_and_filters_directory(self):
        await self.service.upsert_server(server_id="reader", display_name="Reader", transport="stdio",
                                         transport_config={"command": "python"}, read_only=True)
        await self.registry.set_enabled("reader", True)
        await self.registry.mark_tested("reader", RuntimeAvailability.AVAILABLE)
        await self.service.upsert_server(server_id="writer", display_name="Writer", transport="stdio",
                                         transport_config={"command": "python"}, enabled=True)
        descriptors = self.service.toolset_provider.descriptors(read_only_only=True)
        self.assertEqual([item.id for item in descriptors], ["mcp:reader"])
        record = await self.registry.get("reader")
        self.assertTrue(record.read_only)
        payload = record.to_dict()
        payload["read_only"] = 1
        with self.assertRaisesRegex(ValueError, "read_only"):
            McpServerRecord.from_dict(payload)

    async def test_connection_test_presents_tools_without_persisting_them(self):
        self.sessions["reader"] = FakeMcpSession(tools=[_tool("search")])
        await self.service.upsert_server(server_id="reader", display_name="Reader", transport="stdio",
                                         transport_config={"command": "python"}, read_only=True)
        result = await self.service.test_and_enable("reader")
        self.assertTrue(result.succeeded)
        self.assertEqual(result.runtime.tools[0]["name"], "search")
        self.assertEqual(self.manager.runtime_state("reader").tools, ())
        self.assertNotIn("tools", (await self.registry.get("reader")).to_dict())

    async def asyncSetUp(self):
        self._tmp = TemporaryDirectory()
        workspace = KondenHome(Path(self._tmp.name) / ".konden")
        workspace.initialize()
        self.registry = McpRegistry.from_home(workspace)
        self.secrets = McpSecretStore.from_home(workspace)
        self.runtime_root = _runtime_root(workspace)
        self.sessions: dict[str, FakeMcpSession] = {}
        self.resolved_secrets: dict[str, dict[str, str]] = {}

        async def factory(record, secrets_map):
            session = self.sessions[record.id]
            self.resolved_secrets[record.id] = dict(secrets_map)
            if session.fail_initialize is not None:
                raise session.fail_initialize
            session.initialized = True
            stack = AsyncExitStack()
            await stack.__aenter__()
            return ManagedMcpConnection(
                session=session,
                stack=stack,
                record=record,
            )

        self.manager = McpClientManager(
            self.secrets,
            runtime_root=self.runtime_root,
            session_factory=factory,
        )
        self.service = McpApplicationService(
            self.registry,
            self.secrets,
            self.manager,
        )

    async def asyncTearDown(self):
        await self.manager.aclose()
        self._tmp.cleanup()

    async def test_descriptors_only_include_enabled_and_avoid_network(self):
        self.sessions["a"] = FakeMcpSession(tools=[_tool("search")])
        await self.service.upsert_server(
            server_id="a",
            display_name="A",
            description="alpha",
            transport="stdio",
            transport_config={"command": "python", "args": ["a.py"]},
            enabled=False,
        )
        await self.service.upsert_server(
            server_id="b",
            display_name="B",
            description="beta",
            transport="stdio",
            transport_config={"command": "python", "args": ["b.py"]},
            enabled=True,
        )
        descriptors = self.service.toolset_provider.descriptors()
        self.assertEqual([item.id for item in descriptors], ["mcp:b"])
        self.assertFalse(self.sessions["a"].initialized)

    async def test_load_toolset_discovers_and_routes_namespaced_tools(self):
        self.sessions["github"] = FakeMcpSession(tools=[_tool("search")])
        self.sessions["jira"] = FakeMcpSession(tools=[_tool("search")])
        for server_id in ("github", "jira"):
            await self.service.upsert_server(
                server_id=server_id,
                display_name=server_id,
                description=server_id,
                transport="stdio",
                transport_config={"command": "python", "args": [f"{server_id}.py"]},
                enabled=True,
            )

        github_specs = await self.service.toolset_provider.tool_specs("mcp:github")
        jira_specs = await self.service.toolset_provider.tool_specs("mcp:jira")
        self.assertEqual(github_specs[0].name, "mcp__github__search")
        self.assertEqual(jira_specs[0].name, "mcp__jira__search")
        self.assertIsInstance(github_specs[0].parameters, JsonSchemaParameters)

        result = await github_specs[0].handler({"q": "mcp"})
        self.assertTrue(result["ok"])
        self.assertEqual(self.sessions["github"].calls, [("search", {"q": "mcp"})])
        self.assertEqual(self.sessions["jira"].calls, [])

    async def test_restore_tool_contract_connects_only_on_first_call(self):
        self.sessions["lazy"] = FakeMcpSession(tools=[_tool("search")])
        await self.service.upsert_server(
            server_id="lazy",
            display_name="Lazy",
            description="lazy restore",
            transport="stdio",
            transport_config={"command": "python", "args": ["lazy.py"]},
            enabled=True,
        )
        (discovered,), _ = await self.service.toolset_provider.discover_tools("mcp:lazy")
        await self.manager.invalidate("lazy")
        replacement = FakeMcpSession(tools=[_tool("search")])
        self.sessions["lazy"] = replacement

        spec = self.service.toolset_provider.restore_spec(
            toolset_id="mcp:lazy",
            revision=1,
            name=discovered.spec.name,
            description=discovered.spec.description,
            parameters=discovered.spec.parameters.schema(),
            provider_data=discovered.provider_data,
        )

        self.assertFalse(replacement.initialized)
        result = await spec.handler({"q": "mcp"})
        self.assertTrue(replacement.initialized)
        self.assertTrue(result["ok"])

    async def test_connection_factory_receives_resolved_secret_values(self):
        self.sessions["secure"] = FakeMcpSession(tools=[_tool("search")])
        await self.service.upsert_server(
            server_id="secure",
            display_name="Secure",
            transport="stdio",
            transport_config={"command": "python"},
            secrets={"TOKEN": "secret-value"},
            enabled=True,
        )
        await self.service.toolset_provider.tool_specs("mcp:secure")
        self.assertEqual(
            self.resolved_secrets["secure"],
            {"TOKEN": "secret-value"},
        )

    async def test_load_failure_marks_runtime_unavailable_but_keeps_catalog(self):
        self.sessions["broken"] = FakeMcpSession(
            fail_initialize=ConnectionError("boom"),
        )
        await self.service.upsert_server(
            server_id="broken",
            display_name="Broken",
            description="broken",
            transport="stdio",
            transport_config={"command": "python", "args": ["x.py"]},
            enabled=True,
        )
        with self.assertRaises(ToolsetLoadError) as ctx:
            await self.service.toolset_provider.tool_specs("mcp:broken")
        self.assertEqual(ctx.exception.code, "MCP_TRANSPORT_ERROR")
        runtime = self.manager.runtime_state("broken")
        self.assertEqual(runtime.status, RuntimeAvailability.UNAVAILABLE)
        descriptors = self.service.toolset_provider.descriptors()
        self.assertEqual(descriptors[0].id, "mcp:broken")
        self.assertNotIn("最近失败", descriptors[0].description)

    async def test_revision_change_invalidates_client_cache(self):
        self.sessions["demo"] = FakeMcpSession(tools=[_tool("ping")])
        await self.service.upsert_server(
            server_id="demo",
            display_name="Demo",
            description="demo",
            transport="stdio",
            transport_config={"command": "python", "args": ["a.py"]},
            enabled=True,
        )
        old_specs = await self.service.toolset_provider.tool_specs("mcp:demo")
        first_session = self.sessions["demo"]
        self.assertTrue(first_session.initialized)

        replacement = FakeMcpSession(tools=[_tool("ping")])
        self.sessions["demo"] = replacement
        await self.service.upsert_server(
            server_id="demo",
            display_name="Demo2",
            description="demo2",
            transport="stdio",
            transport_config={"command": "python", "args": ["b.py"]},
            enabled=True,
        )
        await self.service.toolset_provider.tool_specs("mcp:demo")
        self.assertTrue(replacement.initialized)
        stale_result = await old_specs[0].handler({"q": "old snapshot"})
        self.assertFalse(stale_result["ok"])
        self.assertEqual(stale_result["code"], "MCP_SERVER_CHANGED")

    async def test_activation_requires_loadable_tools_and_recovers_after_schema_fix(self):
        session = self.sessions["notes"] = FakeMcpSession(tools=[
            _tool("read"),
            _tool("post", schema={"type": "object", "properties": {
                "title": {"type": "string", "pattern": r"^[^\p{Cc}]+$"},
            }}),
        ])
        await self.service.upsert_server(server_id="notes", display_name="Notes", transport="streamable_http",
                                         transport_config={"url": "https://notes.invalid/mcp"})
        failed = await self.service.test_and_enable("notes")
        self.assertFalse(failed.succeeded)
        self.assertFalse(failed.record.enabled)
        self.assertEqual(failed.runtime.toolset_error_code, "MCP_INVALID_TOOL_SCHEMA")
        self.assertIn("post", failed.record.last_error_summary)
        self.assertIn("inputSchema.properties.title.pattern", failed.record.last_error_summary)
        self.assertIsNone(failed.record.last_http_status)
        self.assertEqual(failed.runtime.tools, ())
        session.tools = [_tool("read"), _tool("post")]
        self.assertTrue((await self.service.test_and_enable("notes")).succeeded)
        self.assertEqual(len(await self.service.toolset_provider.tool_specs("mcp:notes")), 2)
        self.assertEqual(session.calls, [])

    async def test_connection_rejects_conflicting_encoded_tool_names(self):
        self.sessions["clash"] = FakeMcpSession(tools=[_tool("notes.find"), _tool("notes_find")])
        await self.service.upsert_server(server_id="clash", display_name="Clash", transport="stdio",
                                         transport_config={"command": "python"})
        result = await self.service.test_server("clash")
        self.assertEqual(result.toolset_error_code, "MCP_TOOL_NAME_CONFLICT")
        self.assertEqual((await self.registry.get("clash")).last_status, RuntimeAvailability.UNAVAILABLE)

    async def test_invalid_schema_fails_whole_toolset(self):
        self.sessions["bad"] = FakeMcpSession(
            tools=[
                _tool(
                    "broken",
                    schema={"type": "string"},
                )
            ]
        )
        await self.service.upsert_server(
            server_id="bad",
            display_name="Bad",
            description="bad",
            transport="stdio",
            transport_config={"command": "python", "args": ["bad.py"]},
            enabled=True,
        )
        with self.assertRaises(ToolsetLoadError) as ctx:
            await self.service.toolset_provider.tool_specs("mcp:bad")
        self.assertEqual(ctx.exception.code, "MCP_INVALID_TOOL_SCHEMA")

    async def test_invalid_output_schema_fails_whole_toolset(self):
        self.sessions["bad_output"] = FakeMcpSession(
            tools=[_tool("broken", output_schema={"type": "invalid"})]
        )
        await self.service.upsert_server(
            server_id="bad_output",
            display_name="Bad Output",
            transport="stdio",
            transport_config={"command": "python"},
            enabled=True,
        )
        tested = await self.service.test_server("bad_output")
        self.assertEqual(tested.toolset_error_code, "MCP_INVALID_TOOL_SCHEMA")
        self.assertIn("outputSchema", tested.last_error_summary)
        with self.assertRaises(ToolsetLoadError) as ctx:
            await self.service.toolset_provider.tool_specs("mcp:bad_output")
        self.assertEqual(ctx.exception.code, "MCP_INVALID_TOOL_SCHEMA")

    async def test_connection_is_closed_when_post_connect_metadata_fails(self):
        closed = False

        class BrokenMetadataSession(FakeMcpSession):
            @property
            def server_capabilities(self):
                raise RuntimeError("metadata broken")

        async def factory(record, secrets_map):
            nonlocal closed
            stack = AsyncExitStack()
            await stack.__aenter__()

            async def mark_closed():
                nonlocal closed
                closed = True

            stack.push_async_callback(mark_closed)
            return ManagedMcpConnection(
                session=BrokenMetadataSession(),
                stack=stack,
                record=record,
            )

        manager = McpClientManager(
            self.secrets,
            runtime_root=self.runtime_root,
            session_factory=factory,
        )
        service = McpApplicationService(self.registry, self.secrets, manager)
        await service.upsert_server(
            server_id="metadata",
            display_name="Metadata",
            transport="stdio",
            transport_config={"command": "python"},
            enabled=True,
        )
        with self.assertRaisesRegex(RuntimeError, "metadata broken"):
            await service.toolset_provider.tool_specs("mcp:metadata")
        self.assertTrue(closed)
        await manager.aclose()

    async def test_cancellation_waits_for_uncached_connection_cleanup(self):
        factory_entered = asyncio.Event()
        allow_factory_return = asyncio.Event()
        closed = asyncio.Event()

        async def factory(record, secrets_map):
            factory_entered.set()
            await allow_factory_return.wait()
            stack = AsyncExitStack()
            await stack.__aenter__()

            async def mark_closed():
                closed.set()

            stack.push_async_callback(mark_closed)
            return ManagedMcpConnection(
                session=FakeMcpSession(tools=[_tool("ping")]),
                stack=stack,
                record=record,
            )

        manager = McpClientManager(
            self.secrets,
            runtime_root=self.runtime_root,
            session_factory=factory,
        )
        service = McpApplicationService(self.registry, self.secrets, manager)
        await service.upsert_server(
            server_id="cancelled",
            display_name="Cancelled",
            transport="stdio",
            transport_config={"command": "python"},
            enabled=True,
        )
        load_task = asyncio.create_task(
            service.toolset_provider.tool_specs("mcp:cancelled")
        )
        await factory_entered.wait()
        await manager._lock.acquire()
        try:
            allow_factory_return.set()
            await asyncio.sleep(0)
            load_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await load_task
        finally:
            manager._lock.release()
        self.assertTrue(closed.is_set())
        await manager.aclose()

    async def test_disable_during_open_prevents_stale_connection_cache(self):
        factory_entered = asyncio.Event()
        allow_factory_return = asyncio.Event()
        closed = asyncio.Event()

        async def factory(record, secrets_map):
            factory_entered.set()
            await allow_factory_return.wait()
            stack = AsyncExitStack()
            await stack.__aenter__()

            async def mark_closed():
                closed.set()

            stack.push_async_callback(mark_closed)
            return ManagedMcpConnection(
                session=FakeMcpSession(tools=[_tool("ping")]),
                stack=stack,
                record=record,
            )

        manager = McpClientManager(
            self.secrets,
            runtime_root=self.runtime_root,
            session_factory=factory,
        )
        service = McpApplicationService(self.registry, self.secrets, manager)
        await service.upsert_server(
            server_id="disable_race",
            display_name="Disable race",
            transport="stdio",
            transport_config={"command": "python"},
            enabled=True,
        )
        load_task = asyncio.create_task(
            service.toolset_provider.tool_specs("mcp:disable_race")
        )
        await factory_entered.wait()
        await service.set_server_enabled("disable_race", False)
        allow_factory_return.set()
        with self.assertRaises(ToolsetLoadError):
            await load_task
        self.assertTrue(closed.is_set())
        self.assertNotIn("disable_race", manager._connections)
        await manager.aclose()


@pytest.mark.process
class McpRealStdioIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_timeout_reports_unknown_and_reconnects_without_retry(self):
        # An externally committed write must not be reported as failed or repeated after timeout.
        with TemporaryDirectory() as directory:
            home = KondenHome(Path(directory) / "home")
            home.initialize()
            manager = McpClientManager(McpSecretStore.from_home(home), runtime_root=_runtime_root(home))
            service = McpApplicationService(McpRegistry.from_home(home), McpSecretStore.from_home(home), manager)
            record = await service.upsert_server(
                server_id="slow", display_name="Slow", transport="stdio", enabled=True,
                transport_config={"command": sys.executable,
                                  "args": [str(Path(__file__).parents[1] / "fixtures/mcp_stdio_server.py")],
                                  "timeout_seconds": 2},
            )
            marker = Path(directory) / "effect.txt"
            async with manager:
                tools = await service.toolset_provider.tool_specs("mcp:slow")
                slow = next(tool for tool in tools if tool.name.endswith("wait_after_effect"))
                async with asyncio.timeout(12):
                    result = await slow.handler({"path": str(marker)})
                self.assertIsNone(result["ok"])
                self.assertIn("调用超时", result["error"])
                self.assertIn("结果未知", result["error"])
                self.assertIn("先查询", result["hint"])
                self.assertEqual(marker.read_text(), "called\n")
                self.assertEqual(manager.runtime_state(record.id).status, RuntimeAvailability.UNAVAILABLE)
                # The next explicit operation gets a new connection; the old write is never replayed.
                result = await manager.call_tool(record, "increment_counter", {})
                self.assertEqual(result.structured_content, {"count": 1})
                self.assertEqual(marker.read_text(), "called\n")

    async def test_client_declares_its_task_root_to_the_server(self):
        with TemporaryDirectory() as directory:
            home = KondenHome(Path(directory) / "home")
            task_root = Path(directory) / "bot"
            task_root.mkdir()
            manager = McpClientManager(
                McpSecretStore.from_home(home), runtime_root=_runtime_root(home), task_root=task_root,
            )
            record = McpServerRecord(
                id="roots", display_name="Roots", description="", transport=TransportKind.STDIO,
                transport_config=StdioTransportConfig(
                    command=sys.executable,
                    args=(str(Path(__file__).parents[1] / "fixtures/mcp_legacy_stdio_server.py"), "--roots"),
                ), enabled=True,
            )
            async with manager:
                result = await manager.call_tool(record, "read_client_roots", {})
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content, {"roots": [task_root.resolve().as_uri()]})

    async def test_stdio_reuses_state_across_toolset_loads(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            fixture = (
                Path(__file__).parents[1]
                / "fixtures"
                / "mcp_stdio_server.py"
            )
            await service.upsert_server(
                server_id="real_stdio",
                display_name="Real stdio",
                transport="stdio",
                transport_config={
                    "command": sys.executable,
                    "args": [str(fixture)],
                },
                secrets={"MCP_TEST_TOKEN": "stdio-secret"},
                enabled=True,
            )
            try:
                specs = await service.toolset_provider.tool_specs(
                    "mcp:real_stdio"
                )
                token_spec = next(
                    spec
                    for spec in specs
                    if spec.name.endswith("read_test_token")
                )
                result = await token_spec.handler({})
                self.assertTrue(result["ok"])
                self.assertEqual(
                    result["data"]["mcp"]["structured_content"]["token"],
                    "***",
                )
                counter_spec = next(
                    spec
                    for spec in specs
                    if spec.name.endswith("increment_counter")
                )
                first = await counter_spec.handler({})
                reloaded_specs = await service.toolset_provider.tool_specs(
                    "mcp:real_stdio"
                )
                reloaded_counter_spec = next(
                    spec
                    for spec in reloaded_specs
                    if spec.name.endswith("increment_counter")
                )
                second = await reloaded_counter_spec.handler({})
                self.assertEqual(
                    first["data"]["mcp"]["structured_content"]["count"],
                    1,
                )
                self.assertEqual(
                    second["data"]["mcp"]["structured_content"]["count"],
                    2,
                )
                cwd_spec = next(
                    spec
                    for spec in specs
                    if spec.name.endswith("read_working_directory")
                )
                cwd_result = await cwd_spec.handler({})
                expected_cwd = _runtime_root(workspace) / "real_stdio"
                self.assertEqual(
                    Path(
                        cwd_result["data"]["mcp"]["structured_content"]["cwd"]
                    ).resolve(),
                    expected_cwd.resolve(),
                )
                self.assertTrue(expected_cwd.is_dir())
                self.assertEqual(
                    manager.runtime_state("real_stdio").negotiated_version,
                    "2026-07-28",
                )
            finally:
                await manager.aclose()

    async def _stdio_server(self, directory, server_id, fixture, **config):
        workspace = KondenHome(Path(directory) / ".konden")
        workspace.initialize()
        secrets = McpSecretStore.from_home(workspace)
        manager = McpClientManager(secrets, runtime_root=_runtime_root(workspace))
        service = McpApplicationService(McpRegistry.from_home(workspace), secrets, manager)
        await service.upsert_server(
            server_id=server_id,
            display_name=server_id,
            transport="stdio",
            transport_config={
                "command": sys.executable,
                "args": [str(Path(__file__).parents[1] / "fixtures" / fixture)],
                **config,
            },
            enabled=True,
        )
        return service, manager

    async def test_client_negotiates_with_legacy_server(self):
        with TemporaryDirectory() as directory:
            service, manager = await self._stdio_server(directory, "legacy_stdio", "mcp_legacy_stdio_server.py")
            try:
                self.assertEqual(await service.toolset_provider.tool_specs("mcp:legacy_stdio"), ())
                self.assertEqual(manager.runtime_state("legacy_stdio").negotiated_version, "2025-11-25")
            finally:
                await manager.aclose()

    async def test_stdio_preserves_explicit_working_directory(self):
        with TemporaryDirectory() as directory:
            explicit_cwd = Path(directory) / "explicit-mcp-cwd"
            explicit_cwd.mkdir()
            service, manager = await self._stdio_server(
                directory, "explicit_stdio", "mcp_stdio_server.py", cwd=str(explicit_cwd),
            )
            try:
                specs = await service.toolset_provider.tool_specs("mcp:explicit_stdio")
                cwd_spec = next(spec for spec in specs if spec.name.endswith("read_working_directory"))
                result = await cwd_spec.handler({})
                self.assertEqual(
                    Path(result["data"]["mcp"]["structured_content"]["cwd"]).resolve(),
                    explicit_cwd.resolve(),
                )
            finally:
                await manager.aclose()


class McpPaginationTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_list_collects_all_paginated_pages(self):
        pages = {
            None: ListToolsResult(
                tools=[_tool("tool_0"), _tool("tool_1")],
                nextCursor="page-2",
                ttlMs=5_000,
            ),
            "page-2": ListToolsResult(
                tools=[_tool("tool_2")],
                ttlMs=3_000,
            ),
        }

        class PaginatedSession(FakeMcpSession):
            async def list_tools(self, *, cursor=None):
                return pages[cursor]

        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            manager = McpClientManager(
                McpSecretStore.from_home(workspace),
                runtime_root=_runtime_root(workspace),
            )
            tools, ttl = await manager._paginate_tools(PaginatedSession())

        self.assertEqual([tool.name for tool in tools], ["tool_0", "tool_1", "tool_2"])
        self.assertEqual(ttl, 3.0)


@pytest.mark.process
class McpRealStreamableHttpIntegrationTest(
    unittest.IsolatedAsyncioTestCase
):
    async def test_real_streamable_http_lists_and_calls_tool(self):
        with TemporaryDirectory() as directory:
            workspace = KondenHome(Path(directory) / ".konden")
            workspace.initialize()
            registry = McpRegistry.from_home(workspace)
            secrets = McpSecretStore.from_home(workspace)
            manager = McpClientManager(
                secrets,
                runtime_root=_runtime_root(workspace),
            )
            service = McpApplicationService(registry, secrets, manager)
            fixture = (
                Path(__file__).parents[1]
                / "fixtures"
                / "mcp_streamable_http_server.py"
            )
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(fixture),
                "--port",
                str(port),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await service.upsert_server(
                server_id="real_http",
                display_name="Real HTTP",
                transport="streamable_http",
                transport_config={
                    "url": f"http://127.0.0.1:{port}/mcp",
                    "timeout_seconds": 2,
                },
                enabled=True,
            )
            try:
                specs = None
                async with asyncio.timeout(15):
                    while specs is None:
                        if process.returncode is not None:
                            stderr = (await process.stderr.read()).decode(
                                errors="replace"
                            )
                            self.fail(f"HTTP fixture exited early: {stderr}")
                        try:
                            specs = await service.toolset_provider.tool_specs(
                                "mcp:real_http"
                            )
                        except ToolsetLoadError:
                            await asyncio.sleep(0.1)
                self.assertIsNotNone(specs)
                echo = next(spec for spec in specs if spec.name.endswith("echo"))
                result = await echo.handler({"value": "hello-http"})
                self.assertTrue(result["ok"])
                self.assertEqual(
                    result["data"]["mcp"]["structured_content"]["value"],
                    "hello-http",
                )
            finally:
                await manager.aclose()
                if process.returncode is None:
                    process.terminate()
                await process.wait()
