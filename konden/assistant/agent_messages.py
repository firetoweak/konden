"""Direct delivery from the main conversation to its user."""
import asyncio
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from konden.assistant.attachments import AttachmentRejected
from konden.assistant.delivery import (
    REPLY_DESCRIPTION,
    USER_MESSAGE_SENT,
    check_reply,
    delivery_binding,
    delivery_outcome,
    emit_delivery,
)
from konden.assistant.session_tools import CHOOSE_ACTIVITY, FIRST_VISIT, MAIN_SESSION_ID
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    CommandPhase,
    DomainFactCommitted,
    EventDraft,
    OutcomeStatus,
    StepCommitted,
    UserMessageReceived,
    replay,
)

SEND_MESSAGE = "send_message"
SEND_FILE = "send_file"

REPLY_TO = {"type": "integer", "minimum": 1, "description": REPLY_DESCRIPTION}

FILE_SCHEMA = {"type": "function", "function": {
    "name": SEND_FILE,
    "description": "将一个文件交给用户。path 与 attachment_id 二选一。用户可下载原件，支持的图片可预览。",
    "parameters": {"type": "object", "additionalProperties": False, "required": [], "properties": {
        "reply_to": REPLY_TO,
        "attachment_id": {"type": "string", "minLength": 1, "description": "其他会话通过 send 发来的文件 id，直接转交原件。"},
        "path": {"type": "string", "minLength": 1, "description": "当前工作目录内已有文件的相对路径。"},
        "text": {"type": "string", "description": "可选说明，无需重复文件名或确认已发送。"},
    }},
}}


class FileArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reply_to: int | None = Field(default=None, ge=1)
    path: str | None = Field(default=None, min_length=1)
    attachment_id: str | None = Field(default=None, min_length=1)
    text: str = ""


def activity_opportunity(frame, events):
    """Offer once after a standalone reply, never on a fresh inbound message."""
    outcome = frame.trigger_event.payload
    if (frame.state.session_id != MAIN_SESSION_ID or len(frame.trigger_events) != 1
            or not isinstance(outcome, CommandOutcomeReceived)
            or outcome.outcome.status != OutcomeStatus.SUCCEEDED):
        return False
    reply = None
    for event in reversed(events):
        payload = event.payload
        if isinstance(payload, UserMessageReceived) or (
            isinstance(payload, DomainFactCommitted) and payload.fact_type == FIRST_VISIT
        ):
            return reply is not None and event.sequence <= reply.observed_journal_position
        if isinstance(payload, StepCommitted):
            commands = payload.step.commands
            if reply is None:
                if (len(commands) != 1 or commands[0].command_id != outcome.command_id
                        or commands[0].effect.name not in (SEND_MESSAGE, SEND_FILE)):
                    return False
                reply = payload.step
            elif any(c.effect.name == CHOOSE_ACTIVITY for c in commands):
                return False
    return False


async def _acknowledge_file(sink, session_id, identity, data):
    if sink is not None:
        await emit_delivery(sink, session_id, identity, data["text"])
    return {"ok": True, "code": "FILE_SENT", "data": {"attachment": dict(data["attachment"])}}


def file_binding(journal, sink, attachments, root):
    async def send(context, arguments):
        if context.session_id != MAIN_SESSION_ID:
            return {"ok": False, "code": "MAIN_ONLY", "error": "请用 send 向 main 汇报成果。"}
        try:
            message = FileArguments.model_validate(arguments)
        except ValidationError as error:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
        if error := await check_reply(journal, context.session_id, context.command_id, message.reply_to):
            return error
        if (message.path is None) == (message.attachment_id is None):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请只填写 path 或 attachment_id 其中之一。"}
        try:
            if message.path is not None:
                attachment = await asyncio.to_thread(attachments.snapshot_output, root, message.path)
            else:
                events = await journal.snapshot(context.session_id)
                attachment = next((dict(e.payload.data["attachment"]) for e in reversed(events)
                                   if isinstance(e.payload, DomainFactCommitted)
                                   and e.payload.fact_type == "session.message"
                                   and message.attachment_id in e.artifact_refs), None)
                if attachment is None:
                    return {"ok": False, "code": "FILE_UNAVAILABLE", "error": "请使用其他会话发来的文件 id。"}
                attachments.files.describe(message.attachment_id)
        except (AttachmentRejected, FileNotFoundError, PermissionError, IsADirectoryError) as error:
            return {"ok": False, "code": "FILE_UNAVAILABLE", "error": str(error)}
        data = {"text": message.text, "attachment": attachment}
        if message.reply_to is not None:
            data["reply_to"] = message.reply_to
        await AgentRuntime(journal, None, {}).receive_domain_fact(
            context.session_id, USER_MESSAGE_SENT, data, source=SEND_FILE,
            delivery_id=context.command_id, artifact_refs=(attachment["id"],),
        )
        return await _acknowledge_file(sink, context.session_id, context.command_id, data)

    return delivery_binding(send)


class MessageArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    reply_to: int | None = Field(default=None, ge=1)
    bookmark: bool = False
    recipient: Literal["user"]
    text: str = Field(min_length=1)


MESSAGE_SCHEMAS = [
    {"type": "function", "function": {
        "name": SEND_MESSAGE,
        "description": "向用户发送消息。",
        "parameters": {"type": "object", "properties": {
            "reply_to": REPLY_TO,
            "bookmark": {"type": "boolean", "description": "需要为用户保留这条回复的回看入口时设为 true。"},
            "recipient": {"type": "string", "enum": ["user"], "description": "用户的地址，固定填 user。"},
            "text": {"type": "string", "minLength": 1, "description": "要交给用户的消息正文。"},
        }, "required": ["recipient", "text"], "additionalProperties": False},
    }},
]


def message_bindings(journal, sink=None):
    async def send(context, arguments):
        return await _deliver(journal, sink, context.session_id, context.command_id, arguments)

    return {SEND_MESSAGE: delivery_binding(send)}


async def _deliver(journal, sink, session_id, identity, arguments):
    try:
        message = MessageArguments.model_validate(arguments)
    except ValidationError as error:
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
    if error := await check_reply(journal, session_id, identity, message.reply_to):
        return error
    if not message.text.strip():
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": "消息不能为空。"}
    await AgentRuntime(journal, None, {}).receive_domain_fact(
        session_id, USER_MESSAGE_SENT, message.model_dump(exclude={"recipient"}, exclude_defaults=True),
        source=SEND_MESSAGE, delivery_id=identity,
    )
    if sink is not None:
        await emit_delivery(sink, session_id, identity, message.text)
    return {"ok": True, "code": "USER_MESSAGE_SENT", "data": {"message_id": identity, "recipient": "user"}}


async def recover_message_attempts(journal, session_id, sink=None):
    """Replay the original delivery identity after a worker restart."""
    events = await journal.snapshot(session_id)
    for item in replay(session_id, events).state.commands:
        if item.phase is not CommandPhase.UNKNOWN or item.command.effect.name not in (SEND_MESSAGE, SEND_FILE):
            continue
        (attempt,) = item.attempts
        identity = item.command.command_id
        if item.command.effect.name == SEND_FILE:
            # A changed path cannot reconstruct the intended file after interruption.
            sent = next((e for e in events if e.delivery and e.delivery.source == SEND_FILE
                         and e.delivery.delivery_id == identity), None)
            if sent is None:
                result = {"ok": False, "code": "FILE_NOT_SENT", "error": "文件交付被中断，请核对原件后再发送。"}
            else:
                result = await _acknowledge_file(sink, session_id, identity, sent.payload.data)
        else:
            result = await _deliver(journal, sink, session_id, identity, item.command.effect.argument_dict())
        await journal.record_attempt_fact(EventDraft(
            event_id=f"message-recovered:{item.command.command_id}", session_id=session_id,
            payload=CommandOutcomeReceived(item.command.command_id, attempt.attempt_id,
                delivery_outcome(result)),
            occurred_at=datetime.now(UTC), causation_id=attempt.started_event_id,
        ))
