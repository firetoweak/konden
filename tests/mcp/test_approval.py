from datetime import UTC, datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from konden.mcp.approval import (
    MCP_INSTALL_ACTION,
    MCP_RECOVER_ACTION,
    MCP_REMOVE_ACTION,
    McpInstallApprovalHandler,
    McpRecoveryApprovalHandler,
    McpRemoveApprovalHandler,
    McpRemoveProposalInput,
    create_mcp_install_proposal_spec,
    create_mcp_recovery_proposal_spec,
    create_mcp_remove_proposal_spec,
    create_mcp_update_proposal_spec,
    with_user_credentials,
)
from konden.mcp.errors import McpInputError, McpRecoveryPreconditionError
from konden.mcp.models import McpServerRuntimeState, RuntimeAvailability
from konden.tools.control import ControlApprovalProposal
from konden.tools.spec import ToolArgumentsError


class McpInstallProposalTest(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _spec(existing=None):
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=existing)),
        )
        return create_mcp_install_proposal_spec(service)

    async def test_agent_constructs_frozen_stdio_proposal(self):
        spec = self._spec()
        input_data = spec.parameters.validate({
            "server_id": "filesystem",
            "display_name": "Filesystem MCP",
            "description": "检索本地资料。",
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "E:\\myCard"],
            "source": "official_documentation",
        })

        result = await spec.handler(input_data)

        self.assertIsInstance(result, ControlApprovalProposal)
        self.assertEqual(result.action, MCP_INSTALL_ACTION)
        self.assertTrue(spec.control_boundary)
        self.assertNotIn("secrets", result.payload)
        self.assertIn("可执行文件：npx", result.summary)
        self.assertIn(result.payload["description"], result.summary)
        self.assertEqual(result.payload["description"], "检索本地资料。")

    async def test_model_cannot_propose_inline_credentials(self):
        spec = self._spec()
        self.assertTrue({"env", "headers", "bearer"}.isdisjoint(spec.parameters.schema()["properties"]))
        for fields in (
            {"transport": "stdio", "command": "server", "env": {"KEY": "secret-value"}},
            {"transport": "streamable_http", "url": "https://example.com/mcp", "bearer": "token-value"},
            {"transport": "streamable_http", "url": "https://example.com/mcp", "headers": {"X-Key": "secret-value"}},
            {"transport": "streamable_http", "url": "https://example.com/mcp?key=secret-value"},
            {"transport": "streamable_http", "url": "https://example.com/mcp#secret-value"},
        ):
            with self.subTest(fields=fields), self.assertRaises(ToolArgumentsError):
                spec.parameters.validate({
                    "server_id": "remote", "display_name": "Remote", "source": "user_input", **fields,
                })

    def test_private_inputs_do_not_rewrite_the_approved_http_target_or_frozen_proposal(self):
        original = {"transport": "streamable_http", "transport_config": {"url": "https://example.org/mcp"}}
        credentials = {"bearer": "test-token", "headers": {"X-Key": "value"}, "query": "ticket=one%23two"}
        payload = with_user_credentials(original, credentials)
        self.assertEqual(payload["transport_config"], {
            "url": "https://example.org/mcp?ticket=one%23two",
            "headers": {"X-Key": "value"}, "bearer": "test-token",
        })
        self.assertEqual(original["transport_config"], {"url": "https://example.org/mcp"})
        for invalid in ({"url": "https://other.example/"}, {"env": {}}, {"query": "a#part"},
                        {"query": "   "}, {"headers": {"X-Key": " "}}, {"headers": {"X-Key": "值"}},
                        {"bearer": "x", "headers": {"authorization": "other"}},
                        {"headers": {"A": "one", "a": "two"}}, {"headers": {"key": "value\nnext"}}):
            with self.subTest(invalid=invalid), self.assertRaises(McpInputError):
                with_user_credentials(original, invalid)

    async def test_rejects_invalid_user_or_model_input(self):
        spec = self._spec()
        stdio = {"transport": "stdio", "command": "npx", "args": ["server"]}
        http = {"transport": "streamable_http", "url": "https://example.com/mcp"}
        cases = (
            {**stdio, "command": "cmd.exe", "args": ["/c", "npm install x && x"]},
            {**stdio, "source": "model_inference"},
            {**http, "url": "https://user:pass@example.com/mcp"},
            {**http, "url": "https://example.com/mcp\nextra"},
            {**stdio, "headers": {"Authorization": "secret"}},
            {**stdio, "bearer": "secret"},
            {**http, "env": {"KEY": "secret"}},
        )
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ToolArgumentsError):
                spec.parameters.validate({
                    "server_id": "demo",
                    "display_name": "Demo",
                    "source": "user_input",
                    **fields,
                })

    async def test_existing_id_is_not_silently_overwritten(self):
        existing = SimpleNamespace(id="demo", enabled=True, revision=7)
        spec = self._spec(existing)
        input_data = spec.parameters.validate({
            "server_id": "demo",
            "display_name": "Demo",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
            "source": "user_input",
        })

        result = await spec.handler(input_data)

        self.assertEqual(result["code"], "MCP_SERVER_ALREADY_REGISTERED")

    async def test_update_is_explicit_and_freezes_existing_revision(self):
        existing = SimpleNamespace(id="demo", enabled=True, revision=7, created_at=datetime.now(UTC),
                                   description="可查阅文档目录")
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=existing)),
        )
        spec = create_mcp_update_proposal_spec(service)
        input_data = spec.parameters.validate({
            "server_id": "demo",
            "display_name": "Demo v2",
            "transport": "stdio",
            "command": "python",
            "args": ["server-v2.py"],
            "source": "official_documentation",
        })

        request = await spec.handler(input_data)

        self.assertIsInstance(request, ControlApprovalProposal)
        self.assertEqual(request.payload["expected_revision"], 7)
        self.assertEqual(request.payload["description"], existing.description)
        self.assertIn(existing.description, request.summary)
        self.assertEqual(
            request.payload["transport_config"]["args"],
            ("server-v2.py",),
        )


class McpInstallApprovalHandlerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = SimpleNamespace(
            upsert_server=AsyncMock(),
            test_and_enable=AsyncMock(),
        )
        self.handler = McpInstallApprovalHandler(self.service)
        self.payload = {
            "server_id": "demo",
            "display_name": "Demo",
            "description": "demo server",
            "read_only": False,
            "transport": "stdio",
            "transport_config": {
                "command": "python",
                "args": ["server.py"],
                "cwd": None,
            },
            "source": "user_input",
        }

    async def test_registers_disabled_then_tests_then_enables(self):
        self.service.upsert_server.return_value = SimpleNamespace(
            id="demo",
            revision=1,
            created_at=datetime.now(UTC),
        )
        runtime = McpServerRuntimeState(status=RuntimeAvailability.AVAILABLE)
        enabled = SimpleNamespace(
            id="demo",
            revision=2, enabled=True,
            toolset_id="mcp:demo",
        )
        self.service.test_and_enable.return_value = SimpleNamespace(
            succeeded=True, credential_state="none",
            runtime=runtime,
            record=enabled,
        )

        result = await self.handler.execute(self.payload)

        self.assertTrue(result.succeeded)
        self.assertIs(self.service.upsert_server.await_args.kwargs["enabled"], False)
        self.assertIs(self.service.upsert_server.await_args.kwargs["require_new"], True)
        self.service.test_and_enable.assert_awaited_once_with(
            "demo",
            expected_revision=1,
            expected_created_at=self.service.upsert_server.return_value.created_at.isoformat(),
        )

    async def test_stale_install_does_not_start_a_second_target(self):
        self.service.upsert_server.side_effect = McpRecoveryPreconditionError("已注册")
        result = await self.handler.execute(self.payload)
        self.assertFalse(result.succeeded)
        self.assertIn("已注册", result.message)
        self.service.test_and_enable.assert_not_awaited()

    async def test_failed_test_keeps_server_disabled(self):
        self.service.upsert_server.return_value = SimpleNamespace(
            id="demo",
            revision=1,
            created_at=datetime.now(UTC),
        )
        runtime = McpServerRuntimeState(
            status=RuntimeAvailability.UNAVAILABLE,
            last_error_summary="connection failed",
        )
        self.service.test_and_enable.return_value = SimpleNamespace(
            succeeded=False, credential_state="none",
            runtime=runtime,
            record=SimpleNamespace(id="demo", revision=1, enabled=False),
        )

        result = await self.handler.execute(self.payload)

        self.assertFalse(result.succeeded)
        self.assertFalse(result.data["enabled"])


