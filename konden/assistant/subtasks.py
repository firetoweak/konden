"""Subtask 委派、父子交流与回收。

子 Session 是普通独立 Session：同一套 create / advance / recover，自己的
Journal 与判定。父子关系只存在于 Assistant 侧，用因果事实表达，Runtime 不
增加 `parent_session_id` 或 `agent_type`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from konden.assistant.agent_messages import SEND_MESSAGE
from konden.assistant.context.prompt import SUBTASK_PROMPT
from konden.assistant.delivery import (
    USER_MESSAGE_SENT,
    emit_delivery,
)
from konden.assistant.host.ipc import ProcessFailure
from konden.assistant.rest import REST
from konden.runtime import (
    AgentRuntime,
    AttemptPhase,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    DeliveryConflictError,
    DomainFactCommitted,
    Event,
    InvokeTool,
    LeaseLostError,
    OutcomeStatus,
    StateProjector,
    StepCommitted,
    ToolBinding,
)
from konden.runtime.dispatcher import AttemptContext
from konden.runtime.events import DeliveryIdentity, EventDraft, UserMessageReceived
from konden.runtime.journal.api import Journal

DELEGATE = "start_subtask"
RECLAIM = "stop_subtask"
INSTRUCT = "instruct_subtask"
LIST_SUBTASKS = "list_subtasks"
FINISH = "finish_subtask"

TASK_FACT = "subtask.task"
INSTRUCTION_FACT = "subtask.instruction"
REPLY_FACT = "subtask.reply"
CLOSED_FACT = "subtask.closed"
RETURN_FACT = "subtask.return"
FINISH_REQUESTED = "subtask.finish_requested"
FINISH_PAUSE_REQUESTED = "subtask.finish_pause_requested"
FINISH_BLOCKED = "subtask.finish_blocked"

FACT_SOURCE = "subtask"


@dataclass(frozen=True, slots=True)
class DelegateIntent:
    command_id: str
    parent_session_id: str
    child_session_id: str
    task: str
    cwd: str | None = None
    handoff: str = ""
    parent_upto: int = 0


@dataclass(frozen=True, slots=True)
class Subtask:
    """A task shares its parent's files and may choose a starting directory."""
    child_session_id: str
    parent_session_id: str
    delegate_command_id: str
    task: str
    cwd: str | None = None
    handoff: str = ""
    parent_upto: int = 0


def child_session_id(parent_session_id: str, command_id: str) -> str:
    if type(parent_session_id) is not str or not parent_session_id:
        raise ValueError("parent Session id must be a non-empty str")
    if type(command_id) is not str or not command_id:
        raise ValueError("start_subtask command id must be a non-empty str")
    return f"{parent_session_id}/sub-{command_id}"


def task_fact_arguments(intent: DelegateIntent) -> dict[str, object]:
    return {
        "fact_type": TASK_FACT,
        "data": {
            "task": intent.task,
            "parent_session_id": intent.parent_session_id,
            "delegate_command_id": intent.command_id,
            "cwd": intent.cwd,
            "handoff": intent.handoff,
            "parent_upto": intent.parent_upto,
        },
        "delivery_id": f"{intent.command_id}:task",
        "source": FACT_SOURCE,
        "requests_decision": True,
    }


def _task_from_parts(
    child_id: str,
    data: Mapping[str, object],
    *,
    delivery_id: str,
    source: str,
    requests_decision: object,
) -> Subtask:
    """Parse self-written task identity; contract breaks raise, no field-set walls."""

    if source != FACT_SOURCE:
        raise ValueError("subtask task source 无效")
    if requests_decision is not True:
        raise ValueError("subtask task 必须请求首次决策")
    task = data["task"]
    parent_session_id = data["parent_session_id"]
    command_id = data["delegate_command_id"]
    if type(task) is not str or not task:
        raise ValueError("subtask 任务事实 task 无效")
    if type(parent_session_id) is not str or not parent_session_id:
        raise ValueError("subtask 任务事实 parent_session_id 无效")
    if type(command_id) is not str or not command_id:
        raise ValueError("subtask 任务事实 delegate_command_id 无效")
    if child_id != child_session_id(parent_session_id, command_id):
        raise ValueError("subtask task 的 child identity 与 start_subtask Command 不一致")
    if delivery_id != f"{command_id}:task":
        raise ValueError("subtask task delivery identity 无效")
    cwd = data["cwd"]
    if cwd is not None and (type(cwd) is not str or not cwd.strip()):
        raise ValueError("cwd 必须是非空 string|null")
    handoff, parent_upto = data["handoff"], data["parent_upto"]
    if type(handoff) is not str or type(parent_upto) is not int or parent_upto < 0:
        raise ValueError("subtask handoff/source 无效")
    return Subtask(child_id, parent_session_id, command_id, task, cwd, handoff, parent_upto)



