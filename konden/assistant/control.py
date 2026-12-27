"""按工具调用提交控制提案；人的决定与执行结果独立交付。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from konden.assistant.rest import stopped_commands
from konden.mcp.approval import CONFIGURATION_TOOLS, with_user_credentials
from konden.mcp.errors import McpInputError
from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    DomainFactCommitted,
    Event,
    EventDraft,
    InvokeTool,
    OutcomeStatus,
    StepCommitted,
    ToolBinding,
    replay,
    utc_now,
)
from konden.runtime.json_values import thaw_value
from konden.runtime.projections import turn_notice_current
from konden.tools.control import (
    ControlApprovalExecution,
    ControlApprovalProposal,
    ControlOperation,
    ControlPreparationFailure,
)
from konden.tools.executor import normalize_tool_result
from konden.tools.spec import ToolArgumentsError

CONTROL_SOURCE = "assistant.control"
CONTROL_PROPOSED = "assistant.control.proposed"
CONTROL_APPROVED = "assistant.control.approved"
CONTROL_REJECTED = "assistant.control.rejected"
CONTROL_EXECUTION_STARTED = "assistant.control.execution_started"
CONTROL_SUCCEEDED = "assistant.control.succeeded"
CONTROL_FAILED = "assistant.control.failed"

CONTROL_FACTS = frozenset(
    {
        CONTROL_PROPOSED,
        CONTROL_APPROVED,
        CONTROL_REJECTED,
        CONTROL_EXECUTION_STARTED,
        CONTROL_SUCCEEDED,
        CONTROL_FAILED,
    }
)
_TERMINAL_FACTS = frozenset({CONTROL_REJECTED, CONTROL_SUCCEEDED, CONTROL_FAILED})


class ControlDecisionConflict(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ControlApprovalRequest:
    id: str
    command_id: str
    tool: str
    action: str
    payload: Mapping[str, object]
    summary: str
    risk: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))

    @property
    def credential_transport(self):
        return self.payload.get("transport") if self.tool in CONFIGURATION_TOOLS else None

    @property
    def credential_requirement(self):
        return self.payload.get("credential_requirement") if self.credential_transport else None

    def with_credentials(self, credentials):
        if not self.credential_transport:
            raise ControlDecisionConflict("该操作不接受凭据。")
        try:
            return replace(self, payload=with_user_credentials(self.payload, credentials))
        except McpInputError as error:
            raise ControlDecisionConflict(str(error)) from None


@dataclass(frozen=True, slots=True)
class ControlApprovalView:
    request_id: str
    summary: str
    risk: str


@dataclass(frozen=True, slots=True)
class ControlOutcome:
    fact_type: str
    data: Mapping[str, object]
    delivery_id: str
    requests_decision: bool


@dataclass(frozen=True, slots=True)
class ControlState:
    request: ControlApprovalRequest
    phase: str = "proposed"
    execution_id: str | None = None
    message: str | None = None
    data: Mapping[str, object] | None = None
    needs_credentials: bool = False

    def for_model(self) -> dict[str, object]:
        statuses = {
            "proposed": "正在等待用户决定；尚未执行。不用重复提交，也不用等待。",
            "approved": "用户已批准该操作，执行结果会单独送达。",
            "execution_started": "该操作已开始。如果缺少结果，重试前先读回实际状态。",
            "rejected": "用户已拒绝该操作，尚未执行。",
            "stopped": "原工作已被叫停，这项操作已失效，没有执行。",
            "succeeded": "该操作已完成。",
            "failed": "该操作执行失败。",
        }
        result = {
            "tool": self.request.tool,
            "summary": self.request.summary,
            "risk": self.request.risk,
            "status": statuses[self.phase],
        }
        if self.message is not None:
            result["message"] = self.message
        if self.data is not None:
            result["data"] = thaw_value(self.data)
        return result

    @property
    def unknown_message(self) -> str:
        return f"控制操作「{self.request.summary}」的执行结果未知，不会自动重试。重试前先读回实际状态。"


@dataclass(frozen=True, slots=True)
class ControlProjection:
    states: tuple[ControlState, ...]

    def get(self, request_id: str) -> ControlState | None:
        return next(
            (state for state in self.states if state.request.id == request_id), None
        )


def request_id_for(command_id: str) -> str:
    return f"control-request-{command_id}"


def execution_id_for(request_id: str) -> str:
    return f"control-execution-{request_id}"


def _require_str(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{label} 必须是非空字符串")
    return value


def _request_from_fact(data: dict[str, object]) -> ControlApprovalRequest:
    payload = data["payload"]
    if type(payload) is not dict:
        raise ValueError("控制提案事实 payload 必须是 object")
    return ControlApprovalRequest(
        id=_require_str(data["request_id"], "控制 request_id"),
        command_id=_require_str(data["command_id"], "控制 command_id"),
        tool=_require_str(data["tool"], "控制 tool"),
        action=_require_str(data["action"], "控制 action"),
        payload=payload,
        summary=_require_str(data["summary"], "控制 summary"),
        risk=_require_str(data["risk"], "控制 risk"),
    )


def project_control(events: Sequence[Event]) -> ControlProjection:
    states: dict[str, ControlState] = {}
    commands = {}
    for event in events:
        payload = event.payload
        if isinstance(payload, StepCommitted):
            metadata = thaw_value(payload.decision_metadata)
            if metadata is not None and "control_request" in metadata:
                raise ValueError("不支持 Step 元数据中的旧格式控制请求")
            commands.update((c.command_id, c) for c in payload.step.commands)
        if not isinstance(payload, DomainFactCommitted):
            continue
        fact_type = payload.fact_type
        if fact_type not in CONTROL_FACTS:
            if fact_type.startswith(f"{CONTROL_SOURCE}."):
                raise ValueError(f"未知控制事实: {fact_type}")
            continue
        if payload.requests_decision is not (fact_type in _TERMINAL_FACTS):
            raise ValueError(f"{fact_type} requests_decision 无效")
        data = thaw_value(payload.data)
        if type(data) is not dict:
            raise ValueError(f"{fact_type} data 必须是 object")
        request_id = _require_str(data["request_id"], "控制 request_id")
        if fact_type == CONTROL_PROPOSED:
            request = _request_from_fact(data)
            command = commands[request.command_id]
            if (
                request.id != request_id_for(request.command_id)
                or not isinstance(command.effect, InvokeTool)
                or command.effect.name != request.tool
            ):
                raise ValueError("控制提案与原工具调用不匹配")
            if request_id in states:
                raise ValueError(f"重复控制请求: {request_id}")
            states[request_id] = ControlState(request)
            continue
        state = states[request_id]
        if data["action"] != state.request.action:
            raise ValueError("控制事实 action 与提案不匹配")
        phase = fact_type.removeprefix(f"{CONTROL_SOURCE}.")
        allowed = {
            "proposed": {"approved", "rejected"},
            "approved": {"execution_started"},
            "execution_started": {"succeeded", "failed"},
        }
        if phase not in allowed.get(state.phase, set()):
            raise ValueError(f"控制状态迁移无效: {request_id} {state.phase} -> {phase}")
        updated = replace(state, phase=phase)
        if phase == "approved":
            updated = replace(updated, needs_credentials=data.get("needs_credentials", False))
        if phase in {"execution_started", "succeeded", "failed"}:
            if data["execution_id"] != execution_id_for(request_id):
                raise ValueError("控制 execution_id 不是由 request_id 确定性派生")
            updated = replace(updated, execution_id=data["execution_id"])
        if fact_type in _TERMINAL_FACTS:
            if type(data["data"]) is not dict:
                raise ValueError("控制结果 data 必须是 object")
            updated = replace(
                updated,
                message=_require_str(data["message"], "控制 message"),
                data=data["data"],
            )
        states[request_id] = updated
    stopped = stopped_commands(events)
    return ControlProjection(tuple(
        replace(state, phase="stopped")
        if state.phase in {"proposed", "approved"} and state.request.command_id in stopped
        else state for state in states.values()
    ))


def project_pending_approvals(
    events: Sequence[Event],
) -> tuple[ControlApprovalRequest, ...]:
    return tuple(
        state.request
        for state in project_control(events).states
        if state.phase == "proposed"
    )


def pending_approval_views(events: Sequence[Event]) -> tuple[ControlApprovalView, ...]:
    return tuple(
        ControlApprovalView(r.id, r.summary, r.risk)
        for r in project_pending_approvals(events)
    )


def project_control_message(events: Sequence[Event]) -> str | None:
    unknown = [
        state.unknown_message
        for state in project_control(events).states
        if state.phase == "execution_started"
    ]
    if unknown:
        return "\n".join(unknown)
    for event in reversed(events):
        if (
            isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type in _TERMINAL_FACTS
        ):
            return (
                event.payload.data["message"]
                if turn_notice_current(events, event.sequence)
                else None
            )
    return None


def submitted_result(request: ControlApprovalRequest) -> dict[str, object]:
    return normalize_tool_result(
        {
            "ok": True,
            "code": "CONTROL_SUBMITTED",
            "data": {
                "message": f"已提交给用户决定：{request.summary}。尚未执行；决定和执行结果会单独送达，不用重复提交，也不用等待。"
            },
        }
    )


async def recover_control_attempts(journal, session_id: str) -> None:
    """提案已经落盘时补交原命令结果，不重新准备或执行。"""
    events = await journal.snapshot(session_id)
    requests = {
        state.request.command_id: state.request
        for state in project_control(events).states
    }
    for item in replay(session_id, events).state.commands:
        if (
            item.phase is not CommandPhase.UNKNOWN
            or item.command.command_id not in requests
        ):
            continue
        (attempt,) = item.attempts
        result = submitted_result(requests[item.command.command_id])
        await journal.record_attempt_fact(
            EventDraft(
                event_id=f"control-recovered:{item.command.command_id}",
                session_id=session_id,
                payload=CommandOutcomeReceived(
                    item.command.command_id,
                    attempt.attempt_id,
                    CommandOutcome(OutcomeStatus.SUCCEEDED, value=result),
                ),
                occurred_at=utc_now(),
                causation_id=attempt.started_event_id,
            )
        )


class AssistantControlPlane:
    """领域负责只读准备与执行，Assistant 负责提案事实及交付。"""

    def __init__(self, operations: Sequence[ControlOperation]) -> None:
        self._operations = {operation.name: operation for operation in operations}
        if len(self._operations) != len(operations):
            raise ValueError("对话控制工具名称重复")
        self._approval_operations = {
            operation.action: operation for operation in operations
        }
        if len(self._approval_operations) != len(operations):
            raise ValueError("控制审批 action 重复")

    def schemas(self, allowed_names: frozenset[str]) -> list[dict[str, object]]:
        unknown = allowed_names.difference(self._operations)
        if unknown:
            raise ValueError(f"未知控制工具: {sorted(unknown)}")
        return [
            operation.proposal_spec.to_openai_tool()
            for name, operation in self._operations.items()
            if name in allowed_names
        ]

    def bindings(self, journal) -> dict[str, ToolBinding]:
        return {
            name: ToolBinding(self._handler(journal, operation))
            for name, operation in self._operations.items()
        }

    @staticmethod
    def _handler(journal, operation):
        runtime = AgentRuntime(journal, None, {})

        async def handler(context, arguments):
            try:
                input_data = operation.proposal_spec.parameters.validate(
                    thaw_value(arguments)
                )
            except ToolArgumentsError as exc:
                return normalize_tool_result(
                    {
                        "ok": False,
                        "code": "VALIDATION_ERROR",
                        "error": exc.details,
                        "hint": "按工具 schema 修正参数后重试。",
                    }
                )
            result = await operation.proposal_spec.handler(input_data)
            if isinstance(result, ControlPreparationFailure):
                return normalize_tool_result(thaw_value(result.result))
            if type(result) is dict:
                return normalize_tool_result(result)
            if not isinstance(result, ControlApprovalProposal):
                raise TypeError("控制准备返回值不符合契约")
            if result.action != operation.action:
                raise ValueError("控制 proposal action 与工具不匹配")
            data = {
                "request_id": request_id_for(context.command_id),
                "command_id": context.command_id,
                "tool": operation.name,
                "action": result.action,
                "payload": thaw_value(result.payload),
                "summary": result.summary,
                "risk": result.risk,
            }
            await runtime.receive_domain_fact(
                context.session_id,
                CONTROL_PROPOSED,
                data,
                source=CONTROL_SOURCE,
                delivery_id=f"{data['request_id']}:proposed",
            )
            return submitted_result(_request_from_fact(data))

        return handler

    @staticmethod
    def decision_outcome(
        request: ControlApprovalRequest, *, approved: bool, needs_credentials: bool = False
    ) -> ControlOutcome:
        if approved:
            return ControlOutcome(
                CONTROL_APPROVED,
                {"request_id": request.id, "action": request.action,
                 **({"needs_credentials": True} if needs_credentials else {})},
                f"{request.id}:approved",
                False,
            )
        return ControlOutcome(
            CONTROL_REJECTED,
            {
                "request_id": request.id,
                "action": request.action,
                "message": f"已取消控制操作：{request.summary}",
                "data": {},
            },
            f"{request.id}:rejected",
            True,
        )

    @staticmethod
    def execution_started_outcome(request: ControlApprovalRequest) -> ControlOutcome:
        return ControlOutcome(
            CONTROL_EXECUTION_STARTED,
            {
                "request_id": request.id,
                "action": request.action,
                "execution_id": execution_id_for(request.id),
            },
            f"{request.id}:execution_started",
            False,
        )

    async def execute(
        self, request: ControlApprovalRequest, *, missing_credentials=False,
    ) -> ControlApprovalExecution:
        # Approval survived a restart, private input did not. Never use a
        # previous connection's credentials in place of what the user supplied.
        if missing_credentials:
            return ControlApprovalExecution(False, "审批后执行前发生中断，凭据未保留，操作未执行。请重新提交提案。")
        operation = self._approval_operations.get(request.action)
        if operation is None:
            return ControlApprovalExecution(False, "当前会话不支持这项审批，请向主线汇报。")
        return await operation.approval_handler.execute(request.payload)

    @staticmethod
    def terminal_outcome(
        request: ControlApprovalRequest, execution: ControlApprovalExecution
    ) -> ControlOutcome:
        phase = "succeeded" if execution.succeeded else "failed"
        return ControlOutcome(
            CONTROL_SUCCEEDED if execution.succeeded else CONTROL_FAILED,
            {
                "request_id": request.id,
                "action": request.action,
                "execution_id": execution_id_for(request.id),
                "message": execution.message,
                "data": dict(execution.data),
            },
            f"{request.id}:{phase}",
            True,
        )
