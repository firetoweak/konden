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
    StepCommitted,
    replay,
)
from konden.runtime.dispatcher import ToolBinding
from konden.runtime.model import argument_rejection
from konden.runtime.state import last_stop

REST = "rest"

REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": (
        "眼下没有能做的事了，休息。同一批里的其他调用照常执行，但结果不会再交给你，"
        "所以只把不需要再看结果的最后消息和它放在一起；还要看结果的调用先单独发出。"
        "后台任务或答复还没回来也可以休息，它们回来时会叫醒你；"
        "新消息、到点的定时提醒和澄清卡片的答复同样会叫醒你。只要还有现在就能做的事，就继续做，不要休息。"
    ),
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}}


SESSION_REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": (
        "不填参数时只让自己休眠，分身继续工作，不通知父级。若还要看同批工具的结果，先不要休眠。"
        "可无限期休眠。若需要稍后重新判断，先用 builtin:reminders 安排唤醒。新消息和后台结果也会唤醒你。"
        "填写 target 时叫停直属分身及其全部下级，你自己继续工作。可用 reason 说明原因。"
        "叫停不能撤销已有影响。之后可用 send 询问或重新委派。"
    ),
    "parameters": {"type": "object", "additionalProperties": False, "properties": {
        "target": {"type": "string", "minLength": 1, "description": "自己直接委派的分身地址"},
        "reason": {"type": "string", "minLength": 1, "description": "叫停原因，仅与 target 一起填写"},
    }},
}}


def stopped_commands(events):
    """Only a parent stop invalidates earlier instructions, never natural rest."""
    cutoff = last_stop(events)
    if not cutoff:
        return frozenset()
    return frozenset(command.command_id for event in events
                     if event.sequence < cutoff and isinstance(event.payload, StepCommitted)
                     for command in event.payload.step.commands)


async def _rest(context, arguments):
    return {"ok": True, "code": "RESTING", "data": None}


def rest_binding() -> dict[str, ToolBinding]:
    return {REST: ToolBinding(_rest, decision_on_outcome=False, ends_step=True)}


async def recover_rest_attempts(journal, session_id: str) -> None:
    """只补交无参自主休眠。带目标的叫停要在整棵树恢复后逐个确认。"""
    events = await journal.snapshot(session_id)
    for item in replay(session_id, events).state.commands:
        if (
            item.phase is not CommandPhase.UNKNOWN
            or not isinstance(item.command.effect, InvokeTool)
            or item.command.effect.name != REST
            or argument_rejection(item.command.effect) is not None
            or item.command.effect.argument_dict()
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
