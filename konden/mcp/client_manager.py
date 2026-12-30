from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import unquote_plus

import anyio

from konden.mcp.models import (
    QUERY_SECRET_KEY,
    McpServerRecord,
    McpServerRuntimeState,
    StdioTransportConfig,
    StreamableHttpTransportConfig,
    TransportKind,
    sanitize_error_summary,
)
from konden.mcp.secrets import McpSecretStore

if TYPE_CHECKING:
    from mcp import Client
    from mcp.types import (
        CallToolResult,
        InputRequiredResult,
        ListToolsResult,
        Tool,
    )


class McpClientError(RuntimeError):
    """MCP 外部连接边界的预期失败。"""

    http_status: int | None = None


class McpSdkError(McpClientError):
    """MCP SDK/transport 在外部调用边界返回的失败。"""


class McpToolNotStartedError(McpSdkError):
    """建立连接失败，尚未调用服务端工具。"""


class McpConnectionInvalidatedError(McpClientError):
    """连接建立期间被外部配置变更主动失效。"""


def _expected_sdk_errors() -> tuple[type[BaseException], ...]:
    # The SDK is imported only when a server is actually used; Sessions without
    # MCP servers never pay its import cost.
    import httpx2
    from mcp import MCPError

    return (
        MCPError,
        TimeoutError,
        OSError,
        httpx2.HTTPError,
        anyio.EndOfStream,
        anyio.BrokenResourceError,
        anyio.ClosedResourceError,
    )


def _is_expected_sdk_error(exc: BaseException) -> bool:
    if isinstance(exc, (McpSdkError, *_expected_sdk_errors())):
        return True
    return isinstance(exc, BaseExceptionGroup) and all(
        _is_expected_sdk_error(item) for item in exc.exceptions
    )


def _sdk_error(exc: BaseException) -> McpSdkError:
    if isinstance(exc, BaseExceptionGroup):
        return McpSdkError("; ".join(str(_sdk_error(item)) for item in exc.exceptions))
    return McpSdkError(str(exc) or type(exc).__name__)


_OWNER_STOPPED_PREFIX = "MCP connection owner 已停止:"
_INTERNAL_TRANSPORT_PREFIXES = (
    _OWNER_STOPPED_PREFIX,
    "MCP connection invalidated while opening:",
    "MCP owner 运行失败且关闭失败",
    "MCP owner 启动失败且清理又失败",
    "关闭 MCP 连接时发生多个错误",
)


def _task_is_cancelling() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _leaves(exc: BaseException) -> tuple[BaseException, ...]:
    if isinstance(exc, BaseExceptionGroup):
        return tuple(leaf for item in exc.exceptions for leaf in _leaves(item))
    return (exc,)


def http_test_error(record: McpServerRecord, status: int | None, exc: BaseException) -> str:
    """测试结果会持久化并展示给模型，不回显远端正文、请求头或完整网址。"""
    from konden.mcp.oauth import LoginError

    for cause in _leaves(exc.__cause__ or exc):
        if isinstance(cause, LoginError):
            return str(cause)
    if status == 401:
        reason = "已配置的凭据未通过认证" if record.credential_refs else "未配置连接凭据"
        return f"HTTP 401 · {reason}，请使用 OAuth 重连或在审批卡中填写有效凭据。"
    if status == 403:
        return "HTTP 403 · 服务拒绝访问，请核对授权范围、应用状态和访问限制。"
    if status in (404, 405, 406, 415):
        return f"HTTP {status} · 请核对 MCP 端点和 Streamable HTTP 支持。"
    if status:
        return f"HTTP {status} · 服务返回错误，请核对服务状态。"
    import httpx2
    from mcp import MCPError

    causes = _leaves(exc.__cause__ or exc)
    if any(_is_timeout(cause) for cause in causes):
        return "连接或响应超时，请检查网络和服务状态。"
    if any(isinstance(cause, (OSError, httpx2.TransportError)) for cause in causes):
        return "网络连接失败，请检查地址、网络和服务状态。"
    if any(isinstance(cause, MCPError) for cause in causes):
        return "MCP 协议错误，请核对服务地址和 Streamable HTTP 支持。"
    return "MCP 连接中断，请检查网络和服务状态。"


