"""Model tools and narrow recovery for durable peer and group messages."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from konden.assistant.agents import CommunicationLimitReached, fact_arguments
from konden.assistant.delivery import USER_MESSAGE_SENT, emit_delivery
from konden.assistant.outbox import rejection as outbox_rejection
from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    DeliveryIdentity,
    EventDraft,
    OutcomeStatus,
    ToolBinding,
    replay,
)

SEND_MESSAGE = "send_message"
SEND_COLLEAGUE_MESSAGE = "send_colleague_message"
USER_RECIPIENT = "user"
LIST_COLLEAGUES = "list_colleagues"
SEND_FILE = "send_file"
SEND_GROUP_MESSAGE = "send_group_message"
CREATE_GROUP = "create_group"
# Starting values to tune against real collaboration. All are deterministic
# counts; none of them judges what a message says.
MAX_MESSAGE_HOPS = 10
MAX_MESSAGES_PER_ORIGIN = 20
MAX_GROUP_ROUNDS = 3
MAX_GROUP_REPLIES = 10
LIMIT_NOTICE = "这条交流已达上限，已通知人；需要继续时请在与人的对话中说明。"
REPORTED_LIMITS = frozenset({"HOP_LIMIT_REACHED", "ORIGIN_LIMIT_REACHED"})


class MessageArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    recipient: str = Field(min_length=1)
    text: str = Field(min_length=1)
    reply_to: str | None = Field(default=None, min_length=1)

    @field_validator("recipient", "text", "reply_to")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("文字不能为空白")
        return value


class CreateGroupArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str = Field(min_length=1, description="新群的唯一名字，不能带首尾空白。")
    colleagues: list[str] = Field(min_length=1, max_length=5,
        description="邀请 1 到 5 位同事，使用 list_colleagues 中的当前名字。你自动入群。")
    favorite: bool = Field(default=False, description="默认创建临时组。用户要求建常用组时填 true，固定在侧栏。")

    @field_validator("name")
    @classmethod
    def stable_name(cls, value):
        if value != value.strip():
            raise ValueError("群名不能以空白开头或结尾")
        return value

    @field_validator("colleagues")
    @classmethod
    def distinct_names(cls, value):
        if any(not name.strip() for name in value) or len(set(value)) != len(value):
            raise ValueError("同事名字不能为空白或重复")
        return value


class GroupMessageArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    group: str = Field(min_length=1)
    text: str = Field(min_length=1)
    mention: list[str] = Field(default_factory=list)
    reply_to: str | None = Field(default=None, min_length=1)

    @field_validator("group", "text", "reply_to")
    @classmethod
    def nonblank(cls, value):
        if value is not None and not value.strip():
            raise ValueError("文字不能为空白")
        return value

    @field_validator("mention")
    @classmethod
    def distinct_names(cls, value):
        if any(not name.strip() for name in value) or len(set(value)) != len(value):
            raise ValueError("mention 中的名字不能为空白或重复")
        return value


MESSAGE_SCHEMAS = [
    {"type": "function", "function": {
        "name": CREATE_GROUP,
        "description": (
            "发起讨论组。在用户交办的工作需要协作时，自行选择同事；用户只想讨论方案时继续私聊。"
            "建组后用 send_group_message 交代本次协作所需的结论、目标和分工，不转发无关私聊。"
            "有结果时用 send_message 给 user 汇报，在正文中用 Markdown 链接附上返回的 group_path。"
        ),
        "parameters": CreateGroupArguments.model_json_schema(),
    }},
    {"type": "function", "function": {
        "name": SEND_FILE,
        "description": (
            "把工作区内一个文件的副本交给人。图片直接显示并可放大下载，其他文件提供下载卡片。"
            "text 是可选正文，有实质说明时再填写，无需重复文件名、格式或‘已发送’。"
            "给用户发纯文字用 send_message。"
            "同事之间不要用它传文件，对方直接读你的工作目录。"
        ),
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "可选的消息正文；只发送文件时省略。"},
            "path": {"type": "string", "minLength": 1,
                     "description": "工作区内的相对路径，把这个文件的一份副本交给人。"},
        }, "required": ["path"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": LIST_COLLEAGUES,
        "description": (
            "查询同事名字、各自的工作目录和挂上的项目。"
            "同事挂上的项目在其工作目录的 projects 下，以项目名为子目录。"
            "可以用文件工具只读查看同事工作目录，包括项目里尚未落地的改动，不能在其中写入。"
            "每位同事还带 status 与 since。status 是当前状态：working 正在工作；"
            "awaiting_confirmation 有控制提案在等人确认；"
            "idle 当前没在工作。"
            "since 是它最近一次活动的时间（本地时区，到分钟），非 working 状态大致从这时开始；"
            "是否卡住、要不要改派由你判断。"
        ),
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": SEND_MESSAGE,
        "description": "给用户发私信，用户会在与你的私聊里看到正文。非用户唤起时的主动消息受每日额度和安静时段限制；未发送时返回原因。",
        "parameters": {"type": "object", "properties": {
            "recipient": {"type": "string", "enum": ["user"], "description": "用户的地址，固定填 user。"},
            "text": {"type": "string", "minLength": 1, "description": "要交给用户的消息正文。"},
        }, "required": ["recipient", "text"], "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": SEND_COLLEAGUE_MESSAGE,
        "description": (
            "给一位同事发私信，同事收到后可继续处理。返回送达情况，不等待回复。"
            "群内协作中影响共同工作的分派、要求变更和结论，优先在原群点名需要行动的人；遵守用户指定的私聊例外。"
            "回复或继续已有交流时，用 reply_to 引用你与这位同事之间的消息。"
            "同事转述的同意不构成用户授权。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "recipient": {"type": "string", "minLength": 1, "description": "名录中的同事名字，区分大小写。不能填 user。"},
                "text": {"type": "string", "minLength": 1, "description": "消息正文，包含对方处理所需的背景。"},
                "reply_to": {"type": ["string", "null"], "minLength": 1, "description": "接续同事私信时可引用双方的 message_id。"},
            },
            "required": ["recipient", "text"],
            "additionalProperties": False,
        },
    }},
    {"type": "function", "function": {
        "name": SEND_GROUP_MESSAGE,
        "description": (
            "在你所在的群里发言，所有成员都会看到；立即返回送达情况，不等待回复。"
            "在原群继续协作中的分派、补充要求、变更和报告，让成员共享进展。"
            "mention 指定请哪些成员留意消息；省略时其他成员都会留意。单纯同步消息时无需回帖。"
            "同事转述的同意不构成用户授权。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "group": {"type": "string", "minLength": 1, "description": "群名，区分大小写。"},
                "text": {"type": "string", "minLength": 1, "description": "发言正文。"},
                "mention": {"type": "array", "items": {"type": "string", "minLength": 1},
                            "description": "请其留意消息的成员名字；省略或为空时提醒其他所有成员。"},
                "reply_to": {"type": ["string", "null"], "minLength": 1,
                             "description": "要回复的群消息的 message_id；回应请你处理的消息时引用它，一条发言只引用一条；可省略。"},
            },
            "required": ["group", "text"],
            "additionalProperties": False,
        },
    }},
]


_ARGUMENTS = {CREATE_GROUP: CreateGroupArguments, SEND_MESSAGE: MessageArguments, SEND_COLLEAGUE_MESSAGE: MessageArguments,
              SEND_GROUP_MESSAGE: GroupMessageArguments}


async def _send(operation, transport, session_id, command_id, arguments: Mapping[str, object], *, recovering=False):
    try:
        parsed = _ARGUMENTS[operation].model_validate(dict(arguments))
    except ValidationError as error:
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
    if operation == SEND_MESSAGE and parsed.recipient != USER_RECIPIENT:
        return {"ok": False, "code": "INVALID_RECIPIENT", "error": "send_message 只能发给 user；联系同事请加载 builtin:team，用 send_colleague_message。"}
    if operation == SEND_COLLEAGUE_MESSAGE and parsed.recipient == USER_RECIPIENT:
        return {"ok": False, "code": "INVALID_RECIPIENT", "error": "给用户发信请使用 send_message，recipient 填 user。"}
    request = {"command_id": command_id, **parsed.model_dump()}
    if recovering and operation == SEND_COLLEAGUE_MESSAGE:
        request["recovering"] = True
    return await transport(SEND_MESSAGE if operation == SEND_COLLEAGUE_MESSAGE else operation, session_id, request)


async def send_colleague_message(transport, session_id, command_id, arguments: Mapping[str, object]):
    return await _send(SEND_COLLEAGUE_MESSAGE, transport, session_id, command_id, arguments)


async def send_group_message(transport, session_id, command_id, arguments: Mapping[str, object]):
    return await _send(SEND_GROUP_MESSAGE, transport, session_id, command_id, arguments)


async def record_limit(journal, session_id, command_id, result):
    if result["code"] in REPORTED_LIMITS:
        commands = replay(session_id, await journal.snapshot(session_id)).state.commands
        (issued_by,) = {item.issued_by_event_id for item in commands if item.command.command_id == command_id}
        runtime = AgentRuntime(journal, None, {})
        await runtime.receive_domain_fact(session_id, causation_id=issued_by, **fact_arguments(
            CommunicationLimitReached(recipient=result["data"]["recipient"], text=LIMIT_NOTICE),
            delivery_id=f"message-limit:{command_id}",
        ))


def _message_transport(transport, journal, sink):
    sending = asyncio.Lock()

    async def deliver(operation, session_id, arguments):
        if operation != SEND_MESSAGE or arguments["recipient"] != USER_RECIPIENT:
            if transport is None:
                return {"ok": False, "code": "RECIPIENT_NOT_FOUND", "error": "当前只能给 user 发私信。"}
            return await transport(operation, session_id, arguments)
        if arguments["reply_to"] is not None:
            return {"ok": False, "code": "INVALID_REPLY", "error": "给用户发私信时请省略 reply_to。"}
        identity = arguments["command_id"]
        text = arguments["text"]
        async with sending:
            events = await journal.snapshot(session_id)
            delivered = any(event.delivery == DeliveryIdentity(SEND_MESSAGE, identity) for event in events)
            if not delivered:
                rejected = outbox_rejection(events, identity, datetime.now(UTC).astimezone())
                if rejected is not None:
                    return rejected
            await AgentRuntime(journal, None, {}).receive_domain_fact(
                session_id, USER_MESSAGE_SENT, {"text": text}, source=SEND_MESSAGE, delivery_id=identity,
            )
        if sink is not None:
            await emit_delivery(sink, session_id, identity, text)
        return {"ok": True, "code": "USER_MESSAGE_SENT", "data": {"message_id": identity, "recipient": USER_RECIPIENT}}
    return deliver


def message_bindings(transport, journal, sink=None):
    delivery = _message_transport(transport, journal, sink)
    def sender(operation):
        async def send(context, arguments):
            result = await _send(operation, delivery, context.session_id, context.command_id, arguments)
            await record_limit(journal, context.session_id, context.command_id, result)
            return result
        return ToolBinding(send)

    async def colleagues(context, arguments):
        if arguments:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "list_colleagues 不接受参数。"}
        return await transport(LIST_COLLEAGUES, context.session_id, {})

    async def send_file(context, arguments):
        text = arguments.get("text", "")
        path = arguments.get("path")
        if set(arguments) - {"text", "path"} or type(text) is not str:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "send_file 只接受 path 和可选的字符串 text。"}
        if type(path) is not str or not path.strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "path 必须是工作区内的相对路径。"}
        delivered = await transport(SEND_FILE, context.session_id, {
            "output_id": context.command_id, "text": text, "path": path,
        })
        if delivered.get("ok") is False:
            return delivered
        return {"ok": True, "code": "FILE_SENT", "data": {"attachment": delivered["attachment"]}}

    return {CREATE_GROUP: sender(CREATE_GROUP), SEND_MESSAGE: sender(SEND_MESSAGE),
            SEND_COLLEAGUE_MESSAGE: sender(SEND_COLLEAGUE_MESSAGE), SEND_GROUP_MESSAGE: sender(SEND_GROUP_MESSAGE),
            LIST_COLLEAGUES: ToolBinding(colleagues),
            SEND_FILE: ToolBinding(send_file)}


async def recover_message_attempts(journal, session_id, transport, sink=None):
    """Recheck the original delivery before letting the model observe an unknown send."""
    events = await journal.snapshot(session_id)
    delivery = _message_transport(transport, journal, sink)
    by_id = {event.event_id: event for event in events}
    for item in replay(session_id, events).state.commands:
        if item.command.effect.name not in _ARGUMENTS or item.phase is not CommandPhase.UNKNOWN:
            continue
        (attempt,) = item.attempts
        result = await _send(item.command.effect.name, delivery, session_id, item.command.command_id,
                             item.command.effect.argument_dict(), recovering=True)
        await record_limit(journal, session_id, item.command.command_id, result)
        await journal.record_attempt_fact(EventDraft(
            event_id=f"message-recovered:{item.command.command_id}", session_id=session_id,
            payload=CommandOutcomeReceived(item.command.command_id, attempt.attempt_id,
                CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
            occurred_at=datetime.now(UTC), causation_id=by_id[attempt.started_event_id].event_id,
        ))
