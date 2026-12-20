from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import PurePath
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from konden.mcp.application import McpApplicationService
from konden.mcp.bundled import BUILTIN_SERVER_IDS
from konden.mcp.errors import McpInputError, McpRecoveryPreconditionError
from konden.mcp.models import (
    QUERY_SECRET_KEY,
    StreamableHttpTransportConfig,
    validate_server_id,
)
from konden.tools.control import ControlApprovalExecution, ControlApprovalProposal
from konden.tools.spec import PydanticParameters, ToolSpec

MCP_INSTALL_ACTION = "mcp.install"
MCP_RECOVER_ACTION = "mcp.recover"
MCP_UPDATE_ACTION = "mcp.update"
MCP_REMOVE_ACTION = "mcp.remove"
PROPOSE_MCP_INSTALL = "propose_mcp_install"
PROPOSE_MCP_RECOVERY = "propose_mcp_recovery"
PROPOSE_MCP_UPDATE = "propose_mcp_update"
PROPOSE_MCP_REMOVE = "propose_mcp_remove"
_TEST_FAILED_NEXT_STEP = (
    "按 data.runtime.last_error_summary 判断：配置有误用 propose_mcp_update，"
    "仅连接问题用 propose_mcp_recovery。"
)

_SHELL_EXECUTABLES = {
    "bash",
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "sh",
    "zsh",
}


class McpInstallProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: str = Field(description="1 到 64 个英文字母、数字、下划线或短横线，以字母或数字开头。")
    display_name: str = Field(min_length=1, pattern=r"\S")
    description: str = ""
    read_only: bool = Field(default=False, description="仅当该 Server 的所有工具都只读时设为 true。")
    transport: Literal["stdio", "streamable_http"]
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    cwd: str | None = Field(default=None, description="仅 stdio：Server 进程的工作目录；省略时使用该 Server 自己的默认目录。")
    url: str | None = Field(default=None, description="公开的 HTTP(S) 服务地址，不含用户信息、查询参数或片段。")
    timeout_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False,
                                  description="stdio 和 streamable_http：单次请求的超时秒数，默认 30 秒。超时后结果可能未知，重试前先核对。")
    source: Literal["user_input", "official_documentation", "registry"] = Field(
        description="配置信息的来源：user_input 为用户直接提供，official_documentation 为官方文档，registry 为 MCP 注册表。"
    )

    @model_validator(mode="after")
    def validate_transport(self) -> McpInstallProposalInput:
        validate_server_id(self.server_id)
        if self.server_id in BUILTIN_SERVER_IDS:
            raise ValueError("此 ID 属于产品内置能力，请为外部 MCP 选择其他 ID。")
        if self.transport == "stdio":
            if self.command is None or not self.command.strip():
                raise ValueError("stdio proposal 必须提供 command")
            if self.url is not None:
                raise ValueError("stdio proposal 不能提供 url")
            executable = PurePath(self.command).name.lower()
            if executable in _SHELL_EXECUTABLES:
                raise ValueError("MCP stdio 不接受 Shell 解释器作为 command")
            if "\n" in self.command or "\r" in self.command:
                raise ValueError("stdio command 不能包含换行")
            if any("\n" in arg or "\r" in arg for arg in self.args):
                raise ValueError("stdio args 不能包含换行")
        else:
            if self.url is None or not self.url.strip():
                raise ValueError("streamable_http proposal 必须提供 url")
            if self.command is not None or self.args or self.cwd is not None:
                raise ValueError(
                    "streamable_http proposal 不能提供 command/args/cwd"
                )
            StreamableHttpTransportConfig(url=self.url)
            if public_url(self.url) != self.url or "?" in self.url or "#" in self.url:
                raise ValueError("请提供不含凭据、查询参数或片段的 HTTP(S) 服务地址。")
        return self

    def transport_config(self) -> dict[str, Any]:
        if self.transport == "stdio":
            return {
                "command": self.command,
                "args": list(self.args),
                "cwd": self.cwd,
                "timeout_seconds": self.timeout_seconds,
            }
        return {"url": self.url, "timeout_seconds": self.timeout_seconds}

    def frozen_payload(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "display_name": self.display_name,
            "description": self.description,
            "read_only": self.read_only,
            "transport": self.transport,
            "transport_config": self.transport_config(),
            "source": self.source,
        }

    def approval_summary(self) -> str:
        lines = [
            f"准备安装 MCP Server `{self.server_id}`（{self.display_name}）",
            f"传输方式：{self.transport}",
            f"只读声明：{self.read_only}",
            f"来源：{self.source}",
        ]
        if self.transport == "stdio":
            lines.extend([
                f"可执行文件：{self.command}",
                "参数：" + json.dumps(self.args, ensure_ascii=False),
                f"工作目录：{self.cwd or '(未指定，使用该 Server 自己的默认目录)'}",
            ])
        else:
            lines.append(f"URL：{self.url}")
        lines.append(f"超时：{self.timeout_seconds}s")
        return "\n".join(lines)


