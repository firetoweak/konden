"""The ACP v1 data used by konden, parsed at the external boundary."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AcpData(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class SessionCapabilities(AcpData):
    options: dict[str, object] | None = None
    resume: dict[str, object] | None = None
    close: dict[str, object] | None = None


class AgentCapabilities(AcpData):
    sessionCapabilities: SessionCapabilities = Field(default_factory=SessionCapabilities)


class InitializeResult(AcpData):
    protocolVersion: Literal[1]
    agentCapabilities: dict[str, object] = Field(default_factory=dict)
    agentInfo: dict[str, str] = Field(default_factory=dict)

    @field_validator("agentCapabilities")
    @classmethod
    def validate_capabilities(cls, value):
        AgentCapabilities.model_validate(value)
        return value

    @property
    def resumable(self) -> bool:
        return self.agentCapabilities.get("sessionCapabilities", {}).get("resume") is not None

    @property
    def closeable(self) -> bool:
        return self.agentCapabilities.get("sessionCapabilities", {}).get("close") is not None


class Choice(AcpData):
    value: str = Field(min_length=1)
    name: str


class ChoiceGroup(AcpData):
    options: list[Choice]


class SelectOption(AcpData):
    id: str = Field(min_length=1)
    currentValue: str
    options: list[Choice | ChoiceGroup]


class Mode(AcpData):
    id: str
    name: str


class Modes(AcpData):
    currentModeId: str
    availableModes: list[Mode]


class SessionOptions(AcpData):
    configOptions: list[dict[str, object]] | None = None
    modes: Modes | None = None


class SessionOpened(SessionOptions):
    sessionId: str = Field(min_length=1)


class PromptStopped(AcpData):
    stopReason: str = Field(min_length=1)


class PermissionOption(AcpData):
    optionId: str = Field(min_length=1)
    name: str
    kind: Literal["allow_once", "allow_always", "reject_once", "reject_always"]


class ToolLocation(AcpData):
    path: str
    line: int | None = None


class ToolContent(AcpData):
    type: str


class FileDiff(ToolContent):
    path: str


class ToolOperation(AcpData):
    toolCallId: str
    title: str | None = None
    kind: str | None = None
    status: str | None = None
    locations: list[ToolLocation] | None = None
    content: list[dict[str, object]] | None = None
    rawInput: object = None

    @field_validator("content")
    @classmethod
    def validate_content(cls, value):
        for item in value or []:
            content = ToolContent.model_validate(item)
            if content.type == "diff":
                FileDiff.model_validate(item)
        return value


class PermissionRequest(AcpData):
    sessionId: str = Field(min_length=1)
    toolCall: ToolOperation
    options: list[PermissionOption] = Field(min_length=1)


class MessageContent(AcpData):
    type: str


class TextContent(MessageContent):
    text: str


class MessageChunk(AcpData):
    content: dict[str, object]

    @field_validator("content")
    @classmethod
    def validate_content(cls, value):
        content = MessageContent.model_validate(value)
        if content.type == "text":
            TextContent.model_validate(value)
        return value


class PlanEntry(AcpData):
    content: str
    status: str


class Plan(AcpData):
    entries: list[PlanEntry]


class SessionUpdate(AcpData):
    sessionId: str = Field(min_length=1)
    update: dict[str, object]

    @field_validator("update")
    @classmethod
    def validate_update(cls, value):
        kind = value.get("sessionUpdate")
        if not isinstance(kind, str):
            raise ValueError("sessionUpdate must be a string")
        model = {"agent_message_chunk": MessageChunk, "tool_call": ToolOperation,
                 "tool_call_update": ToolOperation, "plan": Plan}.get(kind)
        if model is not None:
            return {"sessionUpdate": kind, **model.model_validate(value).model_dump(exclude_none=True, exclude_unset=True)}
        return value


class RpcError(AcpData):
    code: int
    message: str
    data: object = None


class AcpDisconnected(ConnectionError):
    pass


class AcpProtocolError(ValueError):
    pass


class AcpRequestError(Exception):
    def __init__(self, error: RpcError):
        super().__init__(error.message)
        self.code, self.data = error.code, error.data

    @property
    def session_in_use(self) -> bool:
        return self.code == -32600 and isinstance(self.data, dict) and self.data.get("reason") == "thread_active_writer"

    @property
    def authentication_required(self) -> bool:
        return self.code == -32000 and "authentication required" in str(self).lower()
