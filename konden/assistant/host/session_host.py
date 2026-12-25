"""Deliver to durable Session addresses. Only the supervisor owns process residency."""

import asyncio
from contextlib import suppress
from datetime import datetime
from functools import partial
import os
from typing import Literal
from uuid import uuid4

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.attachments import (
    AttachmentGateway,
    AttachmentRejected,
    can_share,
)
from konden.assistant.attention import NOTE, originating_command
from konden.assistant.clarification import (
    DEADLINE_REACHED,
    SCHEDULE_PREFIX,
    has_answer,
    questions_by_id,
    recover_clarification_attempts,
)
from konden.assistant.commands import COMMAND_FINISHED, SOURCE, recover_command_attempts
from konden.assistant.compact.host import CompactHost
from konden.assistant.control import project_control, recover_control_attempts
from konden.assistant.delivery import emit_delivery
from konden.assistant.experience import (
    active_session,
    has_new_experience,
    is_dream,
)
from konden.assistant.experience import (
    directory as experience_directory,
)
from konden.assistant.external_execution import TOOLS as EXTERNAL_TOOLS
from konden.assistant.host.commands import CommandHost
from konden.assistant.host.external_execution import ExternalExecution
from konden.assistant.host.inbox import (
    MAX_QUIET_WAIT,
    PendingInboxStore,
    WakeGate,
    batch_to_facts,
    delivered_now,
)
from konden.assistant.host.interactions import Interactions
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.subscriptions import Subscriptions
from konden.assistant.host.supervisor import SessionWorkers
from konden.assistant.personal_memory import (
    personal_memory_store,
    recover_memory_attempts,
)
from konden.assistant.rest import REST, recover_rest_attempts, stopped_commands
from konden.assistant.session_tools import (
    DELEGATE,
    DELEGATION_FACT,
    MAIN_SESSION_ID,
    SEND,
    WRITE_NOTE,
    SessionTools,
    can_delegate,
    session_role,
)
from konden.assistant.sessions import session_view
from konden.assistant.workspaces import (
    UnboundSessionError,
    bound_directory,
    delegation_directory,
)
from konden.automation.once import SOURCE as REMINDER_SOURCE
from konden.automation.once import TIME_REACHED, OneShotClock, OneShotSchedules
from konden.automation.recovery import recover_schedule_attempts
from konden.automation.routine_tool import (
    LIST_ROUTINES,
    ROUTINE_TOOLS,
    SAVE_ROUTINE,
    SET_ROUTINE_STATE,
    recover_routine_attempts,
)
from konden.automation.routines import ROUTINE_DUE, RoutineClock, RoutineStore
from konden.automation.tool import CANCEL_SCHEDULE, SCHEDULE_ONCE
from konden.events.ingress import EVENT_FACT
from konden.events.tool import TOOLS as EVENT_TOOLS
from konden.filesystem.workspace import FileAccess
from konden.model_settings import ModelSettings
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DomainFactCommitted,
    StepCommitted,
    utc_now,
)
from konden.runtime.state import TURN_STOPPED, last_stop

INITIAL_REVIEW_DELAY_SECONDS = 2 * 60 * 60
INITIAL_REVIEW_SCHEDULE_ID = "self:initial-review"
MAX_REVIEW_POSTPONE_SECONDS = 3 * 60 * 60
DEFAULT_REVIEW_PURPOSE = "回顾新增经历，核实并整理值得保留的记忆和线索。"