def _is_transport_failure(exc: BaseException) -> bool:
    """外部传输失败。断线收尾混入的 CancelledError 仍算传输失败。

    当前任务正在被取消时，CancelledError 继续是取消，不收成传输失败。
    """

    if isinstance(exc, asyncio.CancelledError):
        return not _task_is_cancelling()
    if isinstance(exc, BaseExceptionGroup):
        if _task_is_cancelling():
            return _is_expected_sdk_error(exc)
        rest = [
            leaf
            for leaf in _leaves(exc)
            if not isinstance(leaf, asyncio.CancelledError)
        ]
        return bool(rest) and all(_is_expected_sdk_error(leaf) for leaf in rest)
    return _is_expected_sdk_error(exc)


def _external_details(
    exc: BaseException,
    seen: set[int] | None = None,
) -> tuple[str, ...]:
    if seen is None:
        seen = set()
    if id(exc) in seen:
        return ()
    seen.add(id(exc))
    if isinstance(exc, BaseExceptionGroup):
        details: list[str] = []
        for item in exc.exceptions:
            details.extend(_external_details(item, seen))
        return tuple(dict.fromkeys(details))
    if isinstance(exc, asyncio.CancelledError):
        return ()
    if isinstance(exc, McpSdkError) and exc.__cause__ is not None:
        return _external_details(exc.__cause__, seen)
    text = " ".join(str(exc).split())
    if not text and isinstance(exc, TimeoutError):
        return ("请求超时",)
    if not text or text.startswith(_INTERNAL_TRANSPORT_PREFIXES):
        if exc.__cause__ is not None:
            return _external_details(exc.__cause__, seen)
        return ()
    return (text,)


def _transport_failure_text(server_name: str, exc: BaseException) -> str:
    text = (f"对 {server_name} 的调用超时，未取得最终结果" if _is_timeout(exc)
            else f"与 {server_name} 的连接中断，未取得最终结果")
    details = _external_details(exc)
    if details:
        text = f"{text}：{'；'.join(details)}"
    return text


def _is_timeout(exc: BaseException) -> bool:
    import httpx2
    from mcp import MCPError
    from mcp_types import REQUEST_TIMEOUT

    if isinstance(exc, (TimeoutError, httpx2.TimeoutException)):
        return True
    if isinstance(exc, MCPError) and exc.code == REQUEST_TIMEOUT:
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_is_timeout(item) for item in exc.exceptions)
    return exc.__cause__ is not None and _is_timeout(exc.__cause__)


async def _finish_cleanup(cleanup: Awaitable[None]) -> None:
    """即使外层任务正在取消，也等待资源清理真正结束。"""
    task = asyncio.create_task(cleanup)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task


class McpSession(Protocol):
    @property
    def protocol_version(self) -> str | None:
        ...

    @property
    def server_capabilities(self) -> Any:
        ...

    async def list_tools(self, *, cursor: str | None = None) -> ListToolsResult:
        ...

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        ...


@dataclass(frozen=True)
class _SdkClientFacade:
    """固定 konden 所需的 v2 Client 子集，并保留 input_required。"""

    client: Client

    @property
    def instructions(self) -> str | None:
        return self.client.instructions

    @property
    def protocol_version(self) -> str:
        return self.client.protocol_version

    @property
    def server_capabilities(self) -> Any:
        return self.client.server_capabilities

    async def list_tools(self, *, cursor: str | None = None) -> ListToolsResult:
        return await self.client.list_tools(cursor=cursor, cache_mode="bypass")

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        return await self.client.session.call_tool(
            name,
            arguments,
            allow_input_required=True,
        )


SessionFactory = Callable[
    [McpServerRecord, Mapping[str, str]],
    Awaitable["ManagedMcpConnection"],
]


@dataclass
class ManagedMcpConnection:
    session: McpSession
    stack: AsyncExitStack | None
    record: McpServerRecord
    negotiated_version: str | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)
    tools_cache: tuple[Tool, ...] | None = None
    tools_cache_expires_at: float | None = None
    cacheable: bool = True
    close_handler: Callable[[], Awaitable[None]] | None = None
    alive_handler: Callable[[], bool] | None = None
    instructions: str | None = None

    async def aclose(self) -> None:
        try:
            if self.close_handler is not None:
                await self.close_handler()
            else:
                await self.stack.aclose()
        except asyncio.CancelledError as exc:
            if not _is_transport_failure(exc):
                raise
            raise _sdk_error(exc) from exc
        except _expected_sdk_errors() as exc:
            raise _sdk_error(exc) from exc
        except BaseExceptionGroup as exc:
            if not _is_transport_failure(exc):
                raise
            raise _sdk_error(exc) from exc

    def is_alive(self) -> bool:
        return self.alive_handler is None or self.alive_handler()


