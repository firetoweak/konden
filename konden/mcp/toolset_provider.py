from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import anyio

from konden.mcp.adapter import (
    adapt_call_result,
    adapt_transport_error,
    build_output_validator,
    build_parameters,
    encode_tool_name,
    ensure_unique_encoded_names,
    input_required_unsupported,
    parse_toolset_id,
)
from konden.mcp.bundled import IMAGE_SERVER_ID, RESERVED_SERVER_IDS, SEARCH_SERVER_IDS
from konden.mcp.client_manager import (
    McpClientError,
    McpClientManager,
    McpToolNotStartedError,
)
from konden.mcp.models import McpServerRecord
from konden.mcp.registry import McpRegistry
from konden.mcp.toolsets import (
    ToolsetDescriptor,
    ToolsetLoadError,
)
from konden.tools.spec import ToolSpec

if TYPE_CHECKING:
    from mcp.types import Tool


@dataclass(frozen=True, slots=True)
class McpDiscoveredTool:
    spec: ToolSpec
    provider_data: Mapping[str, object]


class McpToolsetProvider:
    """目录合并随应用提供的能力、可选扩展与用户登记；加载或调用时才连接。"""

    def __init__(
        self,
        registry: McpRegistry,
        client_manager: McpClientManager,
        *,
        resolve: Callable[[McpServerRecord], McpServerRecord | None] = lambda record: record,
        bundled_servers: Callable[[], tuple[McpServerRecord, ...]] = tuple,
    ) -> None:
        self._registry = registry
        self._client_manager = client_manager
        self._resolve = resolve
        self._bundled_servers = bundled_servers

    def descriptors(self, *, read_only_only: bool = False) -> tuple[ToolsetDescriptor, ...]:
        records = tuple(
            active for record in (*self._bundled_servers(), *self._registry.snapshot())
            if record.enabled and (not read_only_only or record.read_only)
            and (active := self._resolve(record)) is not None
        )
        descriptors: list[ToolsetDescriptor] = []
        for record in records:
            description = f"{record.display_name}: {record.description}".rstrip(": ")
            descriptors.append(
                ToolsetDescriptor(
                    id=record.toolset_id,
                    description=description,
                    revision=record.revision,
                )
            )
        return tuple(sorted(descriptors, key=lambda item: item.id))

    async def _record(self, server_id: str) -> McpServerRecord | None:
        for record in self._bundled_servers():
            if record.id == server_id:
                return record
        record = await self._registry.get(server_id)
        return self._resolve(record) if record else None

    def _connection_hint(self, server_id: str) -> str:
        if server_id == IMAGE_SERVER_ID:
            return "图片生成暂不可用；请报告错误详情，并在模型配置的“图片生成”页检查启用状态、所选模型与 OpenAI 连接。"
        if server_id in SEARCH_SERVER_IDS:
            return "网络搜索暂不可用，可用浏览器查证来源。"
        if server_id in RESERVED_SERVER_IDS:
            return "工具连接失败；请报告错误详情。环境未准备好时，请用户在本应用的源码目录重新运行 scripts/setup.ps1（Windows）或 scripts/setup.sh（Linux/macOS）。"
        return "不要原样重试；可 load_management_tools 加载 mcp 后用 test_mcp_server 诊断。"

    async def tool_specs(self, toolset_id: str) -> tuple[ToolSpec, ...]:
        tools, _ = await self.discover_tools(toolset_id)
        return tuple(item.spec for item in tools)

    async def discover_tools(
        self,
        toolset_id: str,
    ) -> tuple[tuple[McpDiscoveredTool, ...], str | None]:
        server_id = parse_toolset_id(toolset_id)
        record = await self._record(server_id)
        if record is None or not record.enabled:
            raise ToolsetLoadError(
                "TOOLSET_NOT_FOUND",
                f"Toolset {toolset_id} not found",
                hint="请从可选 Toolset 目录中选择有效 ID。",
                data={"toolset_id": toolset_id},
            )
        try:
            tools, instructions = await self._client_manager.discover(record)
        except asyncio.CancelledError:
            raise
        except (
            TimeoutError,
            OSError,
            McpClientError,
            anyio.EndOfStream,
            anyio.BrokenResourceError,
            anyio.ClosedResourceError,
        ) as exc:
            summary = self._client_manager.transport_failure_summary(record, exc)
            self._client_manager.runtime_state(server_id).mark_unavailable(summary)
            await self._client_manager.invalidate(server_id)
            raise ToolsetLoadError(
                "MCP_TRANSPORT_ERROR",
                summary,
                hint=self._connection_hint(server_id),
                data={"server_id": server_id},
            ) from exc

        return self.bind_tools(record, tools), instructions

    def bind_tools(
        self, record: McpServerRecord, tools: tuple[Tool, ...],
    ) -> tuple[McpDiscoveredTool, ...]:
        """连接测试和实际加载使用同一份绑定规则，不调用远程工具。"""
        discovered: list[McpDiscoveredTool] = []
        for tool in tools:
            parameters = build_parameters(tool.name, tool.input_schema)
            encoded = encode_tool_name(record.id, tool.name)
            output_validator = build_output_validator(
                tool.name,
                tool.output_schema,
            )
            handler = self._make_handler(
                record_id=record.id,
                expected_revision=record.revision,
                tool_name=tool.name,
                output_validator=output_validator,
            )
            spec = ToolSpec(
                name=encoded,
                description=tool.description or tool.name,
                parameters=parameters,
                handler=handler,
            )
            discovered.append(
                McpDiscoveredTool(
                    spec,
                    {
                        "tool_name": tool.name,
                        "output_schema": (
                            None
                            if tool.output_schema is None
                            else dict(tool.output_schema)
                        ),
                    },
                )
            )
        specs = [item.spec for item in discovered]
        ensure_unique_encoded_names(specs)
        return tuple(discovered)

    def restore_spec(
        self,
        *,
        toolset_id: str,
        revision: int,
        name: str,
        description: str,
        parameters: Mapping[str, object],
        provider_data: Mapping[str, object],
    ) -> ToolSpec:
        if set(provider_data) != {"tool_name", "output_schema"}:
            raise ValueError("MCP tool provider_data 字段不匹配")
        tool_name = provider_data["tool_name"]
        output_schema = provider_data["output_schema"]
        if type(tool_name) is not str or not tool_name:
            raise ValueError("MCP tool_name 必须是非空字符串")
        if output_schema is not None and not isinstance(output_schema, Mapping):
            raise ValueError("MCP output_schema 必须是 object 或 null")
        server_id = parse_toolset_id(toolset_id)
        if encode_tool_name(server_id, tool_name) != name:
            raise ValueError("MCP 工具快照名称与绑定身份不一致")
        return ToolSpec(
            name=name,
            description=description,
            parameters=build_parameters(tool_name, parameters),
            handler=self._make_handler(
                record_id=server_id,
                expected_revision=revision,
                tool_name=tool_name,
                output_validator=build_output_validator(
                    tool_name,
                    output_schema,
                ),
            ),
        )

    def _make_handler(
        self,
        *,
        record_id: str,
        expected_revision: int,
        tool_name: str,
        output_validator: Any | None,
    ):
        async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
            record = await self._record(record_id)
            if record is None or not record.enabled:
                return {
                    "ok": False,
                    "code": "MCP_SERVER_DISABLED",
                    "data": {"server_id": record_id},
                    "error": f"MCP Server 不可用或已停用: {record_id}",
                    "hint": (self._connection_hint(record_id) if record_id == IMAGE_SERVER_ID else
                             "请在模型配置中检查网络搜索服务与供应商连接，或使用其他可用检索工具。"
                             if record_id in SEARCH_SERVER_IDS else
                             "可用 list_mcp_servers 核对登记。仅已登记的服务可用 propose_mcp_recovery 申请恢复。"),
                }
            if record.revision != expected_revision:
                return {
                    "ok": False,
                    "code": "MCP_SERVER_CHANGED",
                    "data": {"server_id": record_id},
                    "error": "该 MCP Server 配置已更新，之前加载的工具已失效",
                    "hint": "重新 load_toolset 后再调用。",
                }
            try:
                result = await self._client_manager.call_tool(
                    record,
                    tool_name,
                    arguments,
                )
            except asyncio.CancelledError:
                raise
            except (
                TimeoutError,
                OSError,
                McpClientError,
                anyio.EndOfStream,
                anyio.BrokenResourceError,
                anyio.ClosedResourceError,
            ) as exc:
                summary = self._client_manager.transport_failure_summary(record, exc)
                self._client_manager.runtime_state(record_id).mark_unavailable(
                    summary
                )
                await self._client_manager.invalidate(record_id)
                result = adapt_transport_error(
                    exc, error_summary=summary,
                    not_started=isinstance(exc, McpToolNotStartedError),
                )
                if record_id in RESERVED_SERVER_IDS:
                    result["hint"] += " " + self._connection_hint(record_id)
                return result
            from mcp.types import InputRequiredResult

            if isinstance(result, InputRequiredResult):
                return input_required_unsupported()

            return adapt_call_result(
                result,
                output_validator=output_validator,
                secret_values=self._client_manager.secret_values(record),
            )

        return handler
