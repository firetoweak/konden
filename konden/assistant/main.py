"""One durable foreground Session per data root, independent of conversation views."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.assembly import AssistantAssembly, build_assistant_assembly
from konden.assistant.attachments import (
    AttachmentGateway,
    AttachmentRejected,
    can_share,
    is_valid_attachment_id,
)
from konden.assistant.attention import BOOKMARK, NOTE, conversation, originating_command
from konden.assistant.builtin_tools import bind_files
from konden.assistant.clarification import recover_clarification_attempts
from konden.assistant.commands import COMMAND_FINISHED, SOURCE, recover_command_attempts
from konden.assistant.compact.core import load_document
from konden.assistant.compact.host import CompactHost
from konden.assistant.context.memory import PERSONAL_MEMORY
from konden.assistant.control import recover_control_attempts
from konden.assistant.delivery import USER_MESSAGE_SENT, DeliverySink, emit_delivery
from konden.assistant.experience import DREAM, REVIEW, completed, is_dream
from konden.assistant.experience import directory as review_directory
from konden.assistant.failures import assistant_failure_message
from konden.assistant.file_attachments import is_file_attachment_id
from konden.assistant.host.commands import CommandHost
from konden.assistant.host.data_root import hold_data_root
from konden.assistant.host.dreams import DAILY, DreamSettings
from konden.assistant.host.external_execution import ExternalExecution
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.subscriptions import Subscriptions
from konden.assistant.inputs import InputConflict
from konden.assistant.management import project_management_activations
from konden.assistant.personal_memory import (
    personal_memory_store,
    recover_memory_attempts,
)
from konden.assistant.rest import REST, recover_rest_attempts
from konden.assistant.session_tools import (
    FORK,
    FORK_FACT,
    MAIN_SESSION_ID,
    SEND,
    START_DREAM,
    WRITE_NOTE,
    SessionTools,
)
from konden.assistant.sessions import SessionView
from konden.assistant.toolsets import project_toolset_activations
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
from konden.config import AssistantConfig
from konden.filesystem.workspace import FileWorkspace
from konden.llm.api import (
    InvalidLLMResponse,
    LLMAuthenticationError,
    LLMContextLengthError,
    LLMProviderError,
    LLMTransientError,
)
from konden.paths import KondenHome
from konden.runtime import (
    CommandPhase,
    DomainFactCommitted,
    StepCommitted,
    UserMessageReceived,
)
from konden.runtime.state import TURN_STOPPED, last_stop


class MainSession:
    """A live handle. Only the Journal survives closing and reopening the handle."""

    def __init__(self, assembly: AssistantAssembly, external: ExternalExecution, attachments, dreams):
        self.dreams = dreams
        self.attachments = attachments
        self._file_names = {}
        self._external = external
        self._assembly = assembly

    async def conversation(self, *, space: str | None = None, after: int | None = None):
        events = await self._assembly.runtime.snapshot(MAIN_SESSION_ID)
        failure = None
        try:
            self._assembly.scheduler.require_open()
        except (InvalidLLMResponse, LLMAuthenticationError, LLMContextLengthError,
                LLMProviderError, LLMTransientError) as error:
            failure = assistant_failure_message(error)
            if failure is None:
                raise
        status = {
            "space": events[0].event_id, "revision": len(events),
            "busy": not self._assembly.scheduler.idle, "failure": failure,
            "approvals": await self._external.approvals(),
        }
        if space == status["space"] and after == status["revision"]:
            return status
        view = conversation(events)
        for event in events:
            if isinstance(event.payload, UserMessageReceived) and event.artifact_refs:
                items = []
                for ref in event.artifact_refs:
                    image = not is_file_attachment_id(ref)
                    if not image and ref not in self._file_names:
                        file = await asyncio.to_thread(self.attachments.files.describe, ref)
                        self._file_names[ref] = file.name
                    items.append({"id": ref, "name": "图片" if image else self._file_names[ref], "image": image})
                view["messages"][event.event_id]["attachments"] = items
        return {**view, **status}

    async def decide_external(self, owner: str, request: str, option: str):
        if (owner, request) not in {(a["owner"], a["request"]) for a in await self._external.approvals()}:
            raise InputConflict("操作请求已处理或失效。")
        result = await self._external.decide(owner, {
            "request": request, "decision": option, "reason": "用户在操作卡片上选择。",
        }, actor="user")
        if not result["ok"]:
            raise InputConflict(result["error"])

    async def _require_message(self, key: str):
        if key not in (await self.conversation())["messages"]:
            raise InputConflict("找不到这个对话位置，请刷新后重试。")

    async def bookmark(self, key: str, saved: bool, *, delivery_id: str):
        self._assembly.scheduler.require_open()
        await self._require_message(key)
        await self._assembly.runtime.receive_domain_fact(
            MAIN_SESSION_ID, BOOKMARK, {"message": key, "saved": saved},
            source=BOOKMARK, delivery_id=delivery_id,
        )

    async def send(self, text: str, *, delivery_id: str, reply_to: str | None = None,
                   artifact_refs: tuple[str, ...] = ()) -> SessionView:
        """Commit input and wake the main session without waiting for a reply."""
        self._assembly.scheduler.require_open()
        if not all(is_valid_attachment_id(ref) and self.attachments.owns(ref) for ref in artifact_refs):
            raise InputConflict("附件不属于当前主线，请重新添加。")
        if reply_to is not None:
            await self._require_message(reply_to)
        return await self._assembly.sessions.accept_input(
            MAIN_SESSION_ID, text, delivery_id=delivery_id, reply_to=reply_to, artifact_refs=artifact_refs,
        )

    async def wait_idle(self) -> SessionView:
        """Wait for local activity to settle. Outstanding questions may still exist."""
        await self._assembly.scheduler.wait_idle()
        return await self._assembly.sessions.view(MAIN_SESSION_ID)


class _SessionHost:
    def __init__(self, home, config, sink, resources):
        self.home = home
        self.config = config
        self.sink = sink
        self.resources = resources
        self.store = SessionStore(home.runtime_sessions_root)
        self.attachments = AttachmentGateway(home.runtime_sessions_root)
        self.gateway = FileArtifactGateway(home.runtime_sessions_root)
        self.active: dict[str, AssistantAssembly] = {}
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

        # Recover cross-session deliveries only after every address can accept
        # facts, and before any session may start a fresh decision.
        identities = sorted(await self.store.identities())
        tools = [await self._open(identity) for identity in identities
                 if identity == MAIN_SESSION_ID or identity.startswith(MAIN_SESSION_ID + "/")
                 or (is_dream(identity) and not completed(await self.store.journal(identity).snapshot(identity)))]
        for scope in tools:
            await scope.recover(self.store.journal(scope.session_id))
        await self.resources.enter_async_context(self.compact.tasks)
        self.resources.callback(self.compact.cancel_readers)
        pending = []
        for identity, assembly in self.active.items():
            if (await assembly.sessions.restore(identity)).should_wake or self.compact.store.job(identity):
                pending.append((identity, assembly.scheduler))
        async with self._delivery_lock:
            for identity, assembly in self.active.items():
                await self.commands.restore(identity, await assembly.runtime.snapshot(identity))
            self.ready = True
        timer = asyncio.create_task(self.clock.run(self._remind))
        self.resources.push_async_callback(self._close_background, timer)
        routine_timer = asyncio.create_task(self.routines.run(self._routine_due))
        self.resources.push_async_callback(self._close_background, routine_timer)
        listeners = asyncio.create_task(self.subscriptions.ingress.run())
        self.resources.push_async_callback(self._close_background, listeners)
        for identity, scheduler in pending:
            await scheduler.wake(identity)
        return MainSession(self.active[MAIN_SESSION_ID], self.external, self.attachments.for_session(MAIN_SESSION_ID),
                           DreamSettings(self))

    async def _session_tools(self, identity):
        messages = []
        toolsets = {}
        domains = set()
        current = identity
        while current != MAIN_SESSION_ID and not is_dream(current):
            parent, command_id = current.rsplit("/", 1)
            events = await self.store.journal(parent).snapshot(parent)
            origin = next(event for event in events if isinstance(event.payload, StepCommitted)
                          and any(c.command_id == command_id for c in event.payload.step.commands))
            if current == identity:
                (ref,) = origin.artifact_refs
                messages = load_document(self.gateway, parent, ref)["request"]["messages"]
                for message in messages:
                    if isinstance(message.get("content"), list):
                        message["content"] = [
                            {"type": "text", "text": "历史图片未随对话转交，以本次委派附带的材料为准。"}
                            if block["type"] == "image" else block for block in message["content"]
                        ]
            # Only capabilities already active at this decision belong to the fork.
            # The nearest activation wins. Parent commands never run in the child.
            seen = tuple(e for e in events if e.sequence <= origin.payload.step.observed_journal_position)
            for activation in project_toolset_activations(seen):
                toolsets.setdefault(activation.toolset_id, activation)
            domains.update(a.domain for a in project_management_activations(seen))
            current = parent
        return SessionTools(identity, self._deliver, messages, tuple(toolsets.values()), frozenset(domains))

    def _fork_directory(self, identity):
        return self.home.state_root / "forks" / self.store.path(identity).parent.name

    async def _open(self, identity):
        journal = self.store.journal(identity)
        await journal.prepare_recovery(identity)
        directory = bound_directory(await journal.snapshot(identity))
        if directory is None:
            raise UnboundSessionError(identity)
        if not directory.is_dir():
            raise NotADirectoryError(directory)

        await self.external.restore(identity, await journal.snapshot(identity))
        await recover_command_attempts(journal, identity, self.commands.route)
        await recover_control_attempts(journal, identity)
        await recover_rest_attempts(journal, identity)
        await recover_memory_attempts(journal, identity, personal_memory_store(self.home))
        await recover_schedule_attempts(journal, identity, self._schedule)
        await recover_routine_attempts(journal, identity, self._schedule)
        await self.subscriptions.recover(journal, identity)
        sink = self.sink if identity == MAIN_SESSION_ID else self._forward
        await recover_clarification_attempts(journal, identity, None, sink)
        await recover_message_attempts(journal, identity, sink)
        tools = await self._session_tools(identity)
        if identity == MAIN_SESSION_ID:
            personal = directory if directory == self.home.root / "workspace" else self.home.state_root / "main"
        else:
            personal = self._fork_directory(identity)
        personal.mkdir(parents=True, exist_ok=True)
        assembly = await build_assistant_assembly(
            self.config, sink, journal, session_id=identity, home=self.home, session_tools=tools,
            compact_transport=None if is_dream(identity) else self.compact.route,
            external_transport=self._operate_external, automation_transport=self._schedule,
            event_transport=self.subscriptions.route,
            command_environment=self.command_environment, command_transport=self.commands.route,
            workspace=FileWorkspace(directory), personal_directory=personal,
            session_failed_sink=self._report_failure if identity != MAIN_SESSION_ID else None,
        )
        assembly.scheduler.propagate_failures = identity == MAIN_SESSION_ID
        self.resources.push_async_callback(assembly.mcp.client_manager.aclose)
        self.resources.push_async_callback(assembly.scheduler.close)
        self.active[identity] = assembly
        return tools

    async def _origin(self, sender, command_id):
        if sender == MAIN_SESSION_ID:
            return command_id
        events = await self.store.journal(sender).snapshot(sender)
        return originating_command(events, command_id) or sender.split("/")[1]

    async def _forward(self, sender, command_id, text):
        # A direct user delivery from a descendant must also reach the main transcript.
        await self.active[MAIN_SESSION_ID].runtime.receive_domain_fact(
            MAIN_SESSION_ID, USER_MESSAGE_SENT, {"text": text}, source=sender,
            delivery_id=command_id, causation_id=await self._origin(sender, command_id),
        )
        if self.sink is not None:
            await emit_delivery(self.sink, sender, command_id, text)

    async def _report_failure(self, identity, text):
        parent = MAIN_SESSION_ID if is_dream(identity) else identity.rsplit("/", 1)[0]
        await self._notify(identity, parent, "session.failure", text, uuid4().hex)

    async def _notify(self, sender, target, fact, text, delivery_id, attachment=None):
        receiver = self.active[target]
        data = {"sender": sender, "text": text}
        if attachment:
            data["attachment"] = attachment
        await receiver.runtime.receive_domain_fact(
            target, fact, data, artifact_refs=(attachment["id"],) if attachment else (),
            source=f"{fact}:{sender}", delivery_id=delivery_id, requests_decision=True,
            causation_id=await self._origin(sender, delivery_id),
        )
        if self.ready:
            await receiver.scheduler.wake(target)

    async def _stopped(self, identity, command_id):
        events = await self.active[identity].runtime.snapshot(identity)
        cutoff = last_stop(events)
        return bool(cutoff) and any(
            isinstance(e.payload, StepCommitted) and e.sequence < cutoff
            and any(c.command_id == command_id for c in e.payload.step.commands)
            for e in events
        )

    async def external_changed(self, identity, fact_type):
        if self.ready:
            await self.active[identity].scheduler.wake(identity)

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
        return {"schedule_id": schedule.schedule_id, "planned_at": schedule.due_at.astimezone().isoformat()}

    async def _routine_due(self, fire):
        if fire.session_id != MAIN_SESSION_ID:
            raise ValueError("routine owner must be main")
        receiver = self.active[MAIN_SESSION_ID]
        await receiver.runtime.receive_domain_fact(
            MAIN_SESSION_ID, ROUTINE_DUE, {
                "routine_id": fire.routine_id, "name": fire.name, "intent": fire.intent,
                "planned_at": fire.planned_at.isoformat(), "fired_at": fire.fired_at.isoformat(),
            }, source=REMINDER_SOURCE, delivery_id=fire.fire_id,
            causation_id=fire.routine_id, requests_decision=True,
        )
        if self.ready:
            await receiver.scheduler.wake(MAIN_SESSION_ID)

    async def _remind(self, schedule, fired_at):
        identity = schedule.session_id
        async with self._delivery_lock:
            if await self._stopped(identity, schedule.schedule_id):
                return
            receiver = self.active[identity]
            await receiver.runtime.receive_domain_fact(
                identity, TIME_REACHED, {
                    "schedule_id": schedule.schedule_id, "purpose": schedule.purpose,
                    "planned_at": schedule.due_at.isoformat(), "fired_at": fired_at.isoformat(),
                }, source=REMINDER_SOURCE, delivery_id=schedule.schedule_id,
                causation_id=schedule.schedule_id, requests_decision=True,
            )
            if self.ready:
                await receiver.scheduler.wake(identity)

    async def command_finished(self, identity, initiating_id, delivery_id, data):
        async with self._delivery_lock:
            receiver = self.active[identity]
            stopped = await self._stopped(identity, initiating_id)
            await receiver.runtime.receive_domain_fact(
                identity, COMMAND_FINISHED, data, source=SOURCE, delivery_id=delivery_id,
                causation_id=initiating_id, requests_decision=not stopped,
            )
            if self.ready and not stopped:
                await receiver.scheduler.wake(identity)

    async def _deliver(self, sender, command_id, name, arguments):
        attachment = None
        if name in (SEND, REST):
            target = arguments["target"]
            if target == sender or target not in self.active or is_dream(target):
                return {"ok": False, "code": "INVALID_TARGET", "error": "请使用已知的其他会话地址。"}
        if name == SEND and "path" in arguments:
            if not self.ready:
                # Recovery can confirm receipt but cannot recreate the original bytes.
                events = await self.active[target].runtime.snapshot(target)
                if any(e.delivery and e.delivery.source == f"session.message:{sender}"
                       and e.delivery.delivery_id == command_id for e in events):
                    return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}
                return {"ok": False, "code": "FILE_NOT_SENT", "error": "文件未送达，请核对文件后重新发送。"}
            root = bound_directory(await self.active[sender].runtime.snapshot(sender))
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
            await self.active[sender].runtime.receive_domain_fact(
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
            affected = [s for s in self.active if s == target or s.startswith(target + "/")]
            async with asyncio.TaskGroup() as group:
                for identity in affected:
                    group.create_task(self._stop(identity, sender, command_id, target, arguments.get("reason")))
            return {"ok": True, "code": "SUBTREE_STOPPED", "data": {"target": target, "count": len(affected)}}
        await self._notify(sender, target, "session.message", arguments["text"], command_id, attachment)
        return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}

    async def _stop(self, identity, sender, command_id, target, reason):
        assembly = self.active[identity]
        events, state = await self.store.projected(identity)
        if any(e.delivery and e.delivery.source == TURN_STOPPED
               and e.delivery.delivery_id == command_id for e in events):
            return
        assignment = next(e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                          and e.payload.fact_type == FORK_FACT)
        data = {
            "sender": sender, "target": target, "reason": reason, "task": assignment["task"],
            "address": identity, "parent": assignment["parent"], "directory": assignment["directory"],
            "instruction": "父级已叫停原工作。仅按新消息行动，若只问进度就只汇报。",
            "unconfirmed": [item.command.effect.name for item in state.commands
                            if item.phase is CommandPhase.UNKNOWN],
            "last_actions": [c.effect.name for c in next((
                e.payload.step.commands for e in reversed(events) if isinstance(e.payload, StepCommitted)
            ), ())],
        }

        async def close_turn():
            # A completion either precedes this stop or sees it before requesting a decision.
            async with self.external.fact_lock(identity):
                return await assembly.runtime.stop_turn(
                    identity, data, source=TURN_STOPPED, delivery_id=command_id,
                )

        async with self._external_locks.setdefault(identity, asyncio.Lock()):
            await assembly.scheduler.interrupt(close_turn)
            await self.commands.stop(identity)
            await self.external.stop_owner(identity)

    async def _dream(self, command_id):
        identity = DREAM + command_id
        if not self.store.path(identity).exists():
            workspace = self._fork_directory(identity)
            workspace.mkdir(parents=True, exist_ok=True)
            memory = personal_memory_store(self.home).read()
            await self.store.create(identity, directory=workspace, initial_fact={
                "fact_type": PERSONAL_MEMORY, "source": PERSONAL_MEMORY, "delivery_id": str(memory.version),
                "data": memory.model_dump(), "requests_decision": False,
            }, additional_facts=({
                "fact_type": REVIEW, "source": START_DREAM, "delivery_id": command_id,
                "data": {"sessions": await review_directory(self.store)}, "requests_decision": True,
            },))
            await self._open(identity)
            if self.ready:
                await self.active[identity].sessions.resume(identity)
        return {"ok": True, "code": "DREAM_STARTED", "data": {"session": identity}}

    async def _fork(self, parent, command_id, task, cwd, refs):
        if parent.count("/") >= 2:
            return {"ok": False, "code": "FORK_DEPTH_LIMIT", "error": "已到第三级，请自行处理或向主线说明阻碍。"}
        identity = f"{parent}/{command_id}"
        if identity not in self.active:
            if refs and not can_share(await self.active[parent].runtime.snapshot(parent), refs):
                return {"ok": False, "code": "INVALID_ATTACHMENT", "error": "只能转交当前会话收到的附件。"}
            if cwd is None:
                directory = self._fork_directory(identity)
                directory.mkdir(parents=True, exist_ok=True)
            else:
                root = bound_directory(await self.active[parent].runtime.snapshot(parent))
                directory = delegation_directory(bind_files(FileWorkspace(root)), cwd)
                if isinstance(directory, dict):
                    return directory
            await self.store.create(identity, directory=directory, initial_fact={
                "fact_type": FORK_FACT, "source": parent, "delivery_id": command_id,
                "causation_id": await self._origin(parent, command_id),
                "data": {
                    "parent": parent, "address": identity, "task": task, "directory": str(directory),
                    "instruction": "你是并行分身。只执行本次委派，之前的对话是背景。进度、结果、阻碍和待确认问题"
                                   "都只用 send 发给 main。可用 path 附上成果文件。不要直接联系用户，不使用 send_message 或 ask_user。"
                                   "汇报后没有其他工作时调用 rest。",
                },
                "requests_decision": True,
            }, materials=(self.attachments.for_session(parent), refs) if refs else None)
            await self._open(identity)
            if self.ready:
                await self.active[identity].sessions.resume(identity)
        events = await self.store.journal(identity).snapshot(identity)
        return {"ok": True, "code": "FORKED",
                "data": {"address": identity, "directory": str(bound_directory(events))}}


@asynccontextmanager
async def open_main_session(
    home: KondenHome, config: AssistantConfig, sink: DeliverySink, *, workspace: Path | None = None,
) -> AsyncIterator[MainSession]:
    """Open the sole user-facing session and resume its durable descendants."""
    with hold_data_root(home):
        async with AsyncExitStack() as resources:
            host = _SessionHost(home, config, sink, resources)
            try:
                yield await host.start(workspace)
            finally:
                host.ready = False
