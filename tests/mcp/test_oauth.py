"""用真实 SDK、浏览器回环和内存授权服务验证远程 MCP。"""
import asyncio
import json
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlencode, urlsplit
import webbrowser

import httpx2
import pytest

from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.mcp.approval import (
    McpRecoveryApprovalHandler,
    create_mcp_recovery_proposal_spec,
)
from konden.mcp.composition import build_mcp
from konden.mcp.registry import McpRegistry
from konden.paths import KondenHome
from tests.assistant.test_fork import rest, result
from tests.assistant.test_session_commands_process import action

URL = "https://notes.invalid/mcp"
ISSUER = "https://login.invalid"


@pytest.fixture
def oauth(monkeypatch):
    calls = []

    def browse(url):
        calls.append("browser")
        params = parse_qs(urlsplit(url).query)
        assert params["code_challenge_method"] == ["S256"]
        callback = params["redirect_uri"][0]
        assert callback.startswith("http://127.0.0.1:")
        with httpx2.Client(trust_env=False) as browser:
            assert browser.get(callback + "?code=ignored&state=bad").status_code == 400
            reply = {"state": params["state"][0], "code": "fixture", "iss": ISSUER}
            return browser.get(callback + "?" + urlencode(reply)).status_code == 200

    async def respond(request):
        path = request.url.path
        if path.startswith("/.well-known/oauth-protected-resource"):
            return httpx2.Response(200, json={"resource": URL, "authorization_servers": [ISSUER]})
        if path.startswith("/.well-known/oauth-authorization-server"):
            return httpx2.Response(200, json={
                "issuer": ISSUER, "registration_endpoint": ISSUER + "/register",
                "authorization_endpoint": ISSUER + "/authorize", "token_endpoint": ISSUER + "/oauth/token",
                "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
            })
        if path == "/register":
            calls.append("registration")
            return httpx2.Response(201, json={**json.loads(request.content), "client_id": "fixture-client"})
        if path == "/oauth/token":
            data = parse_qs(request.content.decode())
            grant = data["grant_type"][0]
            calls.append(grant)
            if grant == "authorization_code":
                assert data["code_verifier"] and data["code"] == ["fixture"]
            else:
                assert data["refresh_token"] == ["fixture-renew"]
            return httpx2.Response(200, json={
                "access_token": "fixture-access", "refresh_token": "fixture-renew",
                "token_type": "Bearer", "expires_in": 3600,
            })
        assert path == "/mcp"
        message = json.loads(request.content)
        method = message["method"]
        calls.append(method)
        if request.headers.get("authorization") != "Bearer fixture-access":
            return httpx2.Response(401, headers={
                "WWW-Authenticate": 'Bearer resource_metadata="https://notes.invalid/.well-known/oauth-protected-resource/mcp"',
            })
        if method == "notifications/initialized":
            return httpx2.Response(202)
        envelope = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "server/discover":
            envelope["error"] = {"code": -32601, "message": "Method not found"}
        elif method == "initialize":
            envelope["result"] = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "fixture", "version": "1"}}
        else:
            assert method == "tools/list"
            envelope["result"] = {"tools": [{"name": "echo", "inputSchema": {"type": "object"}}]}
        return httpx2.Response(200, json=envelope)

    class LocalClient(httpx2.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx2, "AsyncClient", LocalClient)
    monkeypatch.setattr(webbrowser, "open", browse)
    return calls


@pytest.mark.usefixtures("manual_self")
def test_chat_install_approval_without_credentials(tmp_path):
    async def run():
        home = KondenHome(tmp_path)
        async def unauthorized(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(unauthorized, "127.0.0.1", 0)
        endpoint = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/mcp"
        llm = AsyncMock()
        llm.chat.side_effect = [
            action("load_management_tools", domain="mcp"),
            result("propose_mcp_install", server_id="notes", display_name="笔记", source="user_input",
                   transport="streamable_http", url=endpoint, authentication="oauth"),
            rest(), rest(),
        ]
        async with server, open_main_session(home, AssistantConfig("openai/gpt-6.1-sol", 200000, llm), None) as main:
            await main.send("连接笔记", delivery_id="notes")
            assert not (await main.wait_idle()).last_error
            card, = (await main.conversation())["controls"]
            assert card["credential_requirement"] == "oauth" and not McpRegistry.from_home(home).snapshot()
            await main.interactions.decide("main", card["request"], True)
            assert not (await main.wait_idle()).last_error
            record, = McpRegistry.from_home(home).snapshot()
            assert record.last_http_status == 401 and not record.enabled

    asyncio.run(asyncio.wait_for(run(), 45))


def test_approved_recovery_refresh_restart_and_remove(tmp_path, oauth):
    async def run():
        home = KondenHome(tmp_path)
        mcp = build_mcp(home)
        service = mcp.service
        try:
            record = await service.upsert_server(server_id="notes", display_name="笔记", transport="streamable_http",
                                                  transport_config={"url": URL})
            child = build_mcp(home, main_session=False)
            try:
                assert not child.control_operations
                test = next(spec for spec in child.management_specs if spec.name == "test_mcp_server")
                diagnostic = await test.handler(test.parameters.validate({"server_id": record.id}))
                assert "主线" in diagnostic["hint"] and "browser" not in oauth
            finally:
                await child.client_manager.aclose()
            failed = await service.test_server(record.id)
            assert failed.last_http_status == 401 and "browser" not in oauth
            spec = create_mcp_recovery_proposal_spec(service)
            proposal = await spec.handler(spec.parameters.validate({"server_id": record.id, "authentication": "oauth"}))
            assert proposal.payload["credential_requirement"] == "oauth"
            result = await McpRecoveryApprovalHandler(service).execute(proposal.payload)
            assert result.succeeded, result.message
            assert result.data["credential_state"] == "present" and "fixture-access" not in str(result)
            assert "fixture-access" not in (home.mcp_root / "servers.json").read_text(encoding="utf-8")
            session = service.secret_store.oauth_session(record)
            session.store.put_namespace(record.id, {**session.load(), "expiry": "1"})
        finally:
            await mcp.client_manager.aclose()

        mcp, other = build_mcp(home), build_mcp(home, main_session=False)
        try:
            record = await mcp.service.registry.get("notes")
            results = await asyncio.gather(*(client.client_manager.discover(record) for client in (mcp, other)))
            assert [[tool.name for tool in tools] for tools, _ in results] == [["echo"], ["echo"]]
            assert oauth.count("browser") == oauth.count("registration") == oauth.count("refresh_token") == 1
            await mcp.service.remove_server(record.id)
            assert not session.load()
        finally:
            await other.client_manager.aclose()
            await mcp.client_manager.aclose()

    asyncio.run(run())


def test_browser_failure_can_retry_without_manual_credentials(tmp_path, oauth, monkeypatch):
    async def run():
        mcp = build_mcp(KondenHome(tmp_path))
        try:
            record = await mcp.service.upsert_server(server_id="notes", display_name="笔记", transport="streamable_http",
                                                      transport_config={"url": URL})
            with monkeypatch.context() as patch:
                patch.setattr(webbrowser, "open", lambda _: False)
                result = await mcp.service.test_and_enable(record.id)
                assert not result.succeeded and not result.record.enabled
                assert "浏览器" in result.runtime.last_error_summary
                assert mcp.service.secret_store.credential_state(record) == "none"
            assert (await mcp.service.test_and_enable(record.id)).succeeded
        finally:
            await mcp.client_manager.aclose()

    asyncio.run(run())
