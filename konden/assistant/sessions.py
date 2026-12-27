from __future__ import annotations

import asyncio
from dataclasses import dataclass
from weakref import WeakValueDictionary

from konden.assistant.catalog import CapabilityCatalog
from konden.assistant.clarification import ANSWER_SOURCE, questions_by_id
from konden.assistant.control import (
    CONTROL_SOURCE,
    AssistantControlPlane,
    ControlApprovalRequest,
    ControlApprovalView,
    ControlDecisionConflict,
    ControlOutcome,
    pending_approval_views,
    project_control,
    project_control_message,
)
from konden.assistant.inputs import InputConflict
from konden.assistant.management import ManagementSurface
from konden.assistant.rest import stopped_commands
from konden.assistant.runner import (
    SessionScheduler,
    resume_session,
)
from konden.assistant.toolsets import ToolSurface
from konden.runtime import AgentRuntime, DeliveryConflictError, RuntimeStatus
from konden.runtime.model import CanonicalState, CommandPhase


@dataclass(frozen=True, slots=True)
class SessionView:
    status: str
    waiting_for: tuple[str, ...]
    should_wake: bool
    control_approvals: tuple[ControlApprovalView, ...] = ()
    control_message: str | None = None
    last_error: str | None = None


def session_view(
    state: CanonicalState,
    *,
    control_approvals: tuple[ControlApprovalView, ...] = (),
    control_message: str | None = None,
    last_error: str | None = None,
) -> SessionView:
    return SessionView(
        status=state.status.value,
        waiting_for=state.waiting_for,
        should_wake=(
            state.status is RuntimeStatus.RUNNABLE
            or any(
                command.phase is CommandPhase.PENDING
                and command.command.command_id in state.waiting_command_ids
                for command in state.commands
            )
        ),
        control_approvals=control_approvals,
        control_message=control_message,
        last_error=last_error,
    )


