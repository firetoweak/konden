"""Deliver to durable Session addresses. Only the supervisor owns process residency."""

import asyncio
from contextlib import suppress
from datetime import datetime
from functools import partial
import os
from uuid import uuid4

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.attachments import (
    AttachmentGateway,
    AttachmentRejected,
    can_share,
)
from konden.assistant.attention import NOTE, originating_command
from konden.assistant.builtin_tools import bind_files
from konden.assistant.clarification import (
    DEADLINE_REACHED,
    SCHEDULE_PREFIX,
    has_answer,
    question_text,
    questions_by_id,
    recover_clarification_attempts,
)
from konden.assistant.commands import COMMAND_FINISHED, SOURCE, recover_command_attempts
from konden.assistant.compact.host import CompactHost
from konden.assistant.context.memory import PERSONAL_MEMORY
from konden.assistant.control import project_control, recover_control_attempts
from konden.assistant.delivery import USER_MESSAGE_SENT, emit_delivery
from konden.assistant.experience import DREAM, REVIEW, completed, is_dream
from konden.assistant.experience import directory as review_directory
from konden.assistant.external_execution import TOOLS as EXTERNAL_TOOLS
from konden.assistant.host.commands import CommandHost
from konden.assistant.host.dreams import DAILY
from konden.assistant.host.external_execution import ExternalExecution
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
    FORK,
    FORK_FACT,
    MAIN_SESSION_ID,
    SEND,
    START_DREAM,
    WRITE_NOTE,
    SessionTools,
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
from konden.events.tool import TOOLS as EVENT_TOOLS
from konden.filesystem.workspace import FileWorkspace
from konden.model_settings import ModelConfigurationError, ModelSettings
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DomainFactCommitted,
    StepCommitted,
)
from konden.runtime.state import TURN_STOPPED, last_stop