def task_from_arguments(
    child_id: str,
    arguments: Mapping[str, object],
) -> Subtask:
    if arguments["fact_type"] != TASK_FACT:
        raise ValueError("subtask task fact_type 无效")
    return _task_from_parts(
        child_id,
        arguments["data"],
        delivery_id=arguments["delivery_id"],
        source=arguments["source"],
        requests_decision=arguments["requests_decision"],
    )


def return_data(
    child_session_id: str,
    *,
    failure: str | None,
    reason: str | None = None,
) -> dict[str, object]:
    return {
        "child_session_id": child_session_id,
        "failure": failure,
        "reason": reason,
    }


def closed_arguments(
    session_id: str,
    data: Mapping[str, object],
) -> dict[str, object]:
    """Only failures wake the parent; it already knows its own close decision."""

    return {
        "fact_type": CLOSED_FACT,
        "data": dict(data),
        "delivery_id": f"{session_id}:closed",
        "source": FACT_SOURCE,
        "requests_decision": data["failure"] is not None,
    }


def instruction_arguments(parent_session_id: str, command_id: str, text: str) -> dict[str, object]:
    return {
        "fact_type": INSTRUCTION_FACT,
        "data": {"parent_session_id": parent_session_id, "text": text},
        "delivery_id": f"{command_id}:instruction",
        "source": FACT_SOURCE,
        "requests_decision": True,
    }


def reply_arguments(child_id: str, command_id: str, text: str, *, finished: bool = False) -> dict[str, object]:
    return {
        "fact_type": REPLY_FACT,
        "data": {"child_session_id": child_id, "text": text, "finished": finished},
        "delivery_id": f"{child_id}:{command_id}:reply",
        "source": FACT_SOURCE,
        "requests_decision": True,
    }


def instructed_result(child_id: str) -> dict[str, object]:
    return {"ok": True, "code": "SUBTASK_INSTRUCTED", "data": {"child_session_id": child_id}}


def child_finished_result(child_id: str) -> dict[str, object]:
    return {"ok": False, "code": "CHILD_FINISHED", "data": {"child_session_id": child_id},
            "error": "子任务的协作已结束，不能追加指令。需要时重新 start_subtask。"}


def _return_event(events: Sequence[Event]) -> Event | None:
    return next(
        (
            event
            for event in events
            if isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type == RETURN_FACT
        ),
        None,
    )


def project_returned(events: Sequence[Event]) -> bool:
    return _return_event(events) is not None


def project_finish(events: Sequence[Event]) -> Mapping[str, object] | None:
    pending = None
    for event in events:
        payload = event.payload
        if isinstance(payload, DomainFactCommitted):
            if payload.fact_type == FINISH_REQUESTED:
                pending = payload.data
            elif (payload.fact_type == FINISH_PAUSE_REQUESTED and pending is not None
                  and payload.data["command_id"] == pending["command_id"]):
                pending = {**pending, "resume_on_block": False}
            elif (payload.fact_type == FINISH_BLOCKED and pending is not None
                  and payload.data["command_id"] == pending["command_id"]):
                pending = None
    return pending


def project_finish_paused(events: Sequence[Event]) -> bool:
    paused = False
    for event in events:
        payload = event.payload
        if isinstance(payload, UserMessageReceived):
            paused = False
        elif isinstance(payload, DomainFactCommitted):
            if payload.fact_type == FINISH_BLOCKED:
                paused = payload.data.get("resume_on_block") is False
            elif payload.fact_type == INSTRUCTION_FACT:
                paused = False
    return paused


def _delegated_result(child_id: str) -> dict[str, object]:
    return {"ok": True, "code": "DELEGATED", "data": {"child_session_id": child_id}}