@dataclass(frozen=True)
class _SdkOperation:
    method: str
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    result: asyncio.Future[Any]


class _OwnedSdkSession:
    """把所有 SDK 调用投递给创建 Client context 的 owner task。"""

    def __init__(
        self,
        owner: _SdkConnectionOwner,
        *,
        protocol_version: str,
        server_capabilities: Any,
    ) -> None:
        self._owner = owner
        self._protocol_version = protocol_version
        self._server_capabilities = server_capabilities

    @property
    def protocol_version(self) -> str:
        return self._protocol_version

    @property
    def server_capabilities(self) -> Any:
        return self._server_capabilities

    async def list_tools(self, *, cursor: str | None = None) -> ListToolsResult:
        return await self._owner.call("list_tools", cursor=cursor)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        return await self._owner.call("call_tool", name, arguments)


class _SdkConnectionOwner:
    """在单一 Task 内拥有真实 MCP SDK Client 及其传输资源。"""

    def __init__(
        self,
        record: McpServerRecord,
        secrets: Mapping[str, str],
        *,
        task_root: Path | None = None,
        auth=None,
    ) -> None:
        self._auth = auth
        self._record = record
        self._secrets = secrets
        self._task_root = task_root
        self._queue: asyncio.Queue[_SdkOperation | None] = asyncio.Queue()
        self._ready: asyncio.Future[ManagedMcpConnection] = (
            asyncio.get_running_loop().create_future()
        )
        self._task = asyncio.create_task(
            self._run(),
            name=f"mcp-owner:{record.id}",
        )
        self._closing = False
        self._http_status: int | None = None

    async def _observe_response(self, response) -> None:
        # SDK 会将非 JSON-RPC 错误折叠为通用消息。只观察当前请求的状态，不读取响应内容。
        if response.request.method == "POST":
            self._http_status = response.status_code if 400 <= response.status_code <= 599 else None

    def _failure(self, exc: BaseException) -> McpSdkError:
        error = _sdk_error(exc)
        error.http_status = self._http_status
        return error

    async def start(self) -> ManagedMcpConnection:
        try:
            return await asyncio.shield(self._ready)
        except BaseException as start_error:
            if not self._ready.done():
                self._ready.cancel()
            if not self._task.done():
                self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            except BaseException as owner_error:
                if owner_error is not start_error:
                    raise BaseExceptionGroup(
                        "MCP owner 启动失败且清理又失败",
                        [start_error, owner_error],
                    ) from owner_error
            raise

    async def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        if not self.is_alive():
            raise ConnectionError(f"{_OWNER_STOPPED_PREFIX} {self._record.id}")
        result = asyncio.get_running_loop().create_future()
        self._queue.put_nowait(
            _SdkOperation(
                method=method,
                args=args,
                kwargs=kwargs,
                result=result,
            )
        )
        try:
            return await asyncio.shield(result)
        except asyncio.CancelledError as exc:
            # SDK 的任务组断线时会取消连接任务。只有调用方能判断自己是否也被取消。
            if not _task_is_cancelling():
                raise self._failure(exc) from exc
            result.cancel()
            self._closing = True
            self._task.cancel()
            raise

    async def close(self) -> None:
        if not self._task.done() and not self._closing:
            self._closing = True
            self._queue.put_nowait(None)
        try:
            await asyncio.shield(self._task)
        except asyncio.CancelledError:
            if not self._task.cancelled():
                raise

    def is_alive(self) -> bool:
        return not self._closing and not self._task.done()

    async def _run(self) -> None:
        stack = AsyncExitStack()
        await stack.__aenter__()
        current: _SdkOperation | None = None
        run_error: BaseException | None = None
        try:
            try:
                facade = await self._open_facade(stack)
            except asyncio.CancelledError as exc:
                if not _is_transport_failure(exc):
                    raise
                raise self._failure(exc) from exc
            except _expected_sdk_errors() as exc:
                raise self._failure(exc) from exc
            except BaseExceptionGroup as exc:
                if not _is_transport_failure(exc):
                    raise
                raise self._failure(exc) from exc
            connection = ManagedMcpConnection(
                session=_OwnedSdkSession(
                    self,
                    protocol_version=facade.protocol_version,
                    server_capabilities=facade.server_capabilities,
                ),
                stack=None,
                record=self._record,
                negotiated_version=facade.protocol_version,
                instructions=facade.instructions,
                close_handler=self.close,
                alive_handler=self.is_alive,
            )
            self._ready.set_result(connection)

            while True:
                current = await self._queue.get()
                if current is None:
                    break
                self._http_status = None
                operation = getattr(facade, current.method)
                try:
                    value = await operation(*current.args, **current.kwargs)
                except asyncio.CancelledError as exc:
                    if _is_transport_failure(exc):
                        if not current.result.done():
                            error = self._failure(exc)
                            error.__cause__ = exc
                            current.result.set_exception(error)
                    else:
                        if not current.result.done():
                            current.result.set_exception(exc)
                        raise
                except _expected_sdk_errors() as exc:
                    if not current.result.done():
                        error = self._failure(exc)
                        error.__cause__ = exc
                        current.result.set_exception(error)
                except BaseExceptionGroup as exc:
                    if _is_transport_failure(exc):
                        if not current.result.done():
                            error = self._failure(exc)
                            error.__cause__ = exc
                            current.result.set_exception(error)
                    else:
                        if not current.result.done():
                            current.result.set_exception(exc)
                        raise
                except BaseException as exc:
                    if not current.result.done():
                        current.result.set_exception(exc)
                    raise
                else:
                    if not current.result.done():
                        current.result.set_result(value)
                finally:
                    current = None
        except BaseException as exc:
            run_error = exc
            if not self._ready.done():
                self._ready.set_exception(exc)
            if current is not None and not current.result.done():
                current.result.set_exception(exc)
            raise
        finally:
            self._closing = True
            self._fail_pending_operations()
            try:
                await stack.aclose()
            except BaseException as close_error:
                if run_error is not None and close_error is not run_error:
                    raise BaseExceptionGroup(
                        "MCP owner 运行失败且关闭失败", [run_error, close_error]
                    ) from close_error
                raise

    async def _open_facade(self, stack: AsyncExitStack) -> _SdkClientFacade:
        import httpx2
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.types import ListRootsResult, Root

        async def list_roots(_context):
            assert self._task_root is not None
            return ListRootsResult(roots=[Root(uri=self._task_root.as_uri())])

        read_timeout = self._record.transport_config.timeout_seconds
        if self._record.transport is TransportKind.STDIO:
            config = cast(StdioTransportConfig, self._record.transport_config)
            params = StdioServerParameters(
                command=config.command,
                args=list(config.args),
                env=dict(self._secrets) or None,
                cwd=config.cwd,
            )
            transport = stdio_client(params)
        else:
            config = cast(
                StreamableHttpTransportConfig,
                self._record.transport_config,
            )
            secrets = dict(self._secrets)
            query = secrets.pop(QUERY_SECRET_KEY, None)
            url = config.url + (f"?{query}" if query else "")
            http_client = await stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=secrets,
                    auth=self._auth,
                    event_hooks={"response": [self._observe_response]},
                    timeout=read_timeout,
                    follow_redirects=False,
                )
            )
            transport = streamable_http_client(
                url,
                http_client=http_client,
            )
        client = await stack.enter_async_context(
            Client(
                transport,
                mode="auto",
                read_timeout_seconds=read_timeout,
                list_roots_callback=None if self._task_root is None else list_roots,
            )
        )
        return _SdkClientFacade(client)

    def _fail_pending_operations(self) -> None:
        error = ConnectionError(f"{_OWNER_STOPPED_PREFIX} {self._record.id}")
        while not self._queue.empty():
            operation = self._queue.get_nowait()
            if operation is not None and not operation.result.done():
                operation.result.set_exception(error)