class SessionHost:
    def __init__(self, home, config, sink, resources):
        self.home = home
        self.config = config
        self.models = None
        if config.use_model_settings:
            self.models = ModelSettings(home, home.runtime_sessions_root, path=home.config_path)
            self.models.initialize_session(MAIN_SESSION_ID)
            self.models.select_first_default(MAIN_SESSION_ID)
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
        self.clock = OneShotClock(OneShotSchedules(home.state_root / "automation.sqlite"))
        self.routines = RoutineClock(RoutineStore(home.state_root / "routines.sqlite"))
        self.subscriptions = Subscriptions(self)
        self.commands = CommandHost(self)
        resources.push_async_callback(self.commands.close)
        self.ready = False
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

        def owned(identity):
            return identity == MAIN_SESSION_ID or identity.startswith(MAIN_SESSION_ID + "/") or is_dream(identity)

        async def inspect_sessions(*, takeover):
            return {sid: (events, self.store.project(sid, events))
                    async for sid, events in self.store.scan(owned, takeover=takeover)}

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
            if is_dream(identity) and completed(events):
                continue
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
        for coro in (self.clock.run(self._remind), self.routines.run(self._routine_due),
                     self.subscriptions.ingress.run()):
            self.resources.push_async_callback(self._close_background, asyncio.create_task(coro))

    def address(self, identity):
        return ((identity == MAIN_SESSION_ID or identity.startswith(MAIN_SESSION_ID + "/"))
                and self.store.path(identity).parent.is_dir())

    def _fork_directory(self, identity):
        return self.home.state_root / "forks" / self.store.path(identity).parent.name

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
        await self.subscriptions.recover(journal, identity)
        sink = self.sink if identity == MAIN_SESSION_ID else self._forward
        await recover_clarification_attempts(journal, identity, self._schedule, sink)
        await recover_message_attempts(journal, identity, sink)
        return True

    async def recover_deliveries(self, identity):
        deliver = partial(self._deliver, recovering=True)
        await SessionTools(identity, deliver).recover(self.store.journal(identity))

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

    async def wake(self, identity):
        if self.ready:
            self.interactions.track(identity)
            self.failures.pop(identity, None)
            await self.workers.wake(identity)

    async def fact(self, identity, fact_type, data, *, requests_decision=False, **kwargs):
        # Delivery is complete at commit, regardless of current residency.
        journal = self.store.journal(identity)
        await AgentRuntime(journal, None, {}).receive_domain_fact(
            identity, fact_type, data, requests_decision=requests_decision, **kwargs,
        )
        if requests_decision:
            await self.wake(identity)

    async def route(self, operation, identity, arguments):
        if operation == "model_settings":
            self.models.initialize_session(identity)
            try:
                return self.models.for_decision(identity, apply=arguments["apply"])
            except ModelConfigurationError as error:
                await self.route("model_failure", identity, {"text": str(error)})
                return None
        if operation == "output":
            if identity != MAIN_SESSION_ID:
                await self._forward(identity, **arguments)
            elif self.sink is not None:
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
            return await self.subscriptions.route(operation, identity, arguments)
        if operation in EXTERNAL_TOOLS:
            return await self._operate_external(operation, identity, arguments)
        if operation.startswith("command_"):
            return await self.commands.route(operation, identity, arguments)
        if operation in ("compact_boundary", "compact_complete"):
            return await self.compact.route(operation, identity, arguments)
        raise ValueError(operation)

    async def _origin(self, sender, command_id):
        if sender == MAIN_SESSION_ID:
            return command_id
        events = await self.store.journal(sender).snapshot(sender)
        return originating_command(events, command_id) or sender.split("/")[1]

    async def _forward(self, sender, command_id, text):
        # A direct user delivery from a descendant must also reach the main transcript.
        events = await self.store.journal(sender).snapshot(sender)
        question = questions_by_id(events).get(command_id)
        data = {"text": text} if question is None else {"text": question_text(question), "question": command_id}
        await self.fact(
            MAIN_SESSION_ID, USER_MESSAGE_SENT, data, source=sender,
            delivery_id=command_id, causation_id=await self._origin(sender, command_id),
        )
        if self.sink is not None:
            await emit_delivery(self.sink, sender, command_id, text)

    async def _report_failure(self, identity, text):
        parent = MAIN_SESSION_ID if is_dream(identity) else identity.rsplit("/", 1)[0]
        async with self._delivery_lock:
            events = await self.store.journal(identity).snapshot(identity)
            cutoff = last_stop(events)
            if cutoff and not any(e.sequence > cutoff and isinstance(e.payload, DomainFactCommitted)
                                  and e.payload.requests_decision for e in events):
                return
            await self._notify(identity, parent, "session.failure", text, uuid4().hex)

    async def _notify(self, sender, target, fact, text, delivery_id, attachment=None):
        data = {"sender": sender, "text": text}
        if attachment:
            data["attachment"] = attachment
        await self.fact(
            target, fact, data, artifact_refs=(attachment["id"],) if attachment else (),
            source=f"{fact}:{sender}", delivery_id=delivery_id, requests_decision=True,
            causation_id=await self._origin(sender, delivery_id),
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
                        "error": "例行任务由主线管理。请用 send 向 main 说明背景、理由和建议，由主线决定是否采纳。"}
            store = self.routines.store
            if operation == LIST_ROUTINES:
                return {"ok": True, "code": "ROUTINES_READ",
                        "data": {"routines": [r.for_model() for r in store.list(identity)]}}
            if arguments.get("routine_id") == DAILY:
                return {"ok": False, "code": "USER_MANAGED", "error": "每日梦游时间由用户在记忆设置中管理。"}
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
        await self.fact(
            MAIN_SESSION_ID, ROUTINE_DUE, {
                "routine_id": fire.routine_id, "name": fire.name, "intent": fire.intent,
                "planned_at": fire.planned_at.isoformat(), "fired_at": fire.fired_at.isoformat(),
            }, source=REMINDER_SOURCE, delivery_id=fire.fire_id,
            causation_id=fire.routine_id, requests_decision=True,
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
                fact = TIME_REACHED
                data = {"schedule_id": key, "purpose": schedule.purpose, **times}
            await self.fact(identity, fact, data, source=REMINDER_SOURCE, delivery_id=key,
                            causation_id=command, requests_decision=True)

    async def command_finished(self, identity, initiating_id, delivery_id, data):
        async with self._delivery_lock:
            stopped = await self._stopped(identity, initiating_id)
            await self.fact(
                identity, COMMAND_FINISHED, data, source=SOURCE, delivery_id=delivery_id,
                causation_id=initiating_id, requests_decision=not stopped,
            )

    async def _deliver(self, sender, command_id, name, arguments, *, recovering=False):
        attachment = None
        if name in (SEND, REST):
            target = arguments["target"]
            if target == sender or not self.address(target):
                return {"ok": False, "code": "INVALID_TARGET", "error": "请使用已知的其他会话地址。"}
        if name == SEND and "path" in arguments:
            if recovering:
                # Recovery can confirm receipt but cannot recreate the original bytes.
                events = await self.store.journal(target).snapshot(target)
                if any(e.delivery and e.delivery.source == f"session.message:{sender}"
                       and e.delivery.delivery_id == command_id for e in events):
                    return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}
                return {"ok": False, "code": "FILE_NOT_SENT", "error": "文件未送达，请核对文件后重新发送。"}
            root = bound_directory(await self.store.journal(sender).snapshot(sender))
            try:
                attachment = await asyncio.to_thread(
                    self.attachments.for_session(target).snapshot_output, root, arguments["path"],
                )
            except (AttachmentRejected, FileNotFoundError, PermissionError, IsADirectoryError) as error:
                return {"ok": False, "code": "FILE_UNAVAILABLE", "error": str(error)}
        # A concurrent fork must either join the stopped subtree or never start.
        async with self._delivery_lock:
            if sender != MAIN_SESSION_ID and await self._stopped(sender, command_id):
                return {"ok": False, "code": "STOPPED", "error": "此前的委派已被叫停。"}
            return await self._deliver_current(sender, command_id, name, arguments, attachment)

    async def _deliver_current(self, sender, command_id, name, arguments, attachment):
        if name == START_DREAM:
            return await self._dream(command_id)
        if name == WRITE_NOTE:
            text = arguments.get("text")
            await self.fact(
                sender, NOTE, {"text": text}, source=WRITE_NOTE, delivery_id=command_id,
            )
            return {"ok": True, "code": "NOTE_UPDATED" if text else "NOTE_CLEARED", "data": None}
        if name == FORK:
            return await self._fork(sender, command_id, arguments["task"], arguments.get("cwd"),
                                    tuple(arguments.get("attachments", ())))
        target = arguments["target"]
        if name == REST:
            if target.rpartition("/")[0] != sender:
                return {"ok": False, "code": "NOT_DIRECT_CHILD", "error": "只能叫停自己直接委派的分身。"}
            affected = [s for s in await self.store.identities() if s == target or s.startswith(target + "/")]
            async with asyncio.TaskGroup() as group:
                for identity in affected:
                    group.create_task(self._stop(identity, sender, command_id, target, arguments.get("reason")))
            return {"ok": True, "code": "SUBTREE_STOPPED", "data": {"target": target, "count": len(affected)}}
        await self._notify(sender, target, "session.message", arguments["text"], command_id, attachment)
        return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}

    async def _stop(self, identity, sender, command_id, target, reason):
        events, state = await self.store.projected(identity)
        if any(e.delivery and e.delivery.source == TURN_STOPPED
               and e.delivery.delivery_id == command_id for e in events):
            return
        assignment = next(e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                          and e.payload.fact_type == FORK_FACT)
        data = {
            "sender": sender, "target": target, "reason": reason, "task": assignment["task"],
            "address": identity, "parent": assignment["parent"], "directory": assignment["directory"],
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

    async def _dream(self, command_id):
        identity = DREAM + command_id
        if not self.store.path(identity).exists():
            workspace = self._fork_directory(identity)
            workspace.mkdir(parents=True, exist_ok=True)
            if self.models is not None:
                self.models.initialize_session(identity, parent=MAIN_SESSION_ID)
            memory = personal_memory_store(self.home).read()
            await self.store.create(identity, directory=workspace, initial_fact={
                "fact_type": PERSONAL_MEMORY, "source": PERSONAL_MEMORY, "delivery_id": str(memory.version),
                "data": memory.model_dump(), "requests_decision": False,
            }, additional_facts=({
                "fact_type": REVIEW, "source": START_DREAM, "delivery_id": command_id,
                "data": {"sessions": await review_directory(self.store)}, "requests_decision": True,
            },))
            await self.wake(identity)
        return {"ok": True, "code": "DREAM_STARTED", "data": {"session": identity}}

    async def _fork(self, parent, command_id, task, cwd, refs):
        if parent.count("/") >= 2:
            return {"ok": False, "code": "FORK_DEPTH_LIMIT", "error": "已到第三级，请自行处理或向主线说明阻碍。"}
        identity = f"{parent}/{command_id}"
        if not self.address(identity):
            if refs and not can_share(await self.store.journal(parent).snapshot(parent), refs):
                return {"ok": False, "code": "INVALID_ATTACHMENT", "error": "只能转交当前会话收到的附件。"}
            if cwd is None:
                directory = self._fork_directory(identity)
                directory.mkdir(parents=True, exist_ok=True)
            else:
                root = bound_directory(await self.store.journal(parent).snapshot(parent))
                directory = delegation_directory(bind_files(FileWorkspace(root)), cwd)
                if isinstance(directory, dict):
                    return directory
            if self.models is not None:
                self.models.initialize_session(identity, parent=parent)
            await self.store.create(identity, directory=directory, initial_fact={
                "fact_type": FORK_FACT, "source": parent, "delivery_id": command_id,
                "causation_id": await self._origin(parent, command_id),
                "data": {
                    "parent": parent, "address": identity, "task": task, "directory": str(directory),
                    "instruction": (
                        "你现在是分身，只执行本次委派。之前的对话供你了解来龙去脉，只用这次交给你的材料，"
                        "在本次指定的目录里工作。进度、结果、阻碍和待确认问题都只用 send 发给 main，"
                        "由主线联系用户。交付时说清依据和仍未核实的部分，可用 path 附上成果文件。"
                        "需要长期跟进也给 main 提建议。你能读取长期记忆，更新交给主线。"
                        "无事再做时调用 rest，休息不会替你汇报。"
                    ),
                },
                "requests_decision": True,
            }, materials=(self.attachments.for_session(parent), refs) if refs else None)
            await self.wake(identity)
        events = await self.store.journal(identity).snapshot(identity)
        return {"ok": True, "code": "FORKED",
                "data": {"address": identity, "directory": str(bound_directory(events))}}
