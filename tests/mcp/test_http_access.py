"""用真实 MCP 客户端和内存 HTTP 服务检查连接诊断、审批与凭据更新。"""
import asyncio
import json

import httpx2
import pytest

from konden.mcp.approval import (
    McpRecoveryApprovalHandler,
    McpUpdateApprovalHandler,
    create_mcp_recovery_proposal_spec,
    create_mcp_update_proposal_spec,
    with_user_credentials,
)
from konden.mcp.composition import build_mcp
from konden.mcp.errors import McpInputError, McpRecoveryPreconditionError
from konden.mcp.models import RuntimeAvailability
from konden.paths import KondenHome

URL = "https://example.invalid/mcp"


@pytest.fixture
def endpoint(monkeypatch):
    calls = []

    async def respond(request):
        message = json.loads(request.content)
        method = message["method"]
        calls.append(method)
        if request.url.path == "/offline":
            raise httpx2.ConnectError("private-network-diagnostic", request=request)
        if request.url.path == "/timeout":
            raise httpx2.ReadTimeout("private-network-diagnostic", request=request)
        if request.url.path == "/protocol":
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"],
                                              "error": {"code": -32601, "message": "private-server-reply"}})
        if request.headers.get("authorization") != "Bearer sample-token":
            status = {"/forbidden": 403, "/down": 503, "/missing": 404}.get(request.url.path, 401)
            return httpx2.Response(status, json={"error": "private-server-reply"})
        if method == "server/discover":
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"],
                                              "error": {"code": -32601, "message": "Method not found"}})
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                      "instructions": "请按城市查找天气。", "serverInfo": {"name": "fixture", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        elif method == "notifications/initialized":
            return httpx2.Response(202)
        else:
            raise AssertionError(method)
        return httpx2.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})

    class LocalClient(httpx2.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", LocalClient)
    return calls


def test_unauthorized_recovery_uses_registered_target_and_only_discovers_tools(tmp_path, endpoint):
    async def run():
        mcp = build_mcp(KondenHome(tmp_path))
        service = mcp.service
        try:
            record = await service.upsert_server(server_id="notes", display_name="笔记", transport="streamable_http",
                                                  transport_config={"url": URL, "timeout_seconds": 3}, read_only=True)
            failed = await service.test_server(record.id)
            assert failed.last_http_status == 401 and "未配置" in failed.last_error_summary
            registered = await service.registry.get(record.id)
            assert not registered.enabled and registered.revision == record.revision
            listing = next(spec for spec in mcp.management_specs if spec.name == "list_mcp_servers")
            listed, = (await listing.handler(listing.parameters.validate({})))["data"]["servers"]
            assert listed["credential_state"] == "none" and listed["last_http_status"] == 401 and listed["url"] == URL
            assert "private-server-reply" not in str(listed)
            update = create_mcp_update_proposal_spec(service)
            card = await update.handler(update.parameters.validate({
                "server_id": "notes", "display_name": "笔记", "source": "user_input",
                "transport": "streamable_http", "url": URL,
            }))
            assert "准备更新" in card.summary and "准备安装" not in card.summary
            assert card.payload["credential_requirement"] == "credentials"
            spec = create_mcp_recovery_proposal_spec(service)
            handler = McpRecoveryApprovalHandler(service)
            proposal = await spec.handler(spec.parameters.validate({"server_id": record.id}))
            assert URL in proposal.summary and "401" in proposal.summary
            assert proposal.payload["credential_requirement"] == "credentials"
            invalid = await handler.execute(with_user_credentials(proposal.payload, {
                "bearer": "bad-token", "headers": {"X-Example": "keep-me"}, "query": "q=private",
            }))
            assert not invalid.succeeded and invalid.data["credential_state"] == "present"
            assert "未通过认证" in invalid.message and "bad-token" not in str(invalid)
            card = await spec.handler(spec.parameters.validate({"server_id": "notes", "authentication": "bearer"}))
            for secret in ("bad-token", "keep-me", "q=private", "private-server-reply"):
                assert secret not in str(card) and secret not in service.registry.path.read_text(encoding="utf-8")
            for bad in ({}, {"bearer": "Bearer already-prefixed"}, {"headers": {"X": "value"}}):
                with pytest.raises(McpInputError):
                    with_user_credentials(card.payload, bad)
            ok = await handler.execute(with_user_credentials(card.payload, {"bearer": "sample-token"}))
            assert ok.succeeded and ok.data["enabled"] and ok.data["credential_state"] == "present"
            assert [tool["name"] for tool in ok.data["runtime"]["tools"]] == ["echo"]
            assert "sample-token" not in str(ok)
            assert "请按城市查找天气" not in str(ok)
            tools, instructions = await service.toolset_provider.discover_tools("mcp:notes")
            assert [tool.spec.name for tool in tools] == ["mcp__notes__echo"]
            assert instructions == "请按城市查找天气。"
            current, = await service.registry.list_servers()
            assert current.read_only and current.display_name == "笔记" and current.transport_config.timeout_seconds == 3
            assert current.last_http_status is None and current.last_error_summary == ""
            assert current.transport_config.url == URL
            assert set(service.secret_store.resolve_many(current.credential_refs).values()) == {
                "Bearer sample-token", "keep-me", "q=private",
            }
            assert "tools/call" not in endpoint and "tools/list" in endpoint
            # A stale request cannot overwrite the credentials or re-enable another target.
            stale = await handler.execute(with_user_credentials(card.payload, {"bearer": "discarded"}))
            assert not stale.succeeded and "discarded" not in str(service.secret_store.snapshot_namespace("notes"))
        finally:
            await mcp.client_manager.aclose()

    asyncio.run(run())


def test_old_approval_and_late_result_cannot_touch_a_recreated_service(tmp_path):
    async def run():
        mcp = build_mcp(KondenHome(tmp_path))
        service = mcp.service
        args = {"server_id": "test", "display_name": "测试", "transport": "streamable_http", "transport_config": {"url": URL}}
        first = await service.upsert_server(**args)
        spec = create_mcp_recovery_proposal_spec(service)
        proposal = await spec.handler(spec.parameters.validate({"server_id": first.id, "authentication": "bearer"}))
        update = create_mcp_update_proposal_spec(service)
        old_update = await update.handler(update.parameters.validate({
            "server_id": first.id, "display_name": "原服务", "source": "user_input",
            "transport": "streamable_http", "url": URL,
        }))
        await service.remove_server(first.id)
        other = await service.upsert_server(**args)
        assert first.revision == other.revision
        result = await McpRecoveryApprovalHandler(service).execute(
            with_user_credentials(proposal.payload, {"bearer": "discarded"}),
        )
        assert not result.succeeded and not service.secret_store.snapshot_namespace(first.id)
        result = await McpUpdateApprovalHandler(service).execute(
            with_user_credentials(old_update.payload, {"bearer": "discarded"}),
        )
        assert not result.succeeded and not service.secret_store.snapshot_namespace(first.id)
        with pytest.raises(McpRecoveryPreconditionError):
            await service.registry.mark_tested(first.id, first.last_status, http_status=401, expected=first)
        with pytest.raises(McpRecoveryPreconditionError):
            await service.registry.set_enabled(first.id, True, expected=first)
        assert await service.registry.get(first.id) == other
        await mcp.client_manager.aclose()

    asyncio.run(run())


def test_legacy_failure_can_add_a_token_without_a_second_anonymous_attempt(tmp_path, endpoint):
    async def run():
        mcp = build_mcp(KondenHome(tmp_path))
        service = mcp.service
        try:
            await service.upsert_server(server_id="demo", display_name="已有服务", transport="streamable_http",
                                        transport_config={"url": URL})
            old = await service.registry.mark_tested(
                "demo", RuntimeAvailability.UNAVAILABLE, error_summary="Server returned an error response",
            )
            previous = old.to_dict()
            previous.pop("last_http_status", None)
            service.registry.path.write_text(json.dumps({"version": 2, "servers": [previous]}), encoding="utf-8")
            spec = create_mcp_recovery_proposal_spec(service)
            recover = McpRecoveryApprovalHandler(service)
            args = spec.parameters.validate({"server_id": "demo"})
            card = await spec.handler(args)
            assert card.payload["transport"] == "streamable_http" and "尚未配置凭据" in card.summary
            assert not endpoint
            result = await recover.execute(with_user_credentials(card.payload, {"bearer": "sample-token"}))
            assert result.succeeded and result.data["enabled"]
            before = await service.registry.get("demo")
            # 只重连不改配置，也不替换凭据。
            reconnect = await spec.handler(args)
            assert (await recover.execute(reconnect.payload)).succeeded
            assert (await service.registry.get("demo")).revision == before.revision
        finally:
            await mcp.client_manager.aclose()

    asyncio.run(run())


def test_non_authentication_errors_do_not_request_another_password(tmp_path, endpoint):
    async def run():
        mcp = build_mcp(KondenHome(tmp_path))
        try:
            for path, status, expected in (
                ("forbidden", 403, "HTTP 403"), ("missing", 404, "HTTP 404"), ("down", 503, "HTTP 503"),
                ("offline", None, "网络连接失败"), ("timeout", None, "超时"), ("protocol", None, "MCP 协议错误"),
            ):
                await mcp.service.upsert_server(server_id=path, display_name=path, transport="streamable_http",
                                                transport_config={"url": f"https://example.invalid/{path}"})
                runtime = await mcp.service.test_server(path)
                assert runtime.last_http_status == status
                assert expected in runtime.last_error_summary and "private-" not in runtime.last_error_summary
                spec = create_mcp_recovery_proposal_spec(mcp.service)
                card = await spec.handler(spec.parameters.validate({"server_id": path}))
                assert "credential_requirement" not in card.payload
        finally:
            await mcp.client_manager.aclose()

    asyncio.run(run())
