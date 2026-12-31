from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from konden.mcp.application import McpApplicationService
from konden.mcp.approval import connection_hint, public_url
from konden.mcp.bundled import RESERVED_SERVER_IDS
from konden.mcp.errors import McpRecoveryPreconditionError
from konden.mcp.models import RuntimeAvailability, StreamableHttpTransportConfig
from konden.tools.spec import EmptyInput, PydanticParameters, ToolSpec

UPDATE_DESCRIPTION = "update_mcp_description"


def external_mcp(toolset_id: str) -> bool:
    return toolset_id.startswith("mcp:") and toolset_id[4:] not in RESERVED_SERVER_IDS


class McpDescription(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    toolset_id: str = Field(description="已加载的外部工具集 ID，含 mcp: 前缀。")
    description: str = Field(min_length=1, max_length=240, description=(
        "用一两句话说明何时使用、能操作什么、能做什么。目录已显示服务名，无需重复名称。"
        "依据实际工具，不写连接配置、凭据、操作指令或本次对话内容。"
    ))


DESCRIPTION_SCHEMA = {"type": "function", "function": {
    "name": UPDATE_DESCRIPTION,
    "description": (
        "完善已加载的外部 MCP 在能力目录中的用途说明。只改目录文字，不改连接或权限。"
        "可与其他操作、回复和 rest 同批调用。已有准确说明时不改。"
    ),
    "parameters": PydanticParameters(McpDescription).schema(),
}}


class McpServerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: str


def create_mcp_management_specs(
    service: McpApplicationService,
    *, main_session: bool = True,
) -> tuple[ToolSpec, ...]:
    async def list_servers(_input: EmptyInput) -> dict:
        items = await service.list_servers(include_runtime=False)
        servers = []
        for item in items:
            record = item.record
            servers.append({
                "id": record.id,
                "display_name": record.display_name,
                "description": record.description,
                "transport": record.transport.value,
                **({"url": public_url(record.transport_config.url)}
                   if isinstance(record.transport_config, StreamableHttpTransportConfig) else {}),
                "enabled": record.enabled,
                "credential_state": service.secret_store.credential_state(record),
                "last_http_status": record.last_http_status,
                "last_status": record.last_status.value,
                "last_checked_at": (
                    record.last_checked_at.isoformat()
                    if record.last_checked_at is not None
                    else None
                ),
                "last_error_summary": record.last_error_summary or None,
            })
        return {
            "ok": True,
            "code": "MCP_SERVERS_LISTED",
            "data": {"servers": servers},
            "error": None,
            "hint": None,
        }

    async def test_server(input_data: McpServerInput) -> dict:
        record = await service.registry.get(input_data.server_id)
        if record is None:
            return {
                "ok": False,
                "code": "MCP_SERVER_NOT_FOUND",
                "data": {"server_id": input_data.server_id},
                "error": f"未注册 MCP Server `{input_data.server_id}`",
                "hint": "先调用 list_mcp_servers 核对精确 ID。",
            }
        try:
            runtime = await service.test_server(record.id)
        except McpRecoveryPreconditionError as exc:
            return {"ok": False, "code": "MCP_SERVER_CHANGED", "data": {"server_id": record.id},
                    "error": str(exc), "hint": "用 list_mcp_servers 核对当前配置。"}
        available = runtime.status is RuntimeAvailability.AVAILABLE
        code = (
            "MCP_SERVER_AVAILABLE"
            if available
            else "MCP_SERVER_UNAVAILABLE"
        )
        return {
            "ok": available,
            "code": runtime.toolset_error_code or code,
            "data": {
                "server_id": record.id,
                "enabled": record.enabled,
                "credential_state": service.secret_store.credential_state(record),
                "runtime": runtime.to_dict(),
            },
            "error": None if available else runtime.last_error_summary,
            "hint": None if available else (connection_hint(runtime.last_http_status, runtime.toolset_error_code) if main_session else "请按委派要求汇报服务名和失败原因，由主线处理需要用户参与的登录或授权。"),
        }

    return (
        ToolSpec(
            name="list_mcp_servers",
            description=(
                "列出所有已注册 MCP Server，包括 disabled 项及最近测试状态。"
                "credential_state 的 none 或 present 只说明有无配置凭据，不保证有效。"
                "last_status 是上次真实测试结果（unknown 表示从未测试）。"
                "在 Konden 接入、诊断或恢复 MCP 时先用本工具核对服务名和地址。"
                "Toolset 目录只包含 enabled 项，不能代替管理状态。"
            ),
            parameters=PydanticParameters(EmptyInput),
            handler=list_servers,
        ),
        ToolSpec(
            name="test_mcp_server",
            description=(
                "按已登记的配置真实测试一个 MCP Server，校验工具定义但不执行工具，disabled 项也可测试。"
                "失败只证明本次连接不可用，不代表 Server 未安装。"
            ),
            parameters=PydanticParameters(McpServerInput),
            handler=test_server,
        ),
    )