async def persist_return(
    journal: Journal,
    session_id: str,
    data: Mapping[str, object],
) -> Event:
    """Write subtask.return once. The first durable fact wins."""

    existing = _return_event(await journal.snapshot(session_id))
    if existing is not None:
        return existing
    try:
        result = await journal.accept_delivery(
            EventDraft(
                event_id=f"event_{uuid4().hex}",
                session_id=session_id,
                payload=DomainFactCommitted(RETURN_FACT, dict(data)),
                occurred_at=datetime.now(UTC),
                delivery=DeliveryIdentity(FACT_SOURCE, f"{session_id}:return"),
            )
        )
    except DeliveryConflictError:
        existing = _return_event(await journal.snapshot(session_id))
        if existing is None:
            raise
        return existing
    return result.event


async def record_unexpected_return(journal: Journal, session_id: str, error: Exception):
    """Persist the failure without needing an assembled Assistant or an IPC reader."""
    if isinstance(error, LeaseLostError):
        return None
    parent = project_parent(await journal.snapshot(session_id))
    if parent is None:
        return None
    returned = await persist_return(
        journal,
        session_id,
        return_data(
            session_id,
            failure=ProcessFailure.capture(error).render(),
        ),
    )
    return parent, closed_arguments(session_id, returned.payload.data)


async def record_interrupted_return(journal: Journal, session_id: str) -> None:
    """新 Worker 独占接管后，把未完成调用作为中断事实交回父会话。"""
    events = await journal.snapshot(session_id)
    if project_parent(events) is None or _return_event(events) is not None or project_finish(events) is not None:
        return
    state = StateProjector().project(session_id, events).state
    closing_cutoff = max((event.sequence for event in events
        if isinstance(event.payload, DomainFactCommitted) and event.payload.fact_type == FINISH_REQUESTED), default=0)
    positions = {event.event_id: event.sequence for event in events}
    if not any(command.phase is CommandPhase.UNKNOWN
               and command.attempts[-1].phase is AttemptPhase.ORPHANED
               and not (isinstance(command.command.effect, InvokeTool) and command.command.effect.name == FINISH)
               and positions[command.attempts[-1].started_event_id] > closing_cutoff
               for command in state.commands):
        return
    await persist_return(
        journal,
        session_id,
        return_data(
            session_id,
            failure="子任务执行中断，存在未取得结果的操作。需要时重新 start_subtask。",
        ),
    )


CHILD_BUILTIN_TOOL_NAMES = frozenset(
    {
        "glob",
        "grep",
        "read_file",
        "read_content",
        "find_history",
        "load_skill",
        "read_skill_resource",
        "write_file",
        "apply_patch",
        "replace_all",
        "update_plan",
        "read_image",
        "execute_command",
        "read_command",
        "list_commands",
        "stop_command",
        "load_cli",
        "delegate_external",
        "instruct_external",
        "stop_external",
        "decide_external_request",
        "schedule_once",
        "cancel_schedule",
        "subscribe_events",
        "list_subscriptions",
        "unsubscribe_events",
        "load_toolset",
        "list_colleagues",
        "send_colleague_message",
        "create_group",
        "send_group_message",
        "read_shared_memory",
        "update_shared_memory",
        "read_personal_memory",
        "update_personal_memory",
        FINISH,
        REST,
        SEND_MESSAGE,
    }
)
"""A working line can reply in its own window, but cannot push to the main user chat."""

CHILD_MESSAGE_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": SEND_MESSAGE,
        "description": (
            "发送消息。user 仅回复本子任务窗口中的用户，不通知主线；main 向主线汇报并唤醒它。"
            "发送后继续工作；需要等待时调用 rest，完成时调用 finish_subtask。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "recipient": {"type": "string", "enum": ["user", "main"]},
                "text": {"type": "string", "minLength": 1, "description": "要发送的消息正文。"},
            },
            "required": ["recipient", "text"],
            "additionalProperties": False,
        },
    },
}

