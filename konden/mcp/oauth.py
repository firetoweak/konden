"""远程 MCP 的浏览器回调和 SDK 凭据存储。只在已批准的连接测试中允许交互。"""
from __future__ import annotations

import asyncio
from contextlib import aclosing, asynccontextmanager
import json
import secrets
from urllib.parse import parse_qs, urlsplit
import webbrowser

import httpx2
from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.client.auth.utils import extract_resource_metadata_from_www_auth
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)

from konden.mcp.secrets import OAuthSession

PUBLIC_CLIENT = "none"


class LoginError(httpx2.HTTPError):
    """只含可向用户展示的本地诊断。"""


def _check_url(url: str, server: str) -> None:
    target = urlsplit(url)
    host = target.hostname
    if not host or target.username is not None or target.password is not None:
        raise LoginError("OAuth 服务地址无效。")
    local = host in ("127.0.0.1", "localhost", "::1")
    if target.scheme != "https" and not (
        target.scheme == "http" and local and urlsplit(server).hostname in ("127.0.0.1", "localhost", "::1")
    ):
        raise LoginError("OAuth 端点需要 HTTPS 或本机回环地址。")


class BrowserLogin:
    def __init__(self, server: str):
        self.server = server
        self.result = asyncio.get_running_loop().create_future()
        self.state = ""
        self.listener = None

    async def start(self) -> str:
        self.listener = await asyncio.start_server(self._receive, "127.0.0.1", 0)
        self.host = "127.0.0.1:" + str(self.listener.sockets[0].getsockname()[1])
        return "http://" + self.host + "/callback"

    async def redirect(self, url: str) -> None:
        _check_url(url, self.server)
        self.state = parse_qs(urlsplit(url).query)["state"][0]
        if not await asyncio.to_thread(webbrowser.open, url):
            raise LoginError("无法打开浏览器，请检查默认浏览器后重新授权。")

    async def callback(self) -> AuthorizationCodeResult:
        try:
            async with asyncio.timeout(300):
                result = await self.result
        except TimeoutError:
            raise LoginError("浏览器授权超时，请重新连接。") from None
        if result is None:
            raise LoginError("浏览器授权被拒绝或取消。")
        return result

    async def close(self) -> None:
        self.result.cancel()
        if self.listener:
            self.listener.close()
            await self.listener.wait_closed()

    async def _receive(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
            lines = head.split("\r\n")
            method, _, rest = lines[0].partition(" ")
            target = urlsplit(rest.partition(" ")[0])
            params = parse_qs(target.query)
            states = params.get("state", [])
            if (method != "GET" or target.path != "/callback" or target.netloc
                    or "host: " + self.host not in [line.lower() for line in lines[1:]]
                    or not self.state or len(states) != 1 or not states[0].isascii()
                    or not secrets.compare_digest(states[0], self.state) or self.result.done()):
                writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
            else:
                code = params.get("code", [])
                issuer = params.get("iss", [])
                accepted = len(code) == 1 and len(issuer) <= 1 and "error" not in params
                self.result.set_result(AuthorizationCodeResult(
                    code=code[0], state=self.state, iss=issuer[0] if issuer else None,
                ) if accepted else None)
                message = "已收到授权回复，请返回 Konden 查看连接结果。" if accepted else "未授权，请返回 Konden。"
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                             b"Cache-Control: no-store\r\nConnection: close\r\n\r\n" + message.encode())
            await writer.drain()
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            # 丢弃不完整的本地 HTTP 请求，继续等原授权回复。
            return
        finally:
            writer.close()


class _Storage:
    def __init__(self, session: OAuthSession, saved):
        self.session = session
        self.saved = saved
        self.client = OAuthClientInformationFull.model_validate_json(saved["client"]) if saved else None

    async def get_tokens(self):
        return OAuthToken.model_validate_json(self.saved["tokens"]) if self.saved else None

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client_info):
        self.client = client_info

    async def set_tokens(self, tokens):
        ctx = self.provider.context
        self.session.store.put_namespace(self.session.id, {
            "url": self.session.url, "created": self.session.created,
            "client": self.client.model_dump_json(), "tokens": tokens.model_dump_json(),
            "expiry": str(ctx.token_expiry_time or 0),
            "metadata": ctx.oauth_metadata.model_dump_json() if ctx.oauth_metadata else "",
            "resource": ctx.protected_resource_metadata.model_dump_json() if ctx.protected_resource_metadata else "",
            "issuer": ctx.auth_server_url or "",
        })


class McpAuth(httpx2.Auth):
    def __init__(self, session: OAuthSession, interactive: bool):
        self.session = session
        self.interactive = interactive

    async def async_auth_flow(self, request):
        # 不让后台调用触发交互或重放工具。并发建立的连接也必须串行消费轮换式刷新令牌。
        interactive = (self.interactive and request.method == "POST"
                       and json.loads(request.content).get("method") in ("server/discover", "initialize", "tools/list"))
        challenge = None
        while True:
            if challenge is not None or self.session.load():
                _check_url(self.session.url, self.session.url)
                async with self._flow(request, challenge) as flow:
                    outgoing = await anext(flow)
                    if challenge is not None:
                        # 把已收到的 401 交给 SDK，避免重复探测。SDK 负责发现、注册、PKCE 和换码。
                        outgoing = await flow.asend(challenge)
                    while outgoing is not request:
                        _check_url(str(outgoing.url), self.session.url)
                        response = yield outgoing
                        outgoing = await flow.asend(response)
                if "Authorization" not in request.headers and (challenge is not None or not interactive):
                    raise LoginError("OAuth 授权已过期，请重新授权。")
            response = yield request
            if (not interactive or challenge is not None or response.status_code != 401
                    or not extract_resource_metadata_from_www_auth(response)):
                return
            self.interactive = False
            challenge = response

    @asynccontextmanager
    async def _flow(self, request, challenge):
        async with self.session.lock:
            saved = self.session.load() if challenge is None else {}
            login = BrowserLogin(self.session.url) if challenge is not None else None
            if not saved and not login:
                raise LoginError("OAuth 授权已移除。")
            try:
                provider = await self._provider(saved, login)
                async with aclosing(provider.async_auth_flow(request)) as flow:
                    yield flow
            except (OAuthFlowError, ValueError, webbrowser.Error, StopAsyncIteration):
                raise LoginError("OAuth 授权失败，请核对服务的发现、注册与授权设置。") from None
            finally:
                if login:
                    await login.close()

    async def _provider(self, saved, login):
        storage = _Storage(self.session, saved)
        redirects = [await login.start()] if login else storage.client.redirect_uris
        metadata = OAuthClientMetadata(client_name="Konden", redirect_uris=redirects,
                                       token_endpoint_auth_method=PUBLIC_CLIENT, application_type="native")
        provider = storage.provider = OAuthClientProvider(
            self.session.url, metadata, storage,
            redirect_handler=login.redirect if login else None,
            callback_handler=login.callback if login else None,
        )
        ctx = provider.context
        if saved:
            ctx.token_expiry_time = float(saved["expiry"]) or None
            ctx.auth_server_url = saved["issuer"] or None
            if saved["metadata"]:
                ctx.oauth_metadata = OAuthMetadata.model_validate_json(saved["metadata"])
            if saved["resource"]:
                ctx.protected_resource_metadata = ProtectedResourceMetadata.model_validate_json(saved["resource"])
        return provider
