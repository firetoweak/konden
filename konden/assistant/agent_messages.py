"""Direct delivery from the main conversation to its user."""
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from konden.assistant.delivery import USER_MESSAGE_SENT, emit_delivery
from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    OutcomeStatus,
    ToolBinding,
    replay,
)

SEND_MESSAGE = "send_message"


class MessageArguments(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    bookmark: bool = False
    recipient: Literal["user"]
    text: str = Field(min_length=1)


MESSAGE_SCHEMAS = [
    {"type": "function", "function": {
        "name": SEND_MESSAGE,
        "description": "向用户发送消息。",
        "parameters": {"type": "object", "properties": {
            "bookmark": {"type": "boolean", "description": "需要为用户保留这条回复的回看入口时设为 true。"},
            "recipient": {"type": "string", "enum": ["user"], "description": "用户的地址，固定填 user。"},
            "text": {"type": "string", "minLength": 1, "description": "要交给用户的消息正文。"},
        }, "required": ["recipient", "text"], "additionalProperties": False},
    }},
]


def message_bindings(journal, sink=None):
    async def send(context, arguments):
        return await _deliver(journal, sink, context.session_id, context.command_id, arguments)

    return {SEND_MESSAGE: ToolBinding(send)}


async def _deliver(journal, sink, session_id, identity, arguments):
    try:
        message = MessageArguments.model_validate(arguments)
    except ValidationError as error:
        return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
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
        if item.phase is not CommandPhase.UNKNOWN or item.command.effect.name != SEND_MESSAGE:
            continue
        (attempt,) = item.attempts
        result = await _deliver(journal, sink, session_id, item.command.command_id, item.command.effect.argument_dict())
        await journal.record_attempt_fact(EventDraft(
            event_id=f"message-recovered:{item.command.command_id}", session_id=session_id,
            payload=CommandOutcomeReceived(item.command.command_id, attempt.attempt_id,
                CommandOutcome(OutcomeStatus.SUCCEEDED, value=result)),
            occurred_at=datetime.now(UTC), causation_id=attempt.started_event_id,
        ))