class McpRecoveryApprovalTest(unittest.IsolatedAsyncioTestCase):
    async def test_proposal_freezes_disabled_server_revision(self):
        record = SimpleNamespace(
            id="demo",
            display_name="Demo",
            enabled=False,
            last_http_status=None,
            transport_config=None,
            revision=4,
        )
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=record)),
        )
        spec = create_mcp_recovery_proposal_spec(service)
        input_data = spec.parameters.validate({"server_id": "demo"})

        result = await spec.handler(input_data)

        self.assertIsInstance(result, ControlApprovalProposal)
        self.assertEqual(result.action, MCP_RECOVER_ACTION)
        self.assertEqual(result.payload["expected_revision"], 4)
        self.assertTrue(spec.control_boundary)

    async def test_missing_server_does_not_create_approval(self):
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=None)),
        )
        spec = create_mcp_recovery_proposal_spec(service)
        input_data = spec.parameters.validate({"server_id": "missing"})

        result = await spec.handler(input_data)

        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "MCP_SERVER_NOT_FOUND")

    async def test_handler_tests_and_enables_expected_revision(self):
        runtime = McpServerRuntimeState(status=RuntimeAvailability.AVAILABLE)
        enabled = SimpleNamespace(id="demo", revision=5, toolset_id="mcp:demo", enabled=True)
        service = SimpleNamespace(
            test_and_enable=AsyncMock(return_value=SimpleNamespace(
                succeeded=True, credential_state="none",
                runtime=runtime,
                record=enabled,
            )),
        )
        handler = McpRecoveryApprovalHandler(service)

        result = await handler.execute({
            "server_id": "demo",
            "expected_revision": 4,
        })

        self.assertTrue(result.succeeded)
        service.test_and_enable.assert_awaited_once_with(
            "demo",
            expected_revision=4,
        )
        self.assertTrue(result.data["enabled"])

    async def test_handler_only_converts_declared_recovery_precondition(self):
        service = SimpleNamespace(
            test_and_enable=AsyncMock(
                side_effect=McpRecoveryPreconditionError("revision changed")
            ),
        )
        handler = McpRecoveryApprovalHandler(service)

        result = await handler.execute({
            "server_id": "demo",
            "expected_revision": 4,
        })

        self.assertFalse(result.succeeded)
        self.assertIn("revision changed", result.message)

    async def test_handler_exposes_unexpected_service_value_error(self):
        service = SimpleNamespace(
            test_and_enable=AsyncMock(
                side_effect=ValueError("internal service bug")
            ),
        )
        handler = McpRecoveryApprovalHandler(service)

        with self.assertRaisesRegex(ValueError, "internal service bug"):
            await handler.execute({
                "server_id": "demo",
                "expected_revision": 4,
            })

    async def test_handler_keeps_unavailable_server_disabled(self):
        runtime = McpServerRuntimeState(
            status=RuntimeAvailability.UNAVAILABLE,
            last_error_summary="connection failed",
        )
        service = SimpleNamespace(
            test_and_enable=AsyncMock(return_value=SimpleNamespace(
                succeeded=False, credential_state="none",
                runtime=runtime,
                record=SimpleNamespace(id="demo", revision=4, enabled=False),
            )),
        )
        handler = McpRecoveryApprovalHandler(service)

        result = await handler.execute({
            "server_id": "demo",
            "expected_revision": 4,
        })

        self.assertFalse(result.succeeded)
        self.assertFalse(result.data["enabled"])
        self.assertEqual(
            result.data["runtime"]["last_error_summary"],
            "connection failed",
        )


class McpRemoveApprovalTest(unittest.IsolatedAsyncioTestCase):
    async def test_proposal_freezes_registered_revision(self):
        record = SimpleNamespace(
            id="demo",
            display_name="Demo",
            enabled=True,
            revision=3,
        )
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=record)),
        )
        spec = create_mcp_remove_proposal_spec(service)
        input_data = spec.parameters.validate({"server_id": "demo"})

        result = await spec.handler(input_data)

        self.assertIsInstance(result, ControlApprovalProposal)
        self.assertEqual(result.action, MCP_REMOVE_ACTION)
        self.assertEqual(result.payload["expected_revision"], 3)
        self.assertTrue(spec.control_boundary)

    async def test_missing_server_does_not_create_approval(self):
        service = SimpleNamespace(
            registry=SimpleNamespace(get=AsyncMock(return_value=None)),
        )
        spec = create_mcp_remove_proposal_spec(service)
        result = await spec.handler(McpRemoveProposalInput(server_id="missing"))

        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "MCP_SERVER_NOT_FOUND")

    async def test_handler_removes_expected_revision(self):
        service = SimpleNamespace(
            remove_server=AsyncMock(
                return_value=SimpleNamespace(id="demo", revision=3)
            ),
        )
        handler = McpRemoveApprovalHandler(service)

        result = await handler.execute({
            "server_id": "demo",
            "expected_revision": 3,
        })

        self.assertTrue(result.succeeded)
        service.remove_server.assert_awaited_once_with(
            "demo",
            expected_revision=3,
        )

    async def test_handler_only_converts_declared_precondition(self):
        service = SimpleNamespace(
            remove_server=AsyncMock(
                side_effect=McpRecoveryPreconditionError("revision changed")
            ),
        )
        handler = McpRemoveApprovalHandler(service)

        result = await handler.execute({
            "server_id": "demo",
            "expected_revision": 3,
        })

        self.assertFalse(result.succeeded)
        self.assertIn("revision changed", result.message)