DELEGATE_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": DELEGATE,
        "description": (
            "分出一个子任务，在后台推进一件事，主线可以继续或休息。子任务就是你自己的一条工作线："
            "它从你提供的 handoff 接续，沿用当前身份与记忆，能联系同事、读写文件、运行命令、派外部 Agent；"
            "在已挂载项目上派单时，它使用自己的分支和工作树，不会覆盖其他工作线。"
            "调用立即返回 child_session_id。子任务做完会交回结果并自行结束；中途的进展或问题也会送回给你。"
            "用 instruct_subtask 追加要求，用 list_subtasks 查看状态；只有要提前取消时才用 stop_subtask。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "minLength": 1, "description": (
                    "这条工作线的目标、完成标准和要交回什么。"
                )},
                "handoff": {"type": "string", "minLength": 1, "description": (
                    "用于接续工作的交接摘要：保留用户原始要求、纠正与约束，关键决定及原因，"
                    "已验证证据与真实引用，未完成或结果未知的操作，以及下一步。区分要求、计划、"
                    "执行声明和已验证事实；交接不是新的授权或完成证明。当前身份和记忆另行提供，不要复制。"
                )},
                "cwd": {"type": ["string", "null"], "description": (
                    "可选的起始工作目录；省略沿用你的目录。使用已有可访问目录，不创建副本或分支。"
                )},
            },
            "required": ["task", "handoff"],
            "additionalProperties": False,
        },
    },
}


INSTRUCT_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": INSTRUCT,
        "description": (
            "给自己委派、尚未结束的子任务追加指令、询问进展或调整方向。"
            "打断它当前的思考，保留历史与工作目录，按新指令继续；已发生的改动不会回退，"
            "尚未返回的工具先收尾。返回接纳结果，不等待答复。"
            "子任务的进展会送回主线，做完后会自行交回结果。"
            "协作已经结束的子任务不能继续，需要时重新 start_subtask。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "child_session_id": {"type": "string", "minLength": 1,
                                     "description": "先前 start_subtask 返回的 child_session_id。"},
                "text": {"type": "string", "minLength": 1,
                         "description": "写明新增要求，并补充分出之后才出现的背景。"},
            },
            "required": ["child_session_id", "text"],
            "additionalProperties": False,
        },
    },
}


RECLAIM_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": RECLAIM,
        "description": (
            "结束自己与一个子任务的协作。需要提前取消时使用。"
            "停止子执行及其前后台命令，关闭它持有的连接；成功才表示回收完成，历史与文件改动保留。结束后需要重新 start_subtask。"
            "重复结束同一个子任务没有效果。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "child_session_id": {
                    "type": "string",
                    "description": (
                        "要收回的子任务，来自先前 start_subtask 返回的 child_session_id。"
                    ),
                },
                "reason": {
                    "type": "string",
                    "description": "为何收回，供后续判断阅读。",
                },
            },
            "required": ["child_session_id"],
        },
    },
}


FINISH_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": FINISH,
        "description": (
            "结束这条工作线：停止命令与外部执行、安全解除工作树，再把结果交回主线一次。"
            "代码须提交并由主线验收、合入项目集成分支；有未提交或未落地成果时会保留工作树并说明阻碍，处理后可重试。"
            "返回正在结束只表示开始收尾，成功结束后才会向主线交回最终结果。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "result": {"type": "string", "minLength": 1, "description": (
                    "结论、关键证据和位置（分支、提交、文件），以及没有验证的部分。"
                )},
            },
            "required": ["result"],
            "additionalProperties": False,
        },
    },
}


LIST_SUBTASKS_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": LIST_SUBTASKS,
        "description": "查看自己委派的子任务及其当前状态：creating（创建中）、running（正在执行）、waiting（等待消息）、closed（协作结束）、failed（执行失败）。状态不代表任务完成程度；需要进展时直接用 instruct_subtask 询问。",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
}


def project_delegate_intents(
    events: Sequence[Event],
) -> tuple[DelegateIntent, ...]:
    """从父 Step 已提交的 start_subtask Command 派生全部 child identity。"""

    intents: list[DelegateIntent] = []
    for event in events:
        payload = event.payload
        if not isinstance(payload, StepCommitted):
            continue
        for command in payload.step.commands:
            effect = command.effect
            if isinstance(effect, InvokeTool) and effect.name == DELEGATE:
                arguments = effect.argument_dict()
                task = arguments.get("task")
                handoff = arguments.get("handoff")
                if type(task) is not str or not task.strip() or type(handoff) is not str or not handoff.strip():
                    continue
                intents.append(
                    DelegateIntent(
                        command.command_id,
                        event.session_id,
                        child_session_id(event.session_id, command.command_id),
                        task.strip(),
                        arguments.get("cwd"),
                        handoff,
                        event.sequence,
                    )
                )
    return tuple(intents)