class SessionHost:
    def __init__(self, home, config, sink, resources, *, enable_external_events: bool = True):
        self.home = home
        self.config = config
        self.enable_external_events = enable_external_events
        self.models = None
        if config.use_model_settings:
            self.models = ModelSettings(home)
        self.sink = sink
        self.resources = resources
        self.store = SessionStore(home.runtime_sessions_root)
        self.attachments = AttachmentGateway(home.runtime_sessions_root)
        self.failures: dict[str, str] = {}
        self.interactions = Interactions(self)
        self.compact = CompactHost(self)
        self.command_environment = dict(os.environ)
        self.external = ExternalExecution(self)
        self._external_locks = {}
        resources.push_async_callback(self.external.close)
        self.inbox = PendingInboxStore(home.state_root / "inbox.sqlite")
        self.wake_gate = WakeGate()
        self._inbox_flush_lock = asyncio.Lock()
        self.clock = OneShotClock(OneShotSchedules(home.state_root / "automation.sqlite"))
        self.routines = RoutineClock(RoutineStore(home.state_root / "routines.sqlite"))
        self.subscriptions = Subscriptions(self) if enable_external_events else None
        self.commands = CommandHost(self)
        resources.push_async_callback(self.commands.close)
        self.ready = False
        self._auto_self_schedule = False
        self._delivery_lock = asyncio.Lock()

    async def start(self, workspace):
        if workspace is not None:
            workspace = workspace.resolve(strict=True)
            if not workspace.is_dir():
                raise NotADirectoryError(workspace)
        if not self.store.path(MAIN_SESSION_ID).parent.exists():
            if workspace is None:
                workspace = self.home.root / "workspace"
                workspace.mkdir(exist_ok=True)
            await self.store.create(MAIN_SESSION_ID, directory=workspace)
        elif workspace is not None:
            events = await self.store.journal(MAIN_SESSION_ID).snapshot(MAIN_SESSION_ID)
            if bound_directory(events) != workspace:
                raise ValueError("主线已绑定其他工作目录，请沿用原目录或指定新的 --home。")

        self.workers = SessionWorkers(self)
        self.resources.push_async_callback(self.workers.close)

        async def inspect_sessions(*, takeover):
            return {sid: (events, self.store.project(sid, events))
                    async for sid, events in self.store.scan(active_session, takeover=takeover)}

        snapshots = await inspect_sessions(takeover=True)
        interrupted = []
        changed = False
        for identity, (events, state) in sorted(snapshots.items()):
            if await self.external.restore(identity, events):
                changed = True
            if await self._recover_unknown(identity, state):
                interrupted.append(identity)
        # A partially completed subtree stop needs every descendant reconciled first.
        for identity in interrupted:
            await self.recover_deliveries(identity)
        # A receipt may append to another session or create a new one. In that
        # case re-read after reconciliation, before deciding what needs a worker.
        if changed or interrupted:
            snapshots = await inspect_sessions(takeover=False)
        main_events, _ = snapshots[MAIN_SESSION_ID]
        directory = bound_directory(main_events)
        if directory is None:
            raise UnboundSessionError(MAIN_SESSION_ID)
        if not directory.is_dir():
            raise NotADirectoryError(directory)
        await self.workers.request(MAIN_SESSION_ID, "open")
        pending = []
        restored = []
        for identity, (events, state) in sorted(snapshots.items()):
            controls = project_control(events).states
            if any(c.phase == "proposed" for c in controls) or questions_by_id(events):
                self.interactions.track(identity)
            if (session_view(state).should_wake or self.compact.store.job(identity)
                    or any(c.phase == "approved" for c in controls)):
                pending.append(identity)
            restored.append((identity, events))
        await self.resources.enter_async_context(self.compact.tasks)
        self.resources.callback(self.compact.cancel_readers)
        async with self._delivery_lock:
            for identity, events in restored:
                await self.commands.restore(identity, events)
            self.ready = True
        for identity in pending:
            await self.wake(identity)
        await self._recover_sealed_inbox()
        if not self.wake_gate.should_defer(MAIN_SESSION_ID, worker_busy=False):
            await self.flush_inbox(MAIN_SESSION_ID)
        await self._start_self()
        background_tasks = [
            self.clock.run(
                self._remind,
                postpone_if=self._skip_empty_review,
                max_postpone_seconds=MAX_REVIEW_POSTPONE_SECONDS,
            ),
            self.routines.run(self._routine_due),
            self._run_inbox_flusher(),
        ]
        if self.subscriptions is not None:
            background_tasks.append(self.subscriptions.ingress.run())
        for coro in background_tasks:
            self.resources.push_async_callback(self._close_background, asyncio.create_task(coro))

    def address(self, identity):
        return (
            active_session(identity)
            and self.store.path(identity).parent.is_dir()
        )

    def _personal_directory(self, identity):
        return self.home.state_root / "delegates" / self.store.path(identity).parent.name

    async def _recover_unknown(self, identity, state):
        # Only an unknown attempt can need an operation-specific receipt.
        if not any(item.phase is CommandPhase.UNKNOWN for item in state.commands):
            return False
        journal = self.store.journal(identity)
        await recover_command_attempts(journal, identity, self.commands.route)
        await recover_control_attempts(journal, identity)
        await recover_rest_attempts(journal, identity)
        await recover_memory_attempts(journal, identity, personal_memory_store(self.home))
        await recover_schedule_attempts(journal, identity, self._schedule)
        await recover_routine_attempts(journal, identity, self._schedule)
        if self.subscriptions is not None:
            await self.subscriptions.recover(journal, identity)
        if identity == MAIN_SESSION_ID:
            await recover_clarification_attempts(journal, identity, self._schedule, self.sink)
            await recover_message_attempts(journal, identity, self.sink)
        return True

    async def recover_deliveries(self, identity):
        deliver = partial(self._deliver, recovering=True)
        await SessionTools(identity, deliver).recover(self.store.journal(identity))

    async def worker_idle(self, identity):
        if is_dream(identity):
            async with self._delivery_lock:
                self._ensure_self_fallback_schedule()

    async def worker_exited(self, identity):
        if self.compact.store.reader_job(identity) is not None:
            return
        reason = "执行意外中断。可重试或发送新消息，已经完成的步骤会保留。"
        self.failures[identity] = reason
        if identity != MAIN_SESSION_ID:
            await self._report_failure(identity, "工作意外中断。可发消息让我继续，已经完成的步骤会保留。")

    async def recover_worker(self, identity):
        # The Host still owns live commands, delegated runs and pending permissions.
        await self.commands.manager.resume_launches(identity)
        events = await self.store.journal(identity).prepare_recovery(identity)
        if await self._recover_unknown(identity, self.store.project(identity, events)):
            await self.recover_deliveries(identity)
        await self.commands.restore(identity, await self.store.journal(identity).snapshot(identity))

    async def wake(self, identity, *, cancel_before=0):
        if self.ready:
            # First setup can leave the startup fact waiting for a model.
            if is_dream(identity) and self.models is not None and self.models.config().default is None:
                return
            self.interactions.track(identity)
            self.failures.pop(identity, None)
            await self.workers.wake(identity, cancel_before=cancel_before)

    async def fact(self, identity, fact_type, data, *, requests_decision=False, wake=True, **kwargs):
        # Delivery is complete at commit, regardless of current residency.
        journal = self.store.journal(identity)
        event = await AgentRuntime(journal, None, {}).receive_domain_fact(
            identity, fact_type, data, requests_decision=requests_decision, **kwargs,
        )
        if requests_decision and wake:
            await self.wake(identity, cancel_before=event.sequence if event.payload.urgent else 0)

    def _main_worker_busy(self) -> bool:
        worker = self.workers.live.get(MAIN_SESSION_ID)
        return worker is not None and worker.busy

    async def deliver(
        self,
        target: str,
        fact_type: str,
        data: dict,
        *,
        source: str,
        delivery_id: str,
        urgency: Literal["normal", "urgent"] = "normal",
        causation_id: str | None = None,
        artifact_refs: tuple[str, ...] = (),
        summary: str | None = None,
        deadline_at: datetime | None = None,
    ) -> bool:
        """Store external facts once. Quiet windows delay notification only."""
        if urgency not in ("normal", "urgent"):
            raise ValueError(f"invalid urgency: {urgency}")
        fork_event = target.startswith("main/") and fact_type == EVENT_FACT
        if fact_type != EVENT_FACT and target == MAIN_SESSION_ID and self.inbox.has_delivery(delivery_id, source=source):
            # Already accepted by PendingInbox (pending, sealed, or delivered).
            # Never bypass the inbox on replay/recovery to create a duplicate.
            return False
        worker = self.workers.live.get(target)
        busy = worker is not None and worker.busy
        defer = urgency == "normal" and (
            self.wake_gate.should_defer(target, worker_busy=busy)
            or (fork_event and (busy or self.inbox.has_pending(target)))
        )
        if fact_type == EVENT_FACT or defer:
            # A retry can arrive after a direct commit, with the quiet window now closed.
            if fact_type != EVENT_FACT and await self.store.journal(target).has_delivery(target, source, delivery_id):
                return True
            if defer and target == MAIN_SESSION_ID and deadline_at is None:
                # 用户一直在聊时也要有送达的时候。到期只是送达，不打断正在进行的判断。
                deadline_at = utc_now() + MAX_QUIET_WAIT
            inserted = self.inbox.enqueue(
                delivery_id=delivery_id,
                target_session_id=target,
                source=source,
                fact_type=fact_type,
                data=data,
                causation_id=causation_id,
                artifact_refs=artifact_refs,
                summary=summary,
                deadline_at=deadline_at,
            )
            if inserted and not defer:
                await self.flush_inbox(target, delivery_ids=(delivery_id,))
                return True
            if inserted:
                self.wake_gate.changed.set()
            return False
        await self.fact(
            target,
            fact_type,
            data,
            source=source,
            delivery_id=delivery_id,
            causation_id=causation_id,
            artifact_refs=artifact_refs,
            requests_decision=True, urgent=urgency == "urgent",
        )
        return True

    async def _commit_sealed_batch(self, batch, *, wake=True) -> None:
        for payload in batch_to_facts(batch):
            await self.fact(
                batch.target_session_id,
                payload["fact_type"],
                payload["data"],
                source=payload["source"],
                delivery_id=payload["delivery_id"],
                causation_id=payload["causation_id"],
                artifact_refs=payload["artifact_refs"],
                requests_decision=True, wake=wake,
                urgent=delivered_now(payload["fact_type"], payload["data"]),
            )
        self.inbox.mark_delivered(batch.batch_id)

    async def _recover_sealed_inbox(self) -> None:
        """Replay any batch that was sealed before a crash using its original batch_id."""
        async with self._inbox_flush_lock:
            while True:
                pending = [item for item in self.inbox.list_pending(MAIN_SESSION_ID) if item.status == "sealed"]
                if not pending:
                    return
                batch = self.inbox.seal_batch(MAIN_SESSION_ID)
                if batch is None:
                    return
                await self._commit_sealed_batch(batch)

    async def flush_inbox(
        self,
        target: str = MAIN_SESSION_ID,
        *,
        delivery_ids: tuple[str, ...] | None = None,
        due_before: datetime | None = None,
    ) -> int:
        async with self._inbox_flush_lock:
            released = 0
            while True:
                batch = self.inbox.seal_batch(target, delivery_ids=delivery_ids, due_before=due_before)
                if batch is None:
                    break
                await self._commit_sealed_batch(batch)
                released += len(batch.items)
                if delivery_ids is not None:
                    break
            return released

    async def _run_inbox_flusher(self) -> None:
        while True:
            self.wake_gate.changed.clear()
            for target in self.inbox.pending_forks():
                worker = self.workers.live.get(target)
                if worker is None or not worker.busy:
                    await self.flush_inbox(target)
            if not self.inbox.has_pending(MAIN_SESSION_ID):
                await self.wake_gate.changed.wait()
                continue
            now = utc_now()
            deadline = self.inbox.next_deadline(MAIN_SESSION_ID)
            if deadline is not None and deadline <= now:
                await self.flush_inbox(MAIN_SESSION_ID, due_before=now)
                continue
            busy = self._main_worker_busy()
            if not self.wake_gate.should_defer(MAIN_SESSION_ID, worker_busy=busy):
                await self.flush_inbox(MAIN_SESSION_ID)
                continue
            waits: list[float] = []
            open_in = self.wake_gate.seconds_until_open(worker_busy=busy)
            if open_in is not None:
                waits.append(max(0.05, open_in))
            if deadline is not None:
                waits.append(max(0.05, (deadline - now).total_seconds()))
            timeout = min(waits) if waits else 2.0
            with suppress(TimeoutError):
                await asyncio.wait_for(self.wake_gate.changed.wait(), timeout=timeout)

    async def route(self, operation, identity, arguments):
        if is_dream(identity) and operation not in (
            SCHEDULE_ONCE, CANCEL_SCHEDULE, "model_failure", "deliver",
            "compact_boundary", "compact_complete",
        ):
            raise ValueError("内我仅能处理内部经历和通信。")
        if operation == "output":
            if identity != MAIN_SESSION_ID:
                raise ValueError("只有主线能直接回复用户。")
            if self.sink is not None:
                await emit_delivery(self.sink, identity, arguments["command_id"], arguments["text"])
            return None
        if operation == "model_failure":
            if self.compact.store.reader_job(identity) is not None:
                self.compact.store.fail(identity, arguments["text"])
                return None
            self.failures[identity] = arguments["text"]
            if identity != MAIN_SESSION_ID:
                await self._report_failure(identity, arguments["text"])
            return None
        if operation == "deliver":
            return await self._deliver(identity, **arguments)
        if operation in (SCHEDULE_ONCE, CANCEL_SCHEDULE, *ROUTINE_TOOLS):
            return await self._schedule(operation, identity, arguments)
        if operation in EVENT_TOOLS:
            if self.subscriptions is None:
                return {"ok": False, "code": "EVENTS_DISABLED", "error": "外部事件接入组件未启用。"}
            return await self.subscriptions.route(operation, identity, arguments)
        if operation in EXTERNAL_TOOLS:
            return await self._operate_external(operation, identity, arguments)
        if operation.startswith("command_"):
            return await self.commands.route(operation, identity, arguments)
        if operation in ("compact_boundary", "compact_complete"):
            return await self.compact.route(operation, identity, arguments)
        raise ValueError(operation)

    async def _sender_context(self, sender, command_id):
        if sender == MAIN_SESSION_ID:
            return command_id, None
        events = await self.store.journal(sender).snapshot(sender)
        origin = originating_command(events, command_id) or (command_id if sender == "self" else sender.split("/")[1])
        return origin, session_role(events)

    async def _origin(self, sender, command_id):
        origin, _role = await self._sender_context(sender, command_id)
        return origin

    async def _report_failure(self, identity, text):
        parent = MAIN_SESSION_ID if is_dream(identity) else identity.rsplit("/", 1)[0]
        async with self._delivery_lock:
            events = await self.store.journal(identity).snapshot(identity)
            cutoff = last_stop(events)
            if cutoff and not any(e.sequence > cutoff and isinstance(e.payload, DomainFactCommitted)
                                  and e.payload.requests_decision for e in events):
                return
            await self._notify(identity, parent, "session.failure", text, uuid4().hex)

    async def _notify(self, sender, target, fact, text, delivery_id, attachment=None, *, urgent: bool = False):
        origin, role = await self._sender_context(sender, delivery_id)
        data = {"sender": sender, "text": text}
        if role:
            data["sender_role"] = role
        if attachment:
            data["attachment"] = attachment
        await self.deliver(
            target, fact, data, artifact_refs=(attachment["id"],) if attachment else (),
            source=f"{fact}:{sender}", delivery_id=delivery_id,
            urgency="urgent" if urgent or fact == "session.failure" else "normal",
            causation_id=origin,
        )

    async def _stopped(self, identity, command_id):
        events = await self.store.journal(identity).snapshot(identity)
        return command_id in stopped_commands(events)

    async def external_changed(self, identity, fact_type):
        await self.wake(identity)

    async def _operate_external(self, operation, identity, arguments):
        async with self._external_locks.setdefault(identity, asyncio.Lock()):
            if await self._stopped(identity, arguments["command_id"]):
                return {"ok": False, "code": "STOPPED", "error": "此前的委派已被叫停。"}
            return await self.external.operate(operation, identity, arguments)

    async def _close_background(self, task):
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def _schedule(self, operation, identity, arguments):
        if operation in ROUTINE_TOOLS:
            if identity != MAIN_SESSION_ID:
                return {"ok": False, "code": "MAIN_ONLY",
                        "error": "例行任务由 main 管理。请用 send 向 main 说明理由和建议。"}
            store = self.routines.store
            if operation == LIST_ROUTINES:
                return {"ok": True, "code": "ROUTINES_READ",
                        "data": {"routines": [r.for_model() for r in store.list(identity)]}}
            if operation == SAVE_ROUTINE:
                result = store.save(session_id=identity, **arguments)
            elif operation == SET_ROUTINE_STATE:
                result = store.set_state(session_id=identity, **arguments)
            self.routines.changed.set()
            return result
        if operation == CANCEL_SCHEDULE:
            return self.clock.cancel(arguments["command_id"], identity, arguments["schedule_id"])
        if operation != SCHEDULE_ONCE:
            raise ValueError(operation)
        started = arguments.get("started_at")
        schedule = self.clock.register(
            arguments["schedule_id"], identity, arguments["delay_seconds"], arguments["purpose"],
            started_at=datetime.fromisoformat(started) if started else None,
        )
        if schedule.schedule_id.startswith(SCHEDULE_PREFIX):
            question = schedule.schedule_id.removeprefix(SCHEDULE_PREFIX)
            if has_answer(await self.store.journal(identity).snapshot(identity), question):
                self.interactions.cancel_deadline(identity, question)
        return {"schedule_id": schedule.schedule_id, "planned_at": schedule.due_at.astimezone().isoformat()}

    async def _routine_due(self, fire):
        if fire.session_id != MAIN_SESSION_ID:
            raise ValueError("routine owner must be main")
        await self.deliver(
            MAIN_SESSION_ID, ROUTINE_DUE, {
                "routine_id": fire.routine_id, "name": fire.name, "intent": fire.intent,
                "planned_at": fire.planned_at.isoformat(), "fired_at": fire.fired_at.isoformat(),
            }, source=REMINDER_SOURCE, delivery_id=fire.fire_id,
            causation_id=fire.routine_id, urgency="normal",
        )

    async def _remind(self, schedule, fired_at):
        identity = schedule.session_id
        key = schedule.schedule_id
        command = key.removeprefix(SCHEDULE_PREFIX)
        times = {"planned_at": schedule.due_at.isoformat(), "fired_at": fired_at.isoformat()}
        async with self.interactions.answer_lock(identity, command), self._delivery_lock:
            if await self._stopped(identity, command):
                return
            if key != command:
                events = await self.store.journal(identity).snapshot(identity)
                if has_answer(events, command):
                    return
                fact = DEADLINE_REACHED
                data = {"question_id": command, "plan": schedule.purpose, **times}
            else:
                if is_dream(identity) and await self.store.journal(identity).has_delivery(
                    identity, REMINDER_SOURCE, key
                ):
                    return
                fact = TIME_REACHED
                data = {"schedule_id": key, "purpose": schedule.purpose, **times}
                if is_dream(identity):
                    data["new_experiences"] = await experience_directory(self.store)
            await self.deliver(identity, fact, data, source=REMINDER_SOURCE, delivery_id=key,
                               causation_id=command, urgency="urgent")

    async def command_finished(self, identity, initiating_id, delivery_id, data):
        async with self._delivery_lock:
            # 用户在等自己交办的结果，不受静默窗推迟，但也不打断正在进行的判断。
            await self.fact(
                identity, COMMAND_FINISHED, data, source=SOURCE, delivery_id=delivery_id,
                causation_id=initiating_id, requests_decision=not await self._stopped(identity, initiating_id),
            )

    async def _deliver(self, sender, command_id, name, arguments, *, recovering=False):
        attachment = None
        target = arguments.get("target")
        if (is_dream(sender) and name != SEND) or ((is_dream(sender) or target == "self") and "path" in arguments):
            return {"ok": False, "code": "INTERNAL_ONLY", "error": "向 self 发信或从 self 回信时只能发送文字。"}
        if name == SEND and recovering and self.store.path(target).parent.is_dir():
            # Archiving prevents new sends, but cannot revoke a receipt.
            source_id = f"session.message:{sender}"
            if (self.inbox.has_delivery(command_id, source=source_id)
                    or await self.store.journal(target).has_delivery(target, source_id, command_id)):
                return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}
        invalid_target = {"ok": False, "code": "INVALID_TARGET", "error": "请使用已知的其他会话地址。"}
        if name == SEND and "path" in arguments:
            if target == sender or not self.address(target):
                return invalid_target
            if recovering:
                return {"ok": False, "code": "FILE_NOT_SENT", "error": "文件未送达，请核对文件后重新发送。"}
            root = bound_directory(await self.store.journal(sender).snapshot(sender))
            try:
                attachment = await asyncio.to_thread(
                    self.attachments.for_session(target).snapshot_output, root, arguments["path"],
                )
            except (AttachmentRejected, FileNotFoundError, PermissionError, IsADirectoryError) as error:
                return {"ok": False, "code": "FILE_UNAVAILABLE", "error": str(error)}
        # Recheck admission after attachment I/O, serialized with subtree stop.
        async with self._delivery_lock:
            if name == SEND and target == "self" and sender != target:
                await self._ensure_self()
            if name in (SEND, REST) and (target == sender or not self.address(target)):
                return invalid_target
            if sender != MAIN_SESSION_ID and await self._stopped(sender, command_id):
                return {"ok": False, "code": "STOPPED", "error": "此前的委派已被叫停。"}
            return await self._deliver_current(sender, command_id, name, arguments, attachment)

    async def _deliver_current(self, sender, command_id, name, arguments, attachment):
        if name == WRITE_NOTE:
            text = arguments.get("text")
            await self.fact(
                sender, NOTE, {"text": text}, source=WRITE_NOTE, delivery_id=command_id,
            )
            return {"ok": True, "code": "NOTE_UPDATED" if text else "NOTE_CLEARED", "data": None}
        if name == DELEGATE:
            return await self._delegate(sender, command_id, arguments["task"], arguments.get("cwd"),
                                        tuple(arguments.get("attachments", ())), role=arguments.get("role"))
        target = arguments["target"]
        if name == REST:
            if target.rpartition("/")[0] != sender:
                return {"ok": False, "code": "NOT_DIRECT_CHILD", "error": "只能叫停自己直接委派的助手。"}
            affected = [s for s in await self.store.identities() if s == target or s.startswith(target + "/")]
            async with asyncio.TaskGroup() as group:
                for identity in affected:
                    group.create_task(self._stop(identity, sender, command_id, target, arguments.get("reason")))
            return {"ok": True, "code": "SUBTREE_STOPPED", "data": {"target": target, "count": len(affected)}}
        await self._notify(
            sender, target, "session.message", arguments["text"], command_id, attachment,
            urgent=bool(arguments.get("urgent", False)),
        )
        return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}

    async def _stop(self, identity, sender, command_id, target, reason):
        events, state = await self.store.projected(identity)
        if any(e.delivery and e.delivery.source == TURN_STOPPED
               and e.delivery.delivery_id == command_id for e in events):
            return
        # A sealed batch may already be committed. Preserve its identity across recovery.
        async with self._inbox_flush_lock:
            while batch := self.inbox.seal_batch(identity):
                await self._commit_sealed_batch(batch, wake=False)
        assignment = next(e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                          and e.payload.fact_type == DELEGATION_FACT)
        data = {
            "sender": sender, "target": target, "reason": reason, "task": assignment["task"],
            "address": identity, "parent": assignment["parent"], "directory": assignment["directory"],
            **({"role": assignment["role"]} if assignment.get("role") else {}),
            "instruction": "上一级已叫停原工作。只按新来信行动，若只问进度就只汇报。重新接手前先核实未确认的影响。",
            "unconfirmed": [item.command.effect.name for item in state.commands
                            if item.phase is CommandPhase.UNKNOWN],
            "last_actions": [c.effect.name for c in next((
                e.payload.step.commands for e in reversed(events) if isinstance(e.payload, StepCommitted)
            ), ())],
        }

        async with self._external_locks.setdefault(identity, asyncio.Lock()):
            async with self.external.fact_lock(identity):
                if not await self.workers.interrupt(identity, data=data, delivery_id=command_id):
                    await self.fact(identity, TURN_STOPPED, data, source=TURN_STOPPED, delivery_id=command_id)
            await self.commands.stop(identity)
            await self.external.stop_owner(identity)

    async def _ensure_self(self):
        if not self.store.path("self").exists():
            workspace = self._personal_directory("self")
            workspace.mkdir(parents=True, exist_ok=True)
            await self.store.create("self", directory=workspace)

    def _ensure_self_fallback_schedule(self):
        if not self._auto_self_schedule:
            return
        if self.clock.schedules.next_pending("self") is None:
            self.clock.register(
                f"self:fallback:{uuid4().hex}", "self", MAX_REVIEW_POSTPONE_SECONDS, DEFAULT_REVIEW_PURPOSE,
            )

    async def _start_self(self):
        async with self._delivery_lock:
            await self._ensure_self()
            self._auto_self_schedule = True
            if self.clock.schedules.next_pending("self") is None:
                if not self.clock.schedules.registered(INITIAL_REVIEW_SCHEDULE_ID):
                    self.clock.register(
                        INITIAL_REVIEW_SCHEDULE_ID, "self", INITIAL_REVIEW_DELAY_SECONDS, DEFAULT_REVIEW_PURPOSE,
                    )
                else:
                    self._ensure_self_fallback_schedule()

    async def _skip_empty_review(self, schedule):
        return is_dream(schedule.session_id) and not await has_new_experience(self.store)

    async def _delegate(self, parent, command_id, task, cwd, refs, role: str | None = None):
        if not can_delegate(parent):
            return {"ok": False, "code": "DELEGATE_DEPTH_LIMIT", "error": "不能继续委派，请自行处理或用 send 向 main 说明阻碍。"}
        normalized_role = role.strip() if isinstance(role, str) and role.strip() else None
        identity = f"{parent}/{command_id}"
        if not self.address(identity):
            if refs and not can_share(await self.store.journal(parent).snapshot(parent), refs):
                return {"ok": False, "code": "INVALID_ATTACHMENT", "error": "只能转交当前会话收到的附件。"}
            if cwd is None:
                directory = self._personal_directory(identity)
                directory.mkdir(parents=True, exist_ok=True)
            else:
                root = bound_directory(await self.store.journal(parent).snapshot(parent))
                materials = self.attachments.for_session(parent).files.materials
                files = FileAccess(root, read_only_roots=(materials,) if materials.is_dir() else ())
                directory = delegation_directory(files, cwd)
                if isinstance(directory, dict):
                    return directory
            fact_data = {
                "parent": parent, "address": identity, "task": task, "directory": str(directory),
                "instruction": (
                    ("这是新建的独立目录，不含委派方的项目文件。" if cwd is None else "这是指定的已有目录，修改会直接生效。")
                    + ("可用 delegate 进一步委派。" if can_delegate(identity) else "本次任务不能继续委派。")
                ),
            }
            if normalized_role:
                fact_data["role"] = normalized_role
            await self.store.create(identity, directory=directory, initial_fact={
                "fact_type": DELEGATION_FACT, "source": parent, "delivery_id": command_id,
                "causation_id": await self._origin(parent, command_id),
                "data": fact_data,
                "requests_decision": True,
            }, materials=(self.attachments.for_session(parent), refs) if refs else None)
            await self.wake(identity)
        events = await self.store.journal(identity).snapshot(identity)
        assigned_role = session_role(events)
        result_data = {"address": identity, "directory": str(bound_directory(events))}
        if assigned_role:
            result_data["role"] = assigned_role
        return {"ok": True, "code": "DELEGATED", "data": result_data}