@dataclass
class _CacheEntry:
    connection: ManagedMcpConnection
    revision: int


class McpClientManager:
    """按 (server_id, revision) 懒创建并缓存 MCP Client。"""

    def __init__(
        self,
        secret_store: McpSecretStore,
        *,
        runtime_root: Path,
        session_factory: SessionFactory | None = None,
        list_cache_ttl_seconds: float = 30.0,
        task_root: Path | None = None,
    ) -> None:
        self._secret_store = secret_store
        self._runtime_root = runtime_root.resolve()
        self._task_root = None if task_root is None else task_root.resolve()
        self._session_factory = session_factory
        self._list_cache_ttl_seconds = list_cache_ttl_seconds
        self._connections: dict[str, _CacheEntry] = {}
        self._generations: dict[str, int] = {}
        self._runtime: dict[str, McpServerRuntimeState] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def __aenter__(self) -> McpClientManager:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    def runtime_state(self, server_id: str) -> McpServerRuntimeState:
        return self._runtime.setdefault(server_id, McpServerRuntimeState())

    def sanitized_error(
        self,
        record: McpServerRecord,
        exc: BaseException,
    ) -> str:
        return sanitize_error_summary(
            str(exc) or exc.__class__.__name__,
            secret_values=self.secret_values(record),
        )

    def transport_failure_summary(
        self,
        record: McpServerRecord,
        exc: BaseException,
    ) -> str:
        return sanitize_error_summary(
            _transport_failure_text(record.display_name, exc),
            secret_values=self.secret_values(record),
        )

    def secret_values(self, record: McpServerRecord) -> tuple[str, ...]:
        fields = self._secret_store.resolve_many(record.credential_refs)
        values = list(fields.values())
        if isinstance(record.transport_config, StreamableHttpTransportConfig):
            # Servers can echo a single decoded value instead of the whole header or URL.
            for key, value in fields.items():
                if key.lower() == "authorization" and value[:7].lower() == "bearer ":
                    values.append(value[7:])
                elif key == QUERY_SECRET_KEY:
                    for pair in value.split("&"):
                        part = pair.partition("=")[2]
                        if part:
                            values.extend((part, unquote_plus(part)))
        return tuple(values)

    async def invalidate(self, server_id: str) -> None:
        async with self._lock:
            self._generations[server_id] = (
                self._generations.get(server_id, 0) + 1
            )
            entry = self._connections.pop(server_id, None)
        if entry is not None:
            await self._close_connection(entry.connection)

    async def _close_connection(self, connection: ManagedMcpConnection) -> None:
        try:
            await connection.aclose()
        except McpSdkError as exc:
            self.runtime_state(connection.record.id).mark_unavailable(
                self.transport_failure_summary(connection.record, exc)
            )
            logging.getLogger(__name__).warning(
                "MCP 连接已回收，远端关闭失败 [%s]: %s",
                connection.record.id,
                self.sanitized_error(connection.record, exc),
            )

    async def aclose(self) -> None:
        self._closed = True
        async with self._lock:
            entries = list(self._connections.values())
            self._connections.clear()
        errors: list[BaseException] = []
        for entry in entries:
            try:
                await self._close_connection(entry.connection)
            except BaseException as exc:
                errors.append(exc)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("关闭 MCP 连接时发生多个错误", errors)

    async def probe_tools(
        self,
        record: McpServerRecord,
        *, interactive: bool = False,
    ) -> tuple[Tool, ...]:
        connection = await self._ensure_connection(record, force_refresh=True, interactive=interactive)
        try:
            tools, _ = await self._paginate_tools(connection.session)
            return tools
        finally:
            await self._release_connection(connection)
            if not record.enabled:
                await self.invalidate(record.id)

    async def discover(self, record: McpServerRecord) -> tuple[tuple[Tool, ...], str | None]:
        """从同一条连接取得工具清单和服务说明，连接释放后不再查询。"""
        connection = await self._ensure_connection(record)
        try:
            now = asyncio.get_running_loop().time()
            if (
                connection.tools_cache is not None
                and connection.tools_cache_expires_at is not None
                and connection.tools_cache_expires_at > now
            ):
                return connection.tools_cache, connection.instructions
            tools, ttl_seconds = await self._paginate_tools(connection.session)
            connection.tools_cache = tools
            connection.tools_cache_expires_at = now + ttl_seconds
            return tools, connection.instructions
        finally:
            await self._release_connection(connection)

    async def call_tool(
        self,
        record: McpServerRecord,
        tool_name: str,
        arguments: dict[str, Any] | None,
    ) -> CallToolResult | InputRequiredResult:
        try:
            connection = await self._ensure_connection(record)
        except (McpClientError, *_expected_sdk_errors()) as exc:
            raise McpToolNotStartedError(str(exc)) from exc
        try:
            return await connection.session.call_tool(tool_name, arguments)
        finally:
            await self._release_connection(connection)

    async def _ensure_connection(
        self,
        record: McpServerRecord,
        *,
        force_refresh: bool = False,
        interactive: bool = False,
    ) -> ManagedMcpConnection:
        if self._closed:
            raise RuntimeError("McpClientManager 已关闭")
        if not record.enabled and not force_refresh:
            raise PermissionError(f"MCP Server 未启用: {record.id}")

        async with self._lock:
            entry = self._connections.get(record.id)
            if (
                not force_refresh
                and entry is not None
                and entry.revision == record.revision
                and entry.connection.is_alive()
            ):
                return entry.connection
            generation = self._generations.get(record.id, 0)
            old = self._connections.pop(record.id, None)

        if old is not None:
            await self._close_connection(old.connection)

        state = self.runtime_state(record.id)
        connection: ManagedMcpConnection | None = None
        try:
            secrets = self._secret_store.resolve_many(record.credential_refs)
            if self._session_factory is None:
                connection = await self._open_sdk_connection(record, secrets, interactive=interactive)
            else:
                connection = await self._session_factory(record, secrets)
            capabilities = connection.session.server_capabilities
            capability_payload = (
                capabilities.model_dump(mode="json", exclude_none=True)
                if capabilities is not None and hasattr(capabilities, "model_dump")
                else {}
            )
            negotiated = connection.session.protocol_version
            connection.negotiated_version = negotiated
            connection.capabilities = capability_payload
            connection.record = record
            state.mark_available(
                negotiated_version=negotiated,
                capabilities=capability_payload,
            )
        except asyncio.CancelledError:
            if connection is not None:
                if connection.cacheable:
                    await _finish_cleanup(self._close_connection(connection))
                else:
                    await self._close_connection(connection)
            raise
        except (OSError, McpClientError) as exc:
            if connection is not None:
                await self._close_connection(connection)
            state.mark_unavailable(self.transport_failure_summary(record, exc))
            raise
        except BaseException:
            if connection is not None:
                await self._close_connection(connection)
            raise

        if not connection.cacheable:
            try:
                async with self._lock:
                    if (
                        self._closed
                        or self._generations.get(record.id, 0) != generation
                    ):
                        raise McpConnectionInvalidatedError(
                            "MCP connection invalidated while opening: "
                            f"{record.id}"
                        )
            except BaseException:
                await self._close_connection(connection)
                raise
            return connection

        try:
            async with self._lock:
                if (
                    self._closed
                    or self._generations.get(record.id, 0) != generation
                ):
                    raise McpConnectionInvalidatedError(
                        f"MCP connection invalidated while opening: {record.id}"
                    )
                current = self._connections.get(record.id)
                if current is not None and current.revision == record.revision:
                    await self._close_connection(connection)
                    return current.connection
                stale = current
                self._connections[record.id] = _CacheEntry(
                    connection=connection,
                    revision=record.revision,
                )
        except BaseException:
            await _finish_cleanup(self._close_connection(connection))
            raise
        if stale is not None:
            await self._close_connection(stale.connection)
        return connection

    async def _release_connection(
        self,
        connection: ManagedMcpConnection,
    ) -> None:
        if not connection.cacheable:
            await self._close_connection(connection)

    async def _paginate_tools(
        self,
        session: McpSession,
    ) -> tuple[tuple[Tool, ...], float]:
        tools: list[Tool] = []
        cursor: str | None = None
        ttl_values: list[float] = []
        while True:
            page = await session.list_tools(cursor=cursor)
            tools.extend(page.tools)
            if page.ttl_ms is not None:
                ttl_values.append(max(0.0, page.ttl_ms / 1000))
            cursor = page.next_cursor
            if not cursor:
                break
        ttl_seconds = (
            min(ttl_values)
            if ttl_values
            else self._list_cache_ttl_seconds
        )
        return tuple(tools), ttl_seconds

    async def _open_sdk_connection(
        self,
        record: McpServerRecord,
        secrets: Mapping[str, str],
        *, interactive: bool = False,
    ) -> ManagedMcpConnection:
        auth = None
        if record.transport is TransportKind.STDIO:
            config = cast(StdioTransportConfig, record.transport_config)
            cwd = config.cwd
            if cwd is None:
                default_cwd = self._runtime_root / record.id
                default_cwd.mkdir(parents=True, exist_ok=True)
                cwd = str(default_cwd)
            record = replace(
                record,
                transport_config=StdioTransportConfig(
                    command=config.command,
                    args=config.args,
                    cwd=cwd,
                    env_refs=config.env_refs,
                    timeout_seconds=config.timeout_seconds,
                ),
            )
        elif not secrets:
            from konden.mcp.oauth import McpAuth

            auth = McpAuth(self._secret_store.oauth_session(record), interactive)
        try:
            return await _SdkConnectionOwner(record, secrets, task_root=self._task_root, auth=auth).start()
        except BaseExceptionGroup as exc:
            if not _is_transport_failure(exc):
                raise
            raise _sdk_error(exc) from exc
