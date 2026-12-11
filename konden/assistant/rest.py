"""rest: the Bot declares it has nothing left to do and waits for something new to happen."""
from __future__ import annotations

from datetime import UTC, datetime

from konden.runtime import (
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    InvokeTool,
    OutcomeStatus,
    replay,
)
from konden.runtime.dispatcher import ToolBinding
from konden.runtime.model import argument_rejection

REST = "rest"

REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": (
        "眼下没有能做的事了，休息。同一批里的其他调用照常执行，但结果不会再交给你，"
        "所以只把不需要再看结果的最后消息和它放在一起；还要看结果的调用先单独发出。"
        "后台任务、子任务或别人的答复还没回来也可以休息，它们回来时会叫醒你；"
        "新消息、到点的定时提醒和澄清卡片的答复同样会叫醒你。只要还有现在就能做的事，就继续做，不要休息。"
    ),
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}}


async def _rest(context, arguments):
    return {"ok": True, "code": "RESTING", "data": None}


def rest_binding() -> dict[str, ToolBinding]:
    return {REST: ToolBinding(_rest, decision_on_outcome=False, ends_step=True)}


async def recover_rest_attempts(journal, session_id: str) -> None:
    """rest 没有外部副作用，重启后直接补交确定结果，避免残留伪未知操作。"""
    events = await journal.snapshot(session_id)
    for item in replay(session_id, events).state.commands:
        if (
            item.phase is not CommandPhase.UNKNOWN
            or not isinstance(item.command.effect, InvokeTool)
            or item.command.effect.name != REST
            or argument_rejection(item.command.effect) is not None
        ):
            continue
        (attempt,) = item.attempts
        await journal.record_attempt_fact(
            EventDraft(
                event_id=f"rest-recovered:{item.command.command_id}",
                session_id=session_id,
                payload=CommandOutcomeReceived(
                    item.command.command_id,
                    attempt.attempt_id,
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value={"ok": True, "code": "RESTING", "data": None}),
                ),
                occurred_at=datetime.now(UTC),
                causation_id=attempt.started_event_id,
            )
        )