def project_delegations(events: Sequence[Event]) -> tuple[str, ...]:
    """父 Session 已提交的有效 start_subtask Command 所确定的 child ids。"""

    return tuple(intent.child_session_id for intent in project_delegate_intents(events))


def project_failed_delegations(events: Sequence[Event]) -> frozenset[str]:
    """已经得到确定失败 Outcome 的 start_subtask；unknown 不在这里。"""

    by_command = {
        intent.command_id: intent for intent in project_delegate_intents(events)
    }
    failed: set[str] = set()

    for event in events:
        payload = event.payload
        if not isinstance(payload, CommandOutcomeReceived):
            continue
        intent = by_command.get(payload.command_id)
        if intent is None:
            continue
        if payload.outcome.status is not OutcomeStatus.SUCCEEDED:
            failed.add(intent.child_session_id)
            continue
        value = payload.outcome.value
        if not isinstance(value, Mapping) or type(value.get("ok")) is not bool:
            raise ValueError("start_subtask outcome 必须是带 ok 的 object")
        if value["ok"] is False:
            if type(value["code"]) is not str or not value["code"]:
                raise ValueError("start_subtask failure outcome code 无效")
            if type(value["error"]) is not str or not value["error"]:
                raise ValueError("start_subtask failure outcome error 无效")
            failed.add(intent.child_session_id)
            continue
        if value["code"] != "DELEGATED":
            raise ValueError("start_subtask success outcome code 无效")
    return frozenset(failed)


def project_task(events: Sequence[Event]) -> Subtask | None:
    """从子 Journal 读取唯一的委派身份（与 task_from_arguments 共用解析）。"""

    tasks = [
        event
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == TASK_FACT
    ]
    if not tasks:
        return None
    if len(tasks) != 1:
        raise ValueError("subtask Journal 必须只有一条 task 事实")
    event = tasks[0]
    delivery = event.delivery
    if delivery is None:
        raise ValueError("subtask task delivery identity 无效")
    return _task_from_parts(
        event.session_id,
        event.payload.data,
        delivery_id=delivery.delivery_id,
        source=delivery.source,
        requests_decision=event.payload.requests_decision,
    )


def project_parent(events: Sequence[Event]) -> str | None:
    """从一条 Session 自己的 Journal 判断它是不是子 Session。"""

    task = project_task(events)
    return None if task is None else task.parent_session_id


def project_pending(events: Sequence[Event]) -> frozenset[str]:
    """父已委派且尚未结束协作的子 Session。"""

    return (
        frozenset(project_delegations(events))
        - project_failed_delegations(events)
        - project_reclaimed(events)
    )


@dataclass(frozen=True, slots=True)
class UnreportedChildReturn:
    """本线 Journal 还没有回收事实，但子会话自己已经写下终局。"""

    command_id: str
    child_session_id: str
    failure: str | None
    reason: str | None


def project_unreported_returns(
    events: Sequence[Event],
    returns_by_child: Mapping[str, Mapping[str, object]],
) -> tuple[UnreportedChildReturn, ...]:
    """待回收集合里，子 Journal 已经有回传的那些。"""

    intents = {
        intent.child_session_id: intent for intent in project_delegate_intents(events)
    }
    found: list[UnreportedChildReturn] = []
    for child_id in project_pending(events):
        data = returns_by_child.get(child_id)
        if data is None:
            continue
        intent = intents[child_id]
        found.append(
            UnreportedChildReturn(
                intent.command_id,
                child_id,
                data["failure"],
                data["reason"],
            )
        )
    return tuple(sorted(found, key=lambda item: item.command_id))


def project_reclaimed(events: Sequence[Event]) -> frozenset[str]:
    """父 Session 已经收到结束通知的子 Session。"""

    reclaimed: set[str] = set()
    for event in events:
        payload = event.payload
        if (
            not isinstance(payload, DomainFactCommitted)
            or payload.fact_type != CLOSED_FACT
        ):
            continue
        data = payload.data
        if not isinstance(data, Mapping):
            raise ValueError("subtask 回收事实 data 无效")
        reclaimed.add(data["child_session_id"])
    return frozenset(reclaimed)


