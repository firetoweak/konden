"""rest: the Bot declares it has nothing left to do and waits for something new to happen."""
from __future__ import annotations

from konden.runtime import (
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    EventDraft,
    InvokeTool,
    OutcomeStatus,
    StepCommitted,
    replay,
    utc_now,
)
from konden.runtime.dispatcher import ToolBinding
from konden.runtime.model import argument_rejection
from konden.runtime.state import last_stop

REST = "rest"
_DELIVERY = "同批发送明确未送达时，你会收到结果并可纠正。已送达或结果未知时不要自动重发。"
_PLAIN_TEXT = "普通正文不会送达用户或其他助手，需要发出的回复请先调用消息工具。"

REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": (
        _PLAIN_TEXT + "没有能继续的工作时休息，等待新消息或答复。同批调用照常执行，需要看到结果时先不休息。"
        + _DELIVERY
    ),
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}}


REVIEW_REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": _PLAIN_TEXT + "结束本次回顾，等待下次提醒、来信或回顾请求。有人等你答复时先用 send 回复。需要核实工具结果时先等结果。" + _DELIVERY,
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}}


DELEGATE_REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": _PLAIN_TEXT + "休息并等待新消息或后台结果。最终汇报可同批调用 send 和 rest。需要核实工具结果时先等结果。" + _DELIVERY,
    "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
}}


SESSION_REST_SCHEMA = {"type": "function", "function": {
    "name": REST,
    "description": (
        _PLAIN_TEXT + "不填参数时自己休息，已委派的任务继续。休息不会代你汇报。同批调用照常执行，需要看结果时先不要休息。"
        "新消息和后台结果会提醒你。若需要定时跟进，先加载 builtin:reminders 安排提醒。"
        "填写 target 时叫停你直接委派的分身及其下级分身，你自己继续工作。可用 reason 说明原因。"
        "叫停不能撤销已有影响。之后可用 send 向原地址追问，或明确要求继续工作。"
        + _DELIVERY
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
                occurred_at=utc_now(),
                causation_id=attempt.started_event_id,
            )
        )