CONFIGURATION_TOOLS = frozenset({PROPOSE_MCP_INSTALL, PROPOSE_MCP_UPDATE})
CREDENTIAL_GUIDANCE = (
    "只提供公开配置。不要索取或传入密钥、环境变量、请求头或带查询参数的网址。"
    "需要鉴权时，请用户在审批卡中填写，勿在聊天中发送。"
)


def public_url(url: str) -> str:
    """Redact legacy addresses, including user info and query strings."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return "***"
    except ValueError:
        return "***"
    if not (parsed.username is not None or parsed.query or parsed.fragment):
        return url
    return f"{parsed.scheme}://{parsed.netloc.rsplit('@', 1)[-1]}{parsed.path}"


def public_configuration(arguments):
    """The same boundary applies to new proposals and replay of previous calls."""
    result = {
        key: value for key, value in arguments.items()
        if key in McpInstallProposalInput.model_fields
        and (not isinstance(value, (dict, list))
             or (key == "args" and isinstance(value, list) and all(isinstance(v, str) for v in value)))
    }
    if isinstance(result.get("url"), str):
        result["url"] = public_url(result["url"])
    return result


def with_user_credentials(payload, credentials):
    """Merge only human-entered connection fields into an ephemeral execution copy."""
    config = dict(payload["transport_config"])
    stdio = payload["transport"] == "stdio"
    field = "env" if stdio else "headers"
    allowed = {"env"} if stdio else {"headers", "bearer", "query"}
    if not isinstance(credentials, dict) or not credentials or credentials.keys() - allowed:
        raise McpInputError("凭据字段与连接方式不符。")
    # Replace any inline credentials in outstanding proposals from older versions.
    if not stdio:
        config["url"] = public_url(config["url"])
        config.pop("bearer", None)
    config.pop(field, None)
    if field in credentials:
        fields = credentials[field]
        if not isinstance(fields, dict) or not fields:
            raise McpInputError("请填写凭据名称和值。")
        keys = set()
        for key, value in fields.items():
            if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", key) or key.casefold() in keys
                    or key == QUERY_SECRET_KEY or not isinstance(value, str)
                    or not value or any(c in value for c in "\r\n\0")):
                raise McpInputError("请核对凭据名称和值，名称不可重复，值不可为空或含换行。")
            keys.add(key.casefold())
        config[field] = fields
    if "bearer" in credentials:
        token = credentials["bearer"]
        if (not isinstance(token, str) or not token or any(c.isspace() or c == "\0" for c in token)
                or any(k.lower() == "authorization" for k in config.get("headers", {}))):
            raise McpInputError("请核对 Bearer 令牌，不要同时填写 Authorization 请求头。")
        config["bearer"] = token
    if "query" in credentials:
        query = credentials["query"]
        if not isinstance(query, str) or not query or any(c in query for c in "?#\r\n\0"):
            raise McpInputError("请填写编码后的查询参数，省略开头的问号。")
        config["url"] += "?" + query
    return {**payload, "transport_config": config}


def create_mcp_install_proposal_spec(
    service: McpApplicationService,
) -> ToolSpec:
    async def propose(
        input_data: McpInstallProposalInput,
    ) -> ControlApprovalProposal | dict[str, Any]:
        existing = await service.registry.get(input_data.server_id)
        if existing is not None:
            return {
                "ok": False,
                "code": "MCP_SERVER_ALREADY_REGISTERED",
                "data": {
                    "server_id": existing.id,
                    "enabled": existing.enabled,
                },
                "error": f"MCP Server 已注册: {existing.id}",
                "hint": "用 test_mcp_server 诊断；需要改配置用 propose_mcp_update。",
            }
        return ControlApprovalProposal(
            action=MCP_INSTALL_ACTION,
            payload=input_data.frozen_payload(),
            summary=input_data.approval_summary(),
            risk=(
                "批准后会保存配置并启动该外部 MCP Server。"
            ),
        )

    return ToolSpec(
        name=PROPOSE_MCP_INSTALL,
        description=(
            "提交 MCP 服务安装提案。stdio 填 command、args 和可选的 cwd，streamable_http 填 url。"
            "先核实包名和地址，等待用户批准后才会安装并测试连接。" + CREDENTIAL_GUIDANCE
        ),
        parameters=PydanticParameters(McpInstallProposalInput),
        handler=propose,
        control_boundary=True,
    )


class McpInstallApprovalHandler:
    action = MCP_INSTALL_ACTION

    def __init__(self, service: McpApplicationService) -> None:
        self._service = service

    async def execute(
        self,
        payload: Mapping[str, Any],
    ) -> ControlApprovalExecution:
        data = _approval_payload(
            payload,
            {
                "server_id",
                "display_name",
                "description",
                "read_only",
                "transport",
                "transport_config",
                "source",
            },
        )
        try:
            record = await self._service.upsert_server(
                server_id=data["server_id"],
                display_name=data["display_name"],
                description=data["description"],
                transport=data["transport"],
                transport_config=data["transport_config"],
                enabled=False,
                read_only=data["read_only"],
                require_new=True,
            )
        except McpRecoveryPreconditionError as exc:
            return ControlApprovalExecution(False, f"未执行：{exc}。用 list_mcp_servers 核对登记。")
        activation = await self._service.test_and_enable(
            record.id,
            expected_revision=record.revision,
        )
        runtime = activation.runtime
        if not activation.succeeded:
            return ControlApprovalExecution(
                succeeded=False,
                message=(
                    f"MCP Server `{record.id}` 已注册但连接测试失败，"
                    "配置保持 disabled。"
                    f"{_TEST_FAILED_NEXT_STEP}"
                ),
                data={
                    "server_id": record.id,
                    "enabled": False,
                    "runtime": runtime.to_dict(),
                },
            )
        enabled = activation.record
        return ControlApprovalExecution(
            succeeded=True,
            message=(
                f"MCP Server `{enabled.id}` 已安装并启用；"
                f"需要时 load_toolset 加载 `{enabled.toolset_id}`。"
            ),
            data={
                "server_id": enabled.id,
                "enabled": True,
                "runtime": runtime.to_dict(),
            },
        )


def create_mcp_update_proposal_spec(
    service: McpApplicationService,
) -> ToolSpec:
    async def propose(
        input_data: McpInstallProposalInput,
    ) -> ControlApprovalProposal | dict[str, Any]:
        existing = await service.registry.get(input_data.server_id)
        if existing is None:
            return {
                "ok": False,
                "code": "MCP_SERVER_NOT_FOUND",
                "data": {"server_id": input_data.server_id},
                "error": f"MCP Server 未注册: {input_data.server_id}",
                "hint": "新增 Server 应走 propose_mcp_install。",
            }
        return ControlApprovalProposal(
            action=MCP_UPDATE_ACTION,
            payload={
                **input_data.frozen_payload(),
                "expected_revision": existing.revision,
            },
            summary=(
                f"准备更新 MCP Server `{existing.id}`\n"
                f"{input_data.approval_summary()}"
            ),
            risk=(
                "批准后将替换配置并连接测试。目标不变且留空时沿用原凭据。"
                "若变更了启动命令、参数、目录或网址，原有凭据不会转用，请重新填写全部所需凭据。"
                "测试失败时新配置保持 disabled。"
            ),
        )

    return ToolSpec(
        name=PROPOSE_MCP_UPDATE,
        description=(
            "在诊断证明已登记 MCP Server 的配置需要变化时，"
            "提交新配置的更新审批。"
            "仅需重连时用 propose_mcp_recovery。" + CREDENTIAL_GUIDANCE
        ),
        parameters=PydanticParameters(McpInstallProposalInput),
        handler=propose,
        control_boundary=True,
    )


class McpUpdateApprovalHandler:
    action = MCP_UPDATE_ACTION

    def __init__(self, service: McpApplicationService) -> None:
        self._service = service

    async def execute(
        self,
        payload: Mapping[str, Any],
    ) -> ControlApprovalExecution:
        data = _approval_payload(payload, {
            "server_id",
            "display_name",
            "description",
            "read_only",
            "transport",
            "transport_config",
            "source",
            "expected_revision",
        })
        try:
            record = await self._service.update_server(
                server_id=data["server_id"],
                expected_revision=data["expected_revision"],
                display_name=data["display_name"],
                description=data["description"],
                transport=data["transport"],
                transport_config=data["transport_config"],
                read_only=data["read_only"],
            )
        except McpRecoveryPreconditionError as exc:
            return ControlApprovalExecution(
                False,
                f"未执行：{exc}；用 list_mcp_servers 核对后重新提交。",
            )
        activation = await self._service.test_and_enable(
            record.id,
            expected_revision=record.revision,
        )
        return ControlApprovalExecution(
            activation.succeeded,
            (
                f"MCP Server `{record.id}` 已更新并启用。"
                if activation.succeeded
                else (
                    f"MCP Server `{record.id}` 已更新，但连接测试失败，保持 disabled。"
                    f"{_TEST_FAILED_NEXT_STEP}"
                )
            ),
            {
                "server_id": record.id,
                "enabled": activation.record.enabled,
                "runtime": activation.runtime.to_dict(),
            },
        )


class McpRecoveryProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: str


def create_mcp_recovery_proposal_spec(
    service: McpApplicationService,
) -> ToolSpec:
    async def propose(
        input_data: McpRecoveryProposalInput,
    ) -> ControlApprovalProposal | dict[str, Any]:
        record = await service.registry.get(input_data.server_id)
        if record is None:
            return {
                "ok": False,
                "code": "MCP_SERVER_NOT_FOUND",
                "data": {"server_id": input_data.server_id},
                "error": f"未注册 MCP Server `{input_data.server_id}`",
                "hint": "先调用 list_mcp_servers 核对状态；确需新增时用 propose_mcp_install。",
            }
        return ControlApprovalProposal(
            action=MCP_RECOVER_ACTION,
            payload={
                "server_id": record.id,
                "expected_revision": record.revision,
            },
            summary=(
                f"准备恢复 MCP Server `{record.id}`（{record.display_name}）\n"
                f"登记状态：{'enabled' if record.enabled else 'disabled'}"
            ),
            risk=(
                "批准后会按已登记的配置启动该外部 MCP Server 进行测试；"
                "测试成功后持久启用。"
            ),
        )

    return ToolSpec(
        name=PROPOSE_MCP_RECOVERY,
        description=(
            "用已登记配置重新连接测试 MCP Server，成功后启用；"
            "配置本身有误时改用 propose_mcp_update。"
        ),
        parameters=PydanticParameters(McpRecoveryProposalInput),
        handler=propose,
        control_boundary=True,
    )


class McpRecoveryApprovalHandler:
    action = MCP_RECOVER_ACTION

    def __init__(self, service: McpApplicationService) -> None:
        self._service = service

    async def execute(
        self,
        payload: Mapping[str, Any],
    ) -> ControlApprovalExecution:
        data = _approval_payload(
            payload,
            {"server_id", "expected_revision"},
        )
        server_id = data["server_id"]
        expected_revision = data["expected_revision"]
        if type(server_id) is not str or type(expected_revision) is not int:
            raise McpInputError("MCP recovery approval payload 类型无效")
        try:
            activation = await self._service.test_and_enable(
                server_id,
                expected_revision=expected_revision,
            )
        except McpRecoveryPreconditionError as exc:
            return ControlApprovalExecution(
                succeeded=False,
                message=f"未执行：{exc}；用 list_mcp_servers 核对后重新提交。",
                data={"server_id": server_id, "enabled": False},
            )
        runtime = activation.runtime
        if not activation.succeeded:
            return ControlApprovalExecution(
                succeeded=False,
                message=(
                    f"MCP Server `{server_id}` 连接测试失败，"
                    "配置保持 disabled。"
                    f"{_TEST_FAILED_NEXT_STEP}"
                ),
                data={
                    "server_id": server_id,
                    "enabled": False,
                    "runtime": runtime.to_dict(),
                },
            )
        return ControlApprovalExecution(
            succeeded=True,
            message=(
                f"MCP Server `{server_id}` 已恢复并启用；"
                f"需要时 load_toolset 加载 `{activation.record.toolset_id}`。"
            ),
            data={
                "server_id": server_id,
                "enabled": True,
                "runtime": runtime.to_dict(),
            },
        )


class McpRemoveProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: str


def create_mcp_remove_proposal_spec(
    service: McpApplicationService,
) -> ToolSpec:
    async def propose(
        input_data: McpRemoveProposalInput,
    ) -> ControlApprovalProposal | dict[str, Any]:
        record = await service.registry.get(input_data.server_id)
        if record is None:
            return {
                "ok": False,
                "code": "MCP_SERVER_NOT_FOUND",
                "data": {"server_id": input_data.server_id},
                "error": f"未注册 MCP Server `{input_data.server_id}`",
                "hint": "先调用 list_mcp_servers 核对精确 ID。",
            }
        return ControlApprovalProposal(
            action=MCP_REMOVE_ACTION,
            payload={
                "server_id": record.id,
                "expected_revision": record.revision,
            },
            summary=(
                f"准备删除 MCP Server `{record.id}`（{record.display_name}）\n"
                f"登记状态：{'enabled' if record.enabled else 'disabled'}"
            ),
            risk=(
                "批准后将移除该 MCP Server 的登记与本地 Secret；"
                "此后能力目录中不再出现该 Server。"
            ),
        )

    return ToolSpec(
        name=PROPOSE_MCP_REMOVE,
        description=(
            "移除一个已登记 MCP Server 的登记与本地 Secret。"
            "应先用 list_mcp_servers 核对精确 ID。"
        ),
        parameters=PydanticParameters(McpRemoveProposalInput),
        handler=propose,
        control_boundary=True,
    )


class McpRemoveApprovalHandler:
    action = MCP_REMOVE_ACTION

    def __init__(self, service: McpApplicationService) -> None:
        self._service = service

    async def execute(
        self,
        payload: Mapping[str, Any],
    ) -> ControlApprovalExecution:
        data = _approval_payload(
            payload,
            {"server_id", "expected_revision"},
        )
        server_id = data["server_id"]
        expected_revision = data["expected_revision"]
        if type(server_id) is not str or type(expected_revision) is not int:
            raise McpInputError("MCP remove approval payload 类型无效")
        try:
            record = await self._service.remove_server(
                server_id,
                expected_revision=expected_revision,
            )
        except McpRecoveryPreconditionError as exc:
            return ControlApprovalExecution(
                succeeded=False,
                message=f"未执行：{exc}；用 list_mcp_servers 核对后重新提交。",
                data={"server_id": server_id},
            )
        return ControlApprovalExecution(
            succeeded=True,
            message=(
                f"MCP Server `{record.id}` 已删除，其工具不再可用。"
            ),
            data={"server_id": record.id},
        )


def _approval_payload(
    payload: Mapping[str, Any],
    expected: set[str],
) -> dict[str, Any]:
    if set(payload) != expected:
        raise McpInputError("MCP approval payload 字段不匹配")
    return dict(payload)