class SubtaskTools:
    """委派、父子交流、回收，以及子 Session 的策略边界。"""

    def __init__(self, output_sink=None) -> None:
        self._runtime: AgentRuntime | None = None
        self._transport = None
        self._parents: dict[str, str] = {}
        self._returned: set[str] = set()
        self._output_sink = output_sink

    def attach(self, runtime: AgentRuntime, transport) -> None:
        self._runtime = runtime
        self._transport = transport

    def is_subtask(self, session_id: str) -> bool:
        return session_id in self._parents

    def has_returned(self, session_id: str) -> bool:
        return session_id in self._returned

    def tool_names(self, session_id: str) -> frozenset[str] | None:
        """本 Session 允许出现的工具名；None 表示不设限。"""

        if not self.is_subtask(session_id):
            return None
        return CHILD_BUILTIN_TOOL_NAMES

    def system_prompt(self, session_id: str) -> str | None:
        if not self.is_subtask(session_id):
            return None
        return SUBTASK_PROMPT

    def schemas(self, session_id: str, events: Sequence[Event]) -> list[dict[str, object]]:
        if self.is_subtask(session_id):
            return [FINISH_SCHEMA, CHILD_MESSAGE_SCHEMA]
        if project_pending(events):
            return [DELEGATE_SCHEMA, INSTRUCT_SCHEMA, LIST_SUBTASKS_SCHEMA, RECLAIM_SCHEMA]
        return [DELEGATE_SCHEMA]

    def bindings(self) -> dict[str, ToolBinding]:
        return {
            DELEGATE: ToolBinding(self._delegate, decision_on_outcome=False),
            INSTRUCT: ToolBinding(self._instruct_command),
            RECLAIM: ToolBinding(self._reclaim_command),
            LIST_SUBTASKS: ToolBinding(self._list_subtasks),
            FINISH: ToolBinding(self._finish_command),
        }

    async def _finish_command(self, context: AttemptContext, arguments: Mapping[str, object]):
        if not self.is_subtask(context.session_id):
            return {"ok": False, "code": "NOT_A_SUBTASK", "error": "只有子任务可以交回结果。"}
        result = arguments.get("result")
        if set(arguments) != {"result"} or type(result) is not str or not result.strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "需要非空的 result。"}
        return await self._transport("finish_child", context.session_id, {
            "command_id": context.command_id, "text": result.strip(),
        })

    async def note_returned(self, session_id: str) -> bool:
        """A child with subtask.return has no more work. Do not wake it."""

        if session_id in self._returned:
            return True
        if _return_event(await self._require_runtime().snapshot(session_id)) is None:
            return False
        self._returned.add(session_id)
        return True

    def message_binding(self):
        return {SEND_MESSAGE: ToolBinding(self._send_message, decision_on_outcome=True)}

    async def _send_message(self, context: AttemptContext, arguments: Mapping[str, object]):
        recipient, text = arguments.get("recipient"), arguments.get("text")
        if (set(arguments) != {"recipient", "text"} or recipient not in ("user", "main")
                or type(text) is not str or not text.strip()):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "recipient 必须为 user 或 main，text 必须为非空字符串。"}
        identity = context.command_id
        if recipient == "main":
            result = await self.send_reply(context, text)
            if not result["ok"]:
                return result
            code = "MAIN_MESSAGE_SENT"
        else:
            await self._require_runtime().receive_domain_fact(
                context.session_id, USER_MESSAGE_SENT, {"text": text}, source=SEND_MESSAGE, delivery_id=identity,
            )
            if self._output_sink is not None:
                await emit_delivery(self._output_sink, context.session_id, identity, text)
            code = "USER_MESSAGE_SENT"
        return {"ok": True, "code": code, "data": {"message_id": identity, "recipient": recipient}}

    async def send_reply(self, context, text):
        return await self._transport("child_message", context.session_id, {
            "command_id": context.command_id, "text": text,
        })

    async def _list_subtasks(self, context, arguments):
        if arguments:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "此工具不接受参数。"}
        return await self._transport("list_subtasks", context.session_id, {})

    async def rehydrate(self, session_id: str) -> tuple[str, ...]:
        """重启后认回父子关系，并唤醒还没回收的子 Session。

        `_parents` 是进程内的可丢弃缓存。不重建它，重启后的子 Session 会
        失去能力边界，未回收的委派也再没有人推进。恢复的可能是父，也可能
        直接就是某个子，两个方向都要认得出来。
        """

        runtime = self._require_runtime()
        events = await runtime.snapshot(session_id)
        parent_session_id = project_parent(events)
        if parent_session_id is not None:
            self._parents[session_id] = parent_session_id
            for event in events:
                if (
                    isinstance(event.payload, DomainFactCommitted)
                    and event.payload.fact_type == RETURN_FACT
                ):
                    self._returned.add(session_id)
                    await self._transport(
                        "fact",
                        parent_session_id,
                        closed_arguments(session_id, event.payload.data),
                    )
            return ()
        pending_ids = project_pending(events)
        intents = project_delegate_intents(events)
        state = await runtime.state(session_id)
        commands = {
            command.command.command_id: command for command in state.commands
        }
        pending: list[str] = []
        for intent in intents:
            self._parents[intent.child_session_id] = intent.parent_session_id
            command = commands[intent.command_id]
            if command.phase is CommandPhase.UNKNOWN:
                await self._transport(
                    "create_child",
                    intent.child_session_id,
                    task_fact_arguments(intent),
                )
                attempt = command.attempts[-1]
                await runtime.dispatcher.accept_outcome(
                    session_id,
                    intent.command_id,
                    attempt.attempt_id,
                    attempt.started_event_id,
                    CommandOutcome(
                        OutcomeStatus.SUCCEEDED,
                        value=_delegated_result(intent.child_session_id),
                    ),
                )
            if intent.child_session_id not in pending_ids:
                continue
            pending.append(intent.child_session_id)
            if command.phase is CommandPhase.TERMINAL:
                await self._transport("resume", intent.child_session_id, {})
        return tuple(pending)

    async def on_failed(self, session_id: str, message: str) -> None:
        """子 Session 撞上已识别的失败，也是一种终局。

        失败不会让它静止，不回收父就一直等，待回收集合永远清不空。
        失败原文原样交给父：父是 Judge，重试还是换路由它判断，这里不改写、
        不降级成「无产出」。
        """

        await self._reclaim_failure(session_id, message)

    async def _reclaim_failure(self, session_id: str, message: str) -> None:
        parent_session_id = await self._resolve_parent(session_id)
        if parent_session_id is None:
            return
        await self._reclaim(
            session_id,
            parent_session_id,
            failure=message,
        )

    async def _resolve_parent(self, session_id: str) -> str | None:
        parent_session_id = self._parents.get(session_id)
        if parent_session_id is not None:
            return parent_session_id
        parent_session_id = project_parent(
            await self._require_runtime().snapshot(session_id)
        )
        if parent_session_id is not None:
            self._parents[session_id] = parent_session_id
        return parent_session_id

    async def _reclaim(
        self,
        session_id: str,
        parent_session_id: str,
        *,
        failure: str | None,
        reason: str | None = None,
    ) -> None:
        """把一个子 Session 的终局交回父。一个子最多回收一次。

        回收事实只记这个子自己的终局。「还差谁」是派生值，由父在决策时从自己
        已冻结的事实里投影；冻进事实就要求两个并行的子在父维度串行读写。
        已经有终局时沿用先写入的那条，包括父结束协作与子执行失败的竞态。
        """

        returned = await persist_return(
            self._require_runtime()._journal,
            session_id,
            return_data(
                session_id,
                failure=failure,
                reason=reason,
            ),
        )
        await self._transport(
            "fact",
            parent_session_id,
            closed_arguments(session_id, returned.payload.data),
        )
        self._returned.add(session_id)

    async def _reclaim_command(
        self,
        context: AttemptContext,
        arguments: Mapping[str, object],
    ) -> dict[str, object]:
        if self.is_subtask(context.session_id):
            return {
                "ok": False,
                "code": "RECLAIM_NOT_ALLOWED",
                "data": {"session_id": context.session_id},
                "error": "子任务不能收回其他子任务",
            }
        child_session_id = arguments.get("child_session_id")
        if type(child_session_id) is not str or not child_session_id.strip():
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "data": {"child_session_id": child_session_id},
                "error": "child_session_id 必须是非空字符串",
            }
        child_session_id = child_session_id.strip()
        reason = arguments.get("reason")
        if reason is not None and type(reason) is not str:
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "data": {"reason": reason},
                "error": "reason 必须是字符串",
            }
        reason_value = reason.strip() if type(reason) is str and reason.strip() else None
        events = await self._require_runtime().snapshot(context.session_id)
        if (
            child_session_id not in project_delegations(events)
            or child_session_id in project_failed_delegations(events)
        ):
            return {
                "ok": False,
                "code": "UNKNOWN_CHILD",
                "data": {"child_session_id": child_session_id},
                "error": "不是当前会话委派的子任务",
            }
        if child_session_id in project_reclaimed(events):
            return {
                "ok": True,
                "code": "ALREADY_RECLAIMED",
                "data": {"child_session_id": child_session_id},
            }
        result = await self._transport(
            "reclaim_child",
            child_session_id,
            {
                "parent_session_id": context.session_id,
                "reason": reason_value,
                "command_id": context.command_id,
            },
        )
        if result is not None and not result["ok"]:
            return result
        return {
            "ok": True,
            "code": "RECLAIMED",
            "data": {"child_session_id": child_session_id},
        }

    async def _instruct_command(self, context: AttemptContext, arguments: Mapping[str, object]):
        if self.is_subtask(context.session_id):
            return {"ok": False, "code": "INSTRUCT_NOT_ALLOWED", "error": "子任务不能指挥其他子任务。"}
        child_id = arguments.get("child_session_id")
        text = arguments.get("text")
        if (set(arguments) != {"child_session_id", "text"}
                or type(child_id) is not str or not child_id.strip()
                or type(text) is not str or not text.strip()):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "需要非空的 child_session_id 和 text。"}
        child_id, text = child_id.strip(), text.strip()
        events = await self._require_runtime().snapshot(context.session_id)
        if child_id not in project_delegations(events) or child_id in project_failed_delegations(events):
            return {"ok": False, "code": "UNKNOWN_CHILD", "error": "不是当前会话委派的子任务。"}
        return await self._transport("instruct_child", child_id, {
            "parent_session_id": context.session_id, "command_id": context.command_id, "text": text,
        })

    async def recover_messages(self, session_id: str) -> None:
        """Replay known instructions and child speech with their original identity."""
        runtime = self._require_runtime()
        state = await runtime.state(session_id)
        for command in state.commands:
            name = command.command.effect.name
            if command.phase is not CommandPhase.UNKNOWN:
                continue
            if name != INSTRUCT and not (name == SEND_MESSAGE and self.is_subtask(session_id)):
                continue
            attempt = command.attempts[-1]
            context = AttemptContext(session_id, command.command.command_id, attempt.attempt_id, len(command.attempts))
            arguments = command.command.effect.argument_dict()
            if name == INSTRUCT:
                result = await self._instruct_command(context, arguments)
            else:
                result = await self._send_message(context, arguments)
            await runtime.dispatcher.accept_outcome(
                session_id, command.command.command_id, attempt.attempt_id, attempt.started_event_id,
                CommandOutcome(OutcomeStatus.SUCCEEDED, value=result),
            )

    async def _delegate(
        self,
        context: AttemptContext,
        arguments: Mapping[str, object],
    ) -> dict[str, object]:
        task = arguments.get("task")
        if type(task) is not str or not task.strip():
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "data": {"task": task},
                "error": "task 必须是非空字符串",
            }
        if self.is_subtask(context.session_id):
            return {
                "ok": False,
                "code": "DELEGATION_NOT_ALLOWED",
                "data": {"session_id": context.session_id},
                "error": "子任务不能再委派",
            }
        cwd = arguments.get("cwd")
        if cwd is not None and (type(cwd) is not str or not cwd.strip()):
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "cwd 必须是非空字符串"}
        handoff = arguments.get("handoff")
        if type(handoff) is not str or not handoff.strip():
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": "请提供用于接续工作的 handoff。"}
        events = await self._require_runtime().snapshot(context.session_id)
        intent, = (item for item in project_delegate_intents(events) if item.command_id == context.command_id)
        result = await self._transport("create_child", intent.child_session_id, task_fact_arguments(intent))
        if not result["ok"]:
            return result
        return _delegated_result(intent.child_session_id)

    def _require_runtime(self) -> AgentRuntime:
        if self._runtime is None:
            raise RuntimeError("SubtaskTools 尚未绑定 Runtime")
        return self._runtime
