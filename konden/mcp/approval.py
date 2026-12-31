from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import PurePath
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from konden.mcp.application import McpApplicationService, ServerActivationResult
from konden.mcp.bundled import RESERVED_SERVER_IDS
from konden.mcp.errors import McpInputError, McpRecoveryPreconditionError
from konden.mcp.models import (
    QUERY_SECRET_KEY,
    McpServerRecord,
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


def _manual_conflict(server_id: str) -> dict[str, Any]:
    return {
        "ok": False, "code": "MCP_MANUAL_CREDENTIALS", "data": {"server_id": server_id},
        "error": "此连接已有手动凭据。", "hint": "请保留原连接，使用新 ID 登记 OAuth 连接。",
    }


def connection_hint(status: int | None, toolset_error_code: str | None = None) -> str:
    if toolset_error_code:
        return f"（{toolset_error_code}）服务已连接，但工具无法加载。请修正工具定义后重新测试，无需更换凭据。"
    if status == 401:
        return ("用 propose_mcp_recovery 重连。支持浏览器授权时指定 authentication=oauth，已知需要 Bearer 时指定 authentication=bearer。"
                "使用手动凭据时等待用户在审批卡填写，勿在聊天中索取或原样重试。")
    if status == 403:
        return "先核对服务端授权和访问限制。需要更换凭据时用 propose_mcp_recovery，勿反复重试。"
    return "请先核对失败原因。更改地址用 propose_mcp_update，补填凭据或恢复连接用 propose_mcp_recovery。"


_AUTHENTICATION = Field(
    default=None,
    description="HTTP 浏览器授权选 oauth，无需填写令牌。已知需要 Bearer 令牌时选 bearer，需要其他连接凭据时选 credentials。只填方式，密钥由用户在审批卡填写。",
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
    description: str = Field(default="", description=(
        "能力目录中的用途说明，供以后选择工具。简述可操作的对象、能完成的任务和特殊能力，"
        "只写已确认的用途，不重复服务名，不写地址、凭据、连接方式或操作指令。用途尚不清楚时可留空，加载工具后补充。"
    ))
    read_only: bool = Field(default=False, description="仅当该 Server 的所有工具都只读时设为 true。")
    transport: Literal["stdio", "streamable_http"]
    authentication: Literal["oauth", "bearer", "credentials"] | None = _AUTHENTICATION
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
        if self.server_id in RESERVED_SERVER_IDS:
            raise ValueError("此 ID 由应用保留，请为外部 MCP 选择其他 ID。")
        if self.transport == "stdio":
            if self.authentication:
                raise ValueError("authentication 只适用于 HTTP 服务")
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
            if (public_url(self.url) != self.url or "?" in self.url or "#" in self.url
                    or not self.url.isprintable() or any(c.isspace() for c in self.url)):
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
            **({"credential_requirement": self.authentication} if self.authentication else {}),
            "source": self.source,
        }

    def approval_summary(self, *, updating: bool = False) -> str:
        source = {"user_input": "用户提供", "official_documentation": "官方文档", "registry": "MCP 注册表"}[self.source]
        lines = [
            f"准备{'更新' if updating else '安装'} MCP 服务 `{self.server_id}`（{' '.join(self.display_name.splitlines())}）",
        ]
        if self.description.strip():
            lines.append("目录用途：" + " ".join(self.description.split()))
        if self.transport == "stdio":
            lines.extend([
                f"可执行文件：{self.command}",
                "参数：" + json.dumps(self.args, ensure_ascii=False),
                f"工作目录：{self.cwd or '(未指定，使用该 Server 自己的默认目录)'}",
            ])
        else:
            lines.append(f"服务地址：{self.url}")
        transport = "标准输入输出（stdio）" if self.transport == "stdio" else "Streamable HTTP"
        lines.extend([
            f"连接方式：{transport}，超时 {self.timeout_seconds:g} 秒",
            f"配置来源：{source}，{'声明所有工具只读' if self.read_only else '工具可能执行写入'}",
        ])
        return "\n".join(lines)


CONFIGURATION_TOOLS = frozenset({PROPOSE_MCP_INSTALL, PROPOSE_MCP_UPDATE, PROPOSE_MCP_RECOVERY})
CREDENTIAL_GUIDANCE = (
    "只提供公开配置。不要索取或传入密钥、环境变量、请求头或带查询参数的网址。"
    "支持 OAuth 时优先指定 authentication=oauth，批准后在本机浏览器授权，无需手填令牌。"
    "已知需要 Bearer 时指定 authentication=bearer。请用户在审批卡中填写，勿在聊天中发送。"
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
    if result.get("authentication") not in ("oauth", "bearer", "credentials", None):
        result.pop("authentication")
    return result


def with_user_credentials(payload, credentials):
    """Merge only human-entered connection fields into an ephemeral execution copy."""
    if payload.get("credential_requirement") == "oauth":
        raise McpInputError("OAuth 授权无需填写凭据。")
    config = dict(payload["transport_config"])
    stdio = payload["transport"] == "stdio"
    field = "env" if stdio else "headers"
    allowed = {"env"} if stdio else {"headers", "bearer", "query"}
    if not isinstance(credentials, dict) or not credentials or credentials.keys() - allowed:
        raise McpInputError("凭据字段与连接方式不符。")
    if payload.get("credential_requirement") == "bearer" and not credentials.get("bearer"):
        raise McpInputError("请在审批卡填写 Bearer 令牌，只填令牌本身。")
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
            if not stdio and (value != value.strip() or not value.isascii() or not value.isprintable()):
                raise McpInputError("请求头值请使用可打印的 ASCII 字符，并去掉首尾空格。")
        config[field] = fields
    if "bearer" in credentials:
        token = credentials["bearer"]
        if (not isinstance(token, str) or not token or not token.isascii() or not token.isprintable() or " " in token
                or any(k.lower() == "authorization" for k in config.get("headers", {}))):
            raise McpInputError("只填写令牌本身，去掉 Bearer 前缀和空格，不要同时填写 Authorization 请求头。")
        config["bearer"] = token
    if "query" in credentials:
        query = credentials["query"]
        if (not isinstance(query, str) or not query or not query.isascii() or not query.isprintable()
                or any(c in query for c in "?# ")):
            raise McpInputError("请填写编码后的查询参数，省略开头的问号。")
        config["url"] += "?" + query
    execution = {**payload, "transport_config": config}
    execution.pop("credential_requirement", None)
    return execution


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
                "hint": "用 list_mcp_servers 核对已有服务。只补凭据或重连用 propose_mcp_recovery，改配置用 propose_mcp_update。",
            }
        return ControlApprovalProposal(
            action=MCP_INSTALL_ACTION,
            payload=input_data.frozen_payload(),
            summary=input_data.approval_summary(),
            risk=("批准后会保存配置并启动该外部 MCP Server。" if input_data.transport == "stdio" else
                  "批准后保存配置并连接上方地址。只获取并校验工具定义，不执行工具，测试成功才启用。"),
        )

    return ToolSpec(
        name=PROPOSE_MCP_INSTALL,
        description=(
            "提交 MCP 服务安装提案。用户或文档已说明用途时，在 description 写明它能完成哪些任务，供以后选择工具。"
            "用途未知时留空，启用后按实际工具补写。stdio 填 command、args 和可选的 cwd，streamable_http 填 url。"
            "先核实包名和地址，等待用户批准后才会安装并测试连接。" + CREDENTIAL_GUIDANCE
        ),
        parameters=PydanticParameters(McpInstallProposalInput),
        handler=propose,
        control_boundary=True,
    )


def _activation_result(activation: ServerActivationResult, operation: str) -> ControlApprovalExecution:
    record, runtime = activation.record, activation.runtime
    if activation.succeeded:
        message = (f"MCP Server `{record.id}` 已{operation}并启用。"
                   f"用 load_toolset 加载 `{record.toolset_id}`，核对实际能力并按需完善目录说明。")
    else:
        message = (f"MCP Server `{record.id}` 连接测试失败。{runtime.last_error_summary or ''}"
                   f"{connection_hint(runtime.last_http_status, runtime.toolset_error_code)}")
    return ControlApprovalExecution(
        succeeded=activation.succeeded,
        message=message,
        data={"server_id": record.id, "enabled": record.enabled,
              "credential_state": activation.credential_state, "runtime": runtime.to_dict()},
    )


async def _activate_registered(
    service: McpApplicationService, record: McpServerRecord, operation: str,
) -> ControlApprovalExecution:
    try:
        activation = await service.test_and_enable(
            record.id, expected_revision=record.revision, expected_created_at=record.created_at.isoformat(),
        )
    except McpRecoveryPreconditionError as exc:
        return ControlApprovalExecution(False, f"配置已保存，测试未完成：{exc}。请核对现有服务。")
    return _activation_result(activation, operation)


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
        return await _activate_registered(self._service, record, "安装")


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
        if not input_data.description.strip():
            input_data = input_data.model_copy(update={"description": existing.description})
        same_endpoint = (input_data.transport == "streamable_http"
                         and isinstance(existing.transport_config, StreamableHttpTransportConfig)
                         and existing.transport_config.url == input_data.url)
        if input_data.authentication == "oauth" and existing.credential_refs:
            return _manual_conflict(existing.id)
        required = input_data.authentication or ("credentials" if same_endpoint and existing.last_http_status == 401 else None)
        return ControlApprovalProposal(
            action=MCP_UPDATE_ACTION,
            payload={
                **input_data.frozen_payload(),
                "expected_revision": existing.revision,
                "expected_created_at": existing.created_at.isoformat(),
                **({"credential_requirement": required} if required else {}),
            },
            summary=input_data.approval_summary(updating=True),
            risk=(
                "批准后将替换配置并连接测试。填写时请提供全部所需凭据。"
                "只有目标不变且允许留空时才可沿用原凭据。"
                "测试失败时新配置保持 disabled。"
            ),
        )

    return ToolSpec(
        name=PROPOSE_MCP_UPDATE,
        description=(
            "在诊断证明已登记 MCP Server 的配置需要变化时，"
            "提交新配置的更新审批。"
            "只改用途说明时加载该工具集后用 update_mcp_description。仅补凭据或重连时用 propose_mcp_recovery。" + CREDENTIAL_GUIDANCE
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
            *({"expected_created_at"} if "expected_created_at" in payload else ()),
        })
        try:
            record = await self._service.update_server(
                server_id=data["server_id"],
                expected_revision=data["expected_revision"],
                expected_created_at=data.get("expected_created_at"),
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
        return await _activate_registered(self._service, record, "更新")


class McpRecoveryProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server_id: str
    authentication: Literal["oauth", "bearer", "credentials"] | None = _AUTHENTICATION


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
        if input_data.authentication == "oauth" and record.credential_refs:
            return _manual_conflict(record.id)
        requirement = input_data.authentication or ("credentials" if record.last_http_status == 401 else None)
        config = record.transport_config
        if isinstance(config, StreamableHttpTransportConfig) and public_url(config.url) == config.url:
            # 老版本只保存通用错误。即使没有状态码，也允许在这一次重连时直接补填。
            reason = f"上次连接返回 HTTP {record.last_http_status}。" if record.last_http_status else ""
            state = "已有凭据，只替换本次填写的项。" if record.credential_refs else "尚未配置凭据。"
            action = "补填凭据并重连" if requirement else "重新连接"
            if requirement == "oauth":
                action, state = "OAuth 授权并重连", "无需填写令牌。"
            elif not record.credential_refs and service.secret_store.credential_state(record) == "present":
                state = "已保存 OAuth 授权。"
            return ControlApprovalProposal(
                action=MCP_RECOVER_ACTION,
                payload={
                    "server_id": record.id, "expected_revision": record.revision,
                    "expected_created_at": record.created_at.isoformat(),
                    "transport": record.transport.value, "transport_config": {"url": config.url},
                    **({"credential_requirement": requirement} if requirement else {}),
                },
                summary=(f"{action} `{record.id}`（{' '.join(record.display_name.splitlines())}）\n"
                         f"服务地址：{config.url}\n{reason}{state}"),
                risk="批准后保存所填凭据并测试连接，测试成功才启用。其他设置不变。",
            )
        if requirement:
            return {
                "ok": False, "code": "MCP_CREDENTIAL_TARGET_UNSUPPORTED",
                "data": {"server_id": record.id}, "error": "补填凭据需要公开的 HTTP 服务地址。",
                "hint": "请核对服务配置。其他连接方式使用 propose_mcp_update。",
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
            "为已登记的 MCP 补填或更换连接凭据并重连，测试成功后启用。"
            "已知需要补填时指定 authentication，HTTP 401 后会自动要求填写。"
            "仅重连时省略认证方式。更改地址用 propose_mcp_update。" + CREDENTIAL_GUIDANCE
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
        fields = {"server_id", "expected_revision"}
        if "transport_config" in payload:
            fields.update({"transport", "transport_config", "expected_created_at"})
        data = _approval_payload(payload, fields)
        server_id = data["server_id"]
        expected_revision = data["expected_revision"]
        if type(server_id) is not str or type(expected_revision) is not int:
            raise McpInputError("MCP recovery approval payload 类型无效")
        try:
            activation = await self._service.test_and_enable(
                server_id,
                expected_revision=expected_revision,
                **({"credential_config": data["transport_config"],
                    "expected_created_at": data["expected_created_at"]} if "transport_config" in data else {}),
            )
        except McpRecoveryPreconditionError as exc:
            return ControlApprovalExecution(
                succeeded=False,
                message=f"未执行：{exc}；用 list_mcp_servers 核对后重新提交。",
                data={"server_id": server_id, "enabled": False},
            )
        return _activation_result(activation, "恢复")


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
    if payload.get("credential_requirement") == "oauth" and payload.get("transport") == "streamable_http":
        payload = dict(payload)
        payload.pop("credential_requirement")
    if set(payload) != expected:
        raise McpInputError("MCP approval payload 字段不匹配")
    return dict(payload)