class AssistantSessions:
    """给定 Session identity 后的 Assistant 应用操作。"""

    def __init__(
        self,
        runtime: AgentRuntime,
        surface: ToolSurface,
        scheduler: SessionScheduler,
        *,
        control: AssistantControlPlane,
        management: ManagementSurface,
        catalog: CapabilityCatalog | None,
    ) -> None:
        self._runtime = runtime
        self._surface = surface
        self._scheduler = scheduler
        self._control = control
        self._management = management
        self._catalog = catalog
        self._control_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()

    def _view(
        self,
        state: CanonicalState,
        events,
    ) -> SessionView:
        return session_view(
            state,
            control_approvals=pending_approval_views(events),
            control_message=project_control_message(events),
        )

    async def resume(self, session_id: str) -> SessionView:
        view = await self.restore(session_id)
        if view.should_wake:
            await self._scheduler.wake(session_id)
        return view

    async def restore(self, session_id: str) -> SessionView:
        """Rebuild local capabilities without starting another decision."""
        await resume_session(
            self._runtime,
            self._surface,
            session_id,
            self._management,
            self._catalog,
        )
        await self.recover_control(session_id)
        return await self.view(session_id)

    async def view(self, session_id: str) -> SessionView:
        events = await self._runtime.snapshot(session_id)
        state = await self._runtime.state(session_id)
        return self._view(state, events)

    async def resolve_control(
        self,
        session_id: str,
        request_id: str,
        *,
        approved: bool,
        credentials=None,
    ) -> str:
        async with self._control_locks.setdefault((session_id, request_id), asyncio.Lock()):
            events = await self._runtime.snapshot(session_id)
            projection = project_control(events)
            state = projection.get(request_id)
            if state is None:
                raise ControlDecisionConflict(f"未知控制请求: {request_id}")
            if state.phase == "stopped":
                raise ControlDecisionConflict("原工作已被叫停，这项操作已失效。")
            if state.phase == "rejected":
                if approved:
                    raise ControlDecisionConflict("控制请求已经被拒绝")
                assert state.message is not None
                return state.message
            if state.phase in {"succeeded", "failed"}:
                if not approved:
                    raise ControlDecisionConflict("控制请求已经被批准并执行")
                assert state.message is not None
                return state.message
            if state.phase == "execution_started":
                if not approved:
                    raise ControlDecisionConflict("控制请求已经开始执行")
                return state.unknown_message
            if state.phase == "approved":
                if not approved:
                    raise ControlDecisionConflict("控制请求已经被批准")
                return await self._execute_approved(session_id, state.request, missing_credentials=state.needs_credentials)
            assert state.phase == "proposed"
            request = state.request
            if approved and request.credential_requirement not in (None, "oauth") and not credentials:
                raise ControlDecisionConflict("此服务需要连接凭据，请填写后再批准。")
            if credentials is not None:
                if not approved:
                    raise ControlDecisionConflict("拒绝操作时不能提交凭据。")
                request = request.with_credentials(credentials)
            decision = self._control.decision_outcome(
                state.request, approved=approved, needs_credentials=credentials is not None,
            )
            await self._commit_control(session_id, decision)
            if not approved:
                await self._scheduler.wake(session_id)
                return decision.data["message"]
            return await self._execute_approved(session_id, request)

    async def _commit_control(
        self,
        session_id: str,
        outcome: ControlOutcome,
    ) -> None:
        await self._runtime.receive_domain_fact(
            session_id,
            outcome.fact_type,
            dict(outcome.data),
            delivery_id=outcome.delivery_id,
            source=CONTROL_SOURCE,
            requests_decision=outcome.requests_decision,
        )

    async def _execute_approved(self, session_id: str, request: ControlApprovalRequest, *, missing_credentials=False) -> str:
        await self._commit_control(
            session_id,
            self._control.execution_started_outcome(request),
        )
        execution = await self._control.execute(request, missing_credentials=missing_credentials)
        terminal = self._control.terminal_outcome(request, execution)
        await self._commit_control(session_id, terminal)
        await self._scheduler.wake(session_id)
        return execution.message

    async def recover_control(self, session_id: str) -> None:
        states = project_control(await self._runtime.snapshot(session_id)).states
        async with asyncio.TaskGroup() as tasks:
            for state in states:
                if state.phase == "approved":
                    tasks.create_task(self.resolve_control(session_id, state.request.id, approved=True))

    async def receive_user_message(
        self,
        session_id: str,
        content: str,
        *,
        delivery_id: str,
        source: str = "user",
        reply_to: str | None = None,
        new_conversation: bool = False,
        artifact_refs: tuple[str, ...] = (),
    ) -> None:
        try:
            await self._runtime.receive_user_message(
                session_id,
                content,
                delivery_id=delivery_id,
                source=source,
                reply_to=reply_to, new_conversation=new_conversation,
                artifact_refs=tuple(artifact_refs),
            )
        except DeliveryConflictError as error:
            if source == ANSWER_SOURCE:
                raise InputConflict("这个问题已有其他回答。") from error
            raise InputConflict("该消息编号已用于不同内容，请重新发送消息。") from error
        await self._scheduler.wake(session_id)

    async def accept_input(
        self,
        session_id: str,
        content: str,
        *,
        delivery_id: str,
        source: str = "user",
        reply_to: str | None = None,
        new_conversation: bool = False,
        artifact_refs: tuple[str, ...] = (),
    ) -> SessionView:
        if source == ANSWER_SOURCE:
            events = await self._runtime.snapshot(session_id)
            if delivery_id not in questions_by_id(events) or delivery_id in stopped_commands(events):
                raise InputConflict("当前会话没有这个澄清问题。")
            artifact_refs = ()
        await self.receive_user_message(
            session_id,
            content,
            delivery_id=delivery_id,
            source=source,
            reply_to=reply_to, new_conversation=new_conversation,
            artifact_refs=tuple(artifact_refs),
        )
        return await self.view(session_id)

    async def cancel_turn(self, session_id: str) -> SessionView:
        await self._scheduler.cancel_turn(session_id)
        return await self.view(session_id)
