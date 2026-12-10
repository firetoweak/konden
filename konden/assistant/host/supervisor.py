from __future__ import annotations

import asyncio
import contextlib
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
import hashlib
from inspect import isawaitable
import json
import multiprocessing
import os
from pathlib import Path
import sys
from uuid import uuid4

from konden.assistant.agent_git import GitWorkspace
from konden.assistant.agent_messages import (
    CREATE_GROUP,
    LIST_COLLEAGUES,
    SEND_FILE,
    SEND_GROUP_MESSAGE,
    SEND_MESSAGE,
    USER_RECIPIENT,
)
from konden.assistant.agents import (
    AGENT_CREATED,
    AGENT_RENAMED,
    ROUTINES_UNWATCHED,
    AgentCreated,
    AgentRecord,
    AgentRenamed,
    ProjectLinked,
    RoutinesUnwatched,
    fact_arguments,
    parse_agent_fact,
    project_agent,
)
from konden.assistant.agents import (
    SOURCE as AGENT_SOURCE,
)
from konden.assistant.attachments import AttachmentGateway, AttachmentRejected
from konden.assistant.builtin_tools import bind_files
from konden.assistant.clarification import (
    ANSWER_SOURCE,
    DEADLINE_REACHED,
    SCHEDULE_PREFIX,
    has_answer,
    is_retired_question_id,
    questions_by_id,
)
from konden.assistant.compact.host import CompactHost
from konden.assistant.control import (
    pending_approval_views,
    project_control,
    project_control_message,
)
from konden.assistant.external_execution import TOOLS as EXTERNAL_TOOLS
from konden.assistant.host.agent_groups import AgentGroups
from konden.assistant.host.agent_lifecycle import AgentLifecycle
from konden.assistant.host.agent_messages import AgentMessages
from konden.assistant.host.agent_projects import AgentProjects, ProjectLinkRefused
from konden.assistant.host.agent_roster import (
    AgentDeletedError,
    AgentNameTaken,
    AgentNotFound,
    AgentRoster,
)
from konden.assistant.host.agent_worktrees import AgentWorktrees, GitWorktree
from konden.assistant.host.commands import CommandHost
from konden.assistant.host.external_execution import ExternalExecution
from konden.assistant.host.ipc import (
    PipePeer,
    ProcessFailure,
    WorkerFailed,
    finish_on_cancel,
)
from konden.assistant.host.llm_port import complete_llm_chat
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.spawn import start_worker, terminate_worker
from konden.assistant.host.worker import worker_main
from konden.assistant.proactive_records import (
    REVIEW_INTENT,
    REVIEW_NAME,
    ProactiveRecords,
)
from konden.assistant.sessions import session_view
from konden.assistant.subtasks import (
    CLOSED_FACT,
    FINISH_BLOCKED,
    FINISH_PAUSE_REQUESTED,
    FINISH_REQUESTED,
    RETURN_FACT,
    child_finished_result,
    closed_arguments,
    instructed_result,
    instruction_arguments,
    persist_return,
    project_delegate_intents,
    project_failed_delegations,
    project_finish,
    project_parent,
    project_pending,
    project_returned,
    project_task,
    reply_arguments,
    return_data,
    task_from_arguments,
)
from konden.assistant.workspaces import (
    bound_directory,
    bound_workspace,
    bound_workspace_id,
)
from konden.automation.absence import (
    ABSENCE_REVIEW_SECONDS,
    AWAY_BEFORE_ASK,
    PAUSED_TEXT,
    RESUME_REQUESTED,
    RESUME_SOURCE,
    RESUMED_TEXT,
    counts_since,
    next_absence_action,
)
from konden.automation.once import (
    SOURCE as AUTOMATION_SOURCE,
)
from konden.automation.once import (
    TIME_REACHED,
    OneShotClock,
    OneShotSchedules,
    ScheduledCheck,
    ScheduleDeliveryUnavailable,
)
from konden.automation.routine_tool import (
    LIST_ROUTINES,
    SAVE_ROUTINE,
    SET_ROUTINE_STATE,
)
from konden.automation.routines import (
    ROUTINE_DUE,
    RoutineClock,
    RoutineFire,
    RoutineNotFound,
    RoutineStore,
)
from konden.config import write_json
from konden.events.ingress import EventIngress, SessionInfo
from konden.events.tool import LIST as EVENT_LIST
from konden.events.tool import TOOLS as EVENT_TOOLS
from konden.events.tool import UNSUBSCRIBE as EVENT_UNSUBSCRIBE
from konden.events.types import DeliveryUnavailable, TargetDeleted
from konden.execution.local.windows_job import WindowsJob
from konden.filesystem.registry import WorkspaceRegistry
from konden.filesystem.workspace import EnvironmentInputError
from konden.runtime import AgentRuntime, DomainFactCommitted, SqliteJournal, replay


@dataclass
class Worker:
    process: object
    peer: PipePeer
    reader: asyncio.Task | None = None
    requests: int = 0
    idle_revision: int | None = None
    stopping: bool = False
    exited: asyncio.Event = field(default_factory=asyncio.Event)
    failure: WorkerFailed | None = None
    transition: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    idle_has_open_subtasks: bool = False
    running: bool = False
    returned: tuple[str, dict] | None = None
    intentionally_stopped: bool = False
    active_preview: str | None = None
    active_thinking: str | None = None
    live_tools: dict[str, str] = field(default_factory=dict)


async def _emit(emitted) -> None:
    if isawaitable(emitted):
        await emitted


class HostSupervisor:
    """One local owner, one process per active Session. No Runtime projection."""

    def __init__(
        self,
        store: SessionStore,
        config_factory,
        home,
        sink,
        *,
        llm,
        command_environment=None,
        models=None,
        context_usage_sink=None,
        conversation_status_sink=None,
        tool_progress_sink=None,
        preview_sink=None,
        thinking_sink=None,
        subtask_output_sink=None,
        session_activity_sink=None,
        session_failed_sink=None,
        schedule_changed_sink=None,
        group_changed_sink=None,
        workspaces=None,
    ):
        self.store = store
        self.config_factory = config_factory
        self.home = home
        self.sink = sink
        self.llm = llm
        # 启动来源的副本；不跟随产品 PATH 补全或后续 Worker 环境变化。
        self.command_environment = dict(
            os.environ if command_environment is None else command_environment
        )
        self.models = models
        self.context_usage_sink = context_usage_sink
        self.conversation_status_sink = conversation_status_sink
        self.tool_progress_sink = tool_progress_sink
        self.preview_sink = preview_sink
        self.thinking_sink = thinking_sink
        self.subtask_output_sink = subtask_output_sink
        self.session_activity_sink = session_activity_sink
        self.session_failed_sink = session_failed_sink
        self.schedule_changed_sink = schedule_changed_sink
        self.group_changed_sink = group_changed_sink
        self.workers: dict[str, Worker] = {}
        self.watchers: set[asyncio.Task] = set()
        self.locks: dict[str, asyncio.Lock] = {}
        self.failures: asyncio.Queue[WorkerFailed] = asyncio.Queue()
        self.intentionally_stopped: set[str] = set()
        self._finishing: dict[str, asyncio.Task] = {}
        self.selections: dict[str, str] = {}
        self.selecting: dict[str, str] = {}
        self.selection_locks: dict[str, asyncio.Lock] = {}
        self.turn_locks: dict[str, asyncio.Lock] = {}
        self._current_failures: dict[str, str] = {}
        self.closed = False
        self.compact = CompactHost(self)
        self.job = WindowsJob.create() if os.name == "nt" else None
        self.commands = CommandHost(self) if sys.platform in {"win32", "linux", "darwin"} else None
        self.automation = OneShotClock(
            OneShotSchedules(home.state_root / "automation.sqlite")
        )
        self._automation_task: asyncio.Task[None] | None = None
        self.routines = RoutineClock(RoutineStore(home.state_root / "routines.sqlite"))
        self._routine_task: asyncio.Task[None] | None = None
        self.events = EventIngress(home.state_root, self._deliver_event, self._describe_session)
        self._events_task: asyncio.Task[None] | None = None
        self._absence_task: asyncio.Task[None] | None = None
        self.workspaces = (
            workspaces
            if workspaces is not None
            else WorkspaceRegistry.load(home.workspaces_path)
        )
        self.agents = AgentRoster(store)
        self.lifecycle = AgentLifecycle(self)
        self.agent_messages = AgentMessages(self)
        self.agent_groups = AgentGroups(self)
        self.external_execution = ExternalExecution(self)
        self.agent_worktrees = AgentWorktrees(home, self.command_environment)
        self.agent_projects = AgentProjects(self)
        self._agent_creation_lock = asyncio.Lock()

    async def resume_unfinished_sessions(self) -> None:
        """进程刚起来时，上一个进程里还会自己往下走的顶层会话接着推进。

        长期 Agent 自动续跑；已开始而结果未知的操作交给模型核对。
        父会话即使已静止，未结束的委派和未完成的控制准备、已批准执行仍要恢复。
        只等外部输入的会话保持静止；子会话只由父恢复时带起来。

        此刻没有任何 Worker，上一个进程留下的未完成 Attempt 先按接管记下，
        否则判断看到的是一条永远等不到结果的命令。
        """

        unfinished = []
        command_sessions = []
        joining = []
        renames = []
        agent_births = {}
        for path in self.store.journals():
            journal = SqliteJournal(path)
            session_id = await journal.session_identity()
            await journal.prepare_recovery(session_id)
            events = await journal.snapshot(session_id)
            command_sessions.append((session_id, events))
            if project_parent(events) is not None:
                continue
            state = replay(session_id, events).state
            agent = project_agent(events)
            if agent is not None:
                renames.extend(event for event in events if isinstance(event.payload, DomainFactCommitted)
                               and event.payload.fact_type == AGENT_RENAMED
                               and event.payload.data["session_id"] == session_id)
                if agent.deleted:
                    continue
                born = next(event.occurred_at for event in events
                            if isinstance(event.payload, DomainFactCommitted)
                            and event.payload.fact_type == AGENT_CREATED)
                agent_births[session_id] = (agent, born)
                await self._ensure_proactive(agent)
            if agent is not None and ((path.parent / "agent-creation.json").exists() or not state.steps):
                joining.append(agent)
                continue
            controls = project_control(events).states
            if (session_view(state).should_wake or project_pending(events)
                    or any(control.phase == "approved" for control in controls)):
                unfinished.append(session_id)
        await self.lifecycle.recover()
        await self.review_absence()
        for session_id, events in command_sessions:
            if not await self.lifecycle.is_deleted(session_id) and await self.external_execution.restore(session_id, events):
                unfinished.append(session_id)
        if self.commands is not None:
            for session_id, events in command_sessions:
                if not await self.lifecycle.is_deleted(session_id):
                    await self.commands.restore(session_id, events)
        await self.agent_projects.recover()
        for session_id, _events in command_sessions:
            events = await self.store.journal(session_id).snapshot(session_id)
            if project_finish(events) is not None:
                await self._complete_child_finish(session_id)
        await self.agent_groups.prepare_recovery()
        for agent in joining:
            pending = self.store.require(agent.session_id).parent / "agent-creation.json"
            if not pending.exists():
                # Repair Agents created before creation recovery was recorded explicitly.
                born = agent_births[agent.session_id][1]
                colleagues = [sid for sid, (other, time) in agent_births.items()
                              if time < born]
                write_json(pending, {"colleagues": colleagues})
            await self._finish_agent_creation(agent)
        for event in renames:
            await self._notify_rename(event)
        await self.agent_groups.recover()
        for session_id in dict.fromkeys(unfinished):
            if not await self.lifecycle.is_deleted(session_id):
                await self.resume(session_id)
        for entry in await self.agents.list(include_deleted=True):
            if entry.deleted:
                await self.lifecycle.notify(entry.session_id)

    async def _git_workspace(self, session_id) -> GitWorkspace | None:
        agent = await self.agents.by_session(session_id)
        if agent is None:
            task = project_task(await self.store.journal(session_id).snapshot(session_id))
            if task is not None:
                agent = await self.agents.by_session(task.parent_session_id)
        return None if agent is None else GitWorkspace(agent.name)

    async def has_active_children(self, session_id: str, workspace_id: str) -> bool:
        # Children share all the parent's project files; unlink only after stop_subtask.
        return bool(project_pending(await self.store.journal(session_id).snapshot(session_id))) or any(
            live.owner == session_id for live in self.external_execution.live.values())

    async def _copy_worktree_file(self, session_id: str, relative: str) -> dict:
        """Snapshot one Bot directory file into the session attachments the person can download."""
        if type(relative) is not str or not relative.strip() or Path(relative).is_absolute() or ".." in Path(relative).parts:
            return {"ok": False, "code": "INVALID_PATH", "error": "path 必须是工作区内的相对路径。"}
        agent = await self.agents.by_session(session_id)
        if agent is None:
            return {"ok": False, "code": "FILE_REQUIRES_AGENT", "error": "只有 Agent 能把工作区文件交给人。"}
        root = agent.directory.resolve()
        target = (root / relative).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return {"ok": False, "code": "FILE_NOT_FOUND", "error": "工作区里没有这个文件。"}
        try:
            with target.open("rb") as stream:
                saved = AttachmentGateway(self.store.root).for_session(session_id).save_file_stream(stream, target.name)
        except (OSError, AttachmentRejected):
            return {"ok": False, "code": "FILE_UNREADABLE", "error": "这个文件无法读取，或名称不能作为附件。"}
        return {"attachment_id": saved.attachment_id, "name": saved.name, "size": saved.size}

    async def _project_operation(self, operation, session_id, arguments):
        projects = self.agent_projects
        if operation == "agent_land":
            return await projects.land(session_id, arguments["project"])
        if operation == "agent_sync":
            return await projects.sync(session_id, arguments["project"])
        if operation == "agent_unlink":
            linked = await projects.unlink(session_id, arguments["project"], f"unlink:{arguments['delivery_id']}")
            return {"ok": True, "code": "PROJECT_UNLINKED", "data": {"project": linked.name}}
        project = projects.resolve(name=arguments.get("project"), path=arguments.get("path"))
        linked = await projects.link(session_id, project, f"link:{arguments['delivery_id']}")
        return {"ok": True, "code": "PROJECT_LINKED", "data": {"project": linked.name, "directory": linked.worktree}}

    async def link_project_by_user(self, session_id: str, *, workspace_id: str | None, path: str | None):
        project = self.agent_projects.resolve(workspace_id=workspace_id, path=path)
        return await finish_on_cancel(self.agent_projects.link(session_id, project, f"link:user:{uuid4().hex}"))

    async def unlink_project_by_user(self, session_id: str, name: str):
        return await finish_on_cancel(self.agent_projects.unlink(session_id, name, f"unlink:user:{uuid4().hex}"))

    async def _route(self, operation, session_id, arguments, *, worker=None):
        if operation in {"command_execute", "delegate_external", "instruct_external", "decide_external_request", "schedule_once", *EVENT_TOOLS, CREATE_GROUP, SEND_MESSAGE, SEND_GROUP_MESSAGE}:
            events = await self.store.journal(session_id).snapshot(session_id)
            if project_task(events) is not None and (project_finish(events) is not None or project_returned(events)):
                return {"ok": False, "code": "CHILD_FINISHED", "error": "这条工作线正在结束或已经结束，不能启动新工作。"}
        if operation in EXTERNAL_TOOLS:
            return await self.external_execution.operate(operation, session_id, arguments)
        if operation == LIST_COLLEAGUES:
            return await self.agent_messages.colleagues(session_id)
        if operation == SEND_MESSAGE:
            return await self.agent_messages.send(session_id, arguments)
        if operation == SEND_GROUP_MESSAGE:
            return await self.agent_messages.send_group(session_id, arguments)
        if operation == CREATE_GROUP:
            return await self.agent_groups.create_from_bot(session_id, arguments)
        if operation == SEND_FILE:
            attachment = await self._copy_worktree_file(session_id, arguments["path"])
            if attachment.get("ok") is False:
                return attachment
            if self.sink is not None:
                await _emit(self.sink(session_id, arguments["output_id"], arguments["text"]))
            return {"attachment": attachment}
        if operation in {"agent_land", "agent_sync", "agent_link", "agent_unlink"}:
            try:
                return await finish_on_cancel(self._project_operation(operation, session_id, arguments))
            except ProjectLinkRefused as refused:
                return refused.result()
        if operation in {"command_execute", "command_query", "command_read", "command_stop", "command_list",
                         "command_interrupt", "command_pause", "command_resume"}:
            if self.commands is None:
                raise RuntimeError("Background commands require Windows, Linux or macOS")
            return await self.commands.route(operation, session_id, arguments)
        if operation == "model_settings":
            if self.models is not None:
                return self.models.for_decision(session_id, apply=arguments["apply"])
            return None
        if operation == SAVE_ROUTINE:
            result = self.routines.store.save(
                arguments["command_id"], session_id, routine_id=arguments["routine_id"],
                name=arguments["name"], intent=arguments["intent"], schedule=arguments["schedule"])
            self.routines.changed.set()
            await self._emit_schedule_changed(session_id)
            return result
        if operation == SET_ROUTINE_STATE:
            result = self.routines.store.set_state(
                arguments["command_id"], session_id, arguments["routine_id"], arguments["state"])
            self.routines.changed.set()
            await self._emit_schedule_changed(session_id)
            return result
        if operation == LIST_ROUTINES:
            return {"ok": True, "code": "ROUTINES_READ", "data": {"routines": [
                routine.for_model() for routine in self.routines.store.list(session_id)]}}
        if operation == "cancel_schedule":
            code = self.automation.cancel(
                arguments["command_id"], session_id, arguments["schedule_id"],
            )
            if code == "CANCELLED":
                await self._emit_schedule_changed(session_id)
            return code
        if operation == "schedule_once":
            started_at = arguments.get("started_at")
            if started_at is not None:
                started_at = datetime.fromisoformat(started_at)
                if started_at.tzinfo is not UTC:
                    raise ValueError("schedule started_at must use UTC")
            schedule = self.automation.register(
                arguments["schedule_id"],
                session_id,
                arguments["delay_seconds"],
                arguments["purpose"],
                started_at=started_at,
            )
            if schedule.schedule_id.startswith(SCHEDULE_PREFIX):
                question_id = schedule.schedule_id.removeprefix(SCHEDULE_PREFIX)
                if has_answer(await self.store.journal(session_id).snapshot(session_id), question_id):
                    self._cancel_answered_deadline(session_id, schedule.schedule_id)
            await self._emit_schedule_changed(session_id)
            return {
                "schedule_id": schedule.schedule_id,
                "due_at": schedule.due_at.astimezone().isoformat(),
                "purpose": schedule.purpose,
            }
        if operation == "llm_chat":
            if worker is None:
                worker = self.workers[session_id]

            async def on_delta(text):
                await worker.peer.send(("delta", worker.peer.active_request_id, text))

            async def on_reasoning_delta(text):
                await worker.peer.send(
                    ("reasoning_delta", worker.peer.active_request_id, text)
                )

            return await complete_llm_chat(
                self.llm, arguments, on_delta, on_reasoning_delta, session_id=session_id
            )
        if operation == "compact_boundary":
            return await self.compact.boundary(session_id, arguments)
        if operation == "compact_complete":
            return await self.compact.complete(session_id, arguments)
        if operation in {"output", "subtask_output"}:
            if self.compact.store.reader_job(session_id) is not None:
                return None
            sink = self.sink if operation == "output" else self.subtask_output_sink
            if sink is not None:
                await _emit(sink(session_id, arguments["output_id"], arguments["text"]))
            if worker is not None and worker.active_preview == arguments["output_id"]:
                worker.active_preview = None
            return None
        if operation == "create_child":
            initial_fact = dict(arguments)
            expected_task = task_from_arguments(session_id, initial_fact)
            parent_events = await SqliteJournal(self.store.require(expected_task.parent_session_id)).snapshot(expected_task.parent_session_id)
            child_workspace_id = bound_workspace_id(parent_events)
            child_directory = bound_directory(parent_events)
            async with self.locks.setdefault(session_id, asyncio.Lock()):
                if expected_task.cwd is not None:
                    parent_workspace = bound_workspace(expected_task.parent_session_id, parent_events, self.workspaces)
                    directory = (parent_workspace.task_root / expected_task.cwd).resolve()
                    if not directory.is_dir():
                        return {"ok": False, "code": "CWD_NOT_FOUND", "error": "子任务工作目录不存在。"}
                    try:
                        bind_files(
                            parent_workspace,
                            personal_root=child_directory,
                            materials_root=AttachmentGateway(self.store.root).for_session(expected_task.parent_session_id).files.materials,
                            colleague_roots=(self.home.agent_directories_root, self.home.agent_worktrees_root)
                            if child_directory is not None else (),
                        ).resolver.resolve(str(directory), access="write")
                    except EnvironmentInputError as error:
                        return {"ok": False, "code": error.code, "error": str(error)}
                if not self.store.path(session_id).parent.exists():
                    await self.store.create(
                        session_id,
                        workspace_id=child_workspace_id, directory=child_directory,
                        initial_fact=initial_fact,
                    )
                    if self.models is not None:
                        self.models.initialize_session(session_id, parent=expected_task.parent_session_id)
                else:
                    events = await SqliteJournal(
                        self.store.require(session_id)
                    ).snapshot(session_id)
                    if project_task(events) != expected_task:
                        raise ValueError(
                            "existing child Session does not match start_subtask intent"
                        )
                    if bound_workspace_id(events) != child_workspace_id or bound_directory(events) != child_directory:
                        raise ValueError(
                            "existing child Session workspace does not match parent"
                        )
            # start_subtask acknowledges durable creation, not successful initialization.
            activation = asyncio.create_task(
                self.request("fact", session_id, initial_fact)
            )
            self._track(session_id, activation)
            return {"ok": True}
        if operation == "reclaim_child":
            return await finish_on_cancel(self._request_child_reclaim(session_id, arguments))
        if operation == "instruct_child":
            return await self._instruct_child(session_id, arguments)
        if operation == "child_message":
            return await self._child_message(session_id, arguments)
        if operation == "finish_child":
            return await self._finish_child(session_id, arguments)
        if operation in EVENT_TOOLS:
            return await self._event_operation(operation, session_id, arguments)
        if operation == "list_subtasks":
            return await self._list_subtasks(session_id)
        return await self.request(operation, session_id, arguments)

    def start_automation(self, group: asyncio.TaskGroup) -> None:
        self._automation_task = group.create_task(
            self.automation.run(self._deliver_scheduled, self._emit_schedule_changed),
            name="assistant-one-shot-clock",
        )
        self._routine_task = group.create_task(
            self.routines.run(self._deliver_routine, self._emit_schedule_changed),
            name="assistant-routine-clock",
        )
        self._absence_task = group.create_task(
            self._review_absence_loop(), name="assistant-absence-review",
        )
        self._events_task = group.create_task(self.events.run(), name="assistant-event-ingress")

    async def _deliver_event(self, session_id, fact):
        try:
            await self.request("fact", session_id, fact)
        except AgentDeletedError as error:
            raise TargetDeleted(session_id) from error
        except (WorkerFailed, ConnectionError) as error:
            raise DeliveryUnavailable("目标 Bot 暂时无法接收事件，稍后重试。") from error

    async def _describe_session(self, session_id):
        if not self.store.path(session_id).is_file():
            return None
        events = await self.store.journal(session_id).snapshot(session_id)
        task = project_task(events)
        if task is None:
            agent = project_agent(events)
            return SessionInfo(session_id, agent is not None and agent.deleted)
        parent = await self.agents.by_session(task.parent_session_id)
        if parent is None or parent.deleted:
            return SessionInfo(task.parent_session_id, True)
        return SessionInfo(task.parent_session_id, project_returned(events))

    async def _event_operation(self, operation, session_id, arguments):
        if operation == EVENT_LIST:
            return await self.events.list(session_id)
        if operation == EVENT_UNSUBSCRIBE:
            return await self.events.unsubscribe(session_id, arguments.get("subscription_id"),
                                                 command_id=arguments["command_id"])
        fields = {key: value for key, value in arguments.items() if key != "command_id"}
        return await self.events.subscribe(arguments["command_id"], session_id, fields)

    async def _deliver_routine(self, fire: RoutineFire) -> None:
        try:
            await self.request("fact", fire.session_id, {
                "fact_type": ROUTINE_DUE,
                "data": {
                    "routine_id": fire.routine_id,
                    "name": fire.name,
                    "intent": fire.intent,
                    "planned_at": fire.planned_at.isoformat(),
                    "fired_at": fire.fired_at.isoformat(),
                },
                "delivery_id": fire.fire_id,
                "source": AUTOMATION_SOURCE,
                "requests_decision": True,
                "causation_id": fire.fire_id,
            })
        except AgentDeletedError:
            return
        except WorkerFailed as error:
            raise ScheduleDeliveryUnavailable(fire.fire_id) from error

    def list_routines(self, session_id: str):
        return self.routines.store.list(session_id)

    def routine_fires(self, session_id: str, routine_id: str):
        return self.routines.store.fires(session_id, routine_id)

    async def set_routine_state_by_user(self, session_id: str, routine_id: str, state: str):
        """The app's pause, resume and delete buttons; an Agent cannot undo a person's pause."""
        if await self.lifecycle.is_deleted(session_id):
            raise AgentDeletedError(session_id)
        routine = next((item for item in self.routines.store.list(session_id) if item.routine_id == routine_id), None)
        if routine is None:
            raise RoutineNotFound(routine_id)
        updated = self.routines.store.set_state_by_user(routine_id, state)
        self.routines.changed.set()
        await self._emit_schedule_changed(session_id)
        return updated

    def note_web_connected(self) -> None:
        self.routines.store.note_connected(datetime.now(UTC))

    def note_web_disconnected(self) -> None:
        self.routines.store.note_disconnected(datetime.now(UTC))

    def absence_watches(self):
        return self.routines.store.watches()

    async def answer_absence(self, session_id: str, action: str) -> None:
        """The person's inbox choice restores only work paused for their absence."""
        if await self.agents.by_session(session_id) is None:
            raise AgentNotFound(session_id)
        if action not in {"stop", "continue"}:
            raise ValueError(action)
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            await self._complete_absence_resumes(session_id)
            if action == "stop":
                watch = self.routines.store.pause_for_absence(session_id)
                await self._finish_absence_pause(watch)
            else:
                watch = self.routines.store.watch(session_id)
                if watch is not None:
                    if watch.phase == "paused" and not watch.fact_recorded:
                        await self._finish_absence_pause(watch)
                    await AgentRuntime(self.store.journal(session_id), None, {}).receive_domain_fact(
                        session_id, RESUME_REQUESTED, {
                            "resume_at": datetime.now(UTC).isoformat(), "routine_ids": list(watch.paused_ids),
                            "subscription_ids": self.events.absence_paused(session_id),
                        }, source=RESUME_SOURCE,
                        delivery_id=f"absence:{session_id}:resume-request:{watch.asked_at.isoformat()}",
                        requests_decision=False,
                    )
                    await self._complete_absence_resumes(session_id)
        self.routines.changed.set()
        await self._emit_schedule_changed(session_id)

    async def review_absence(self, now: datetime | None = None) -> None:
        """Finish committed choices before deciding whether to ask or pause."""
        now = now or datetime.now(UTC)
        store = self.routines.store
        last_seen, connections = store.presence()
        for entry in await self.agents.list():
            session_id = entry.session_id
            async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
                await self._complete_absence_resumes(session_id)
                watch = store.watch(session_id)
                action = next_absence_action(
                    present=connections > 0, now=now, last_seen=last_seen, watch=watch, reports=0, triggers=0)
                if action in {"pause", "record_fact"}:
                    await self._finish_absence_pause(store.pause_for_absence(session_id))
                    await self._emit_schedule_changed(session_id)
                if watch is not None or connections > 0 or (last_seen is not None and now - last_seen < AWAY_BEFORE_ASK):
                    continue
                if not (any(item.state == "active" for item in store.list(session_id))
                        or self.events.has_active(session_id)):
                    continue
                events = await self.store.journal(session_id).snapshot(session_id)
                reports, triggers = counts_since(session_id, events, last_seen)
                if next_absence_action(
                    present=False, now=now, last_seen=last_seen, watch=None, reports=reports, triggers=triggers,
                ) == "ask":
                    store.ask_absence(session_id, now)
                    await self._emit_schedule_changed(session_id)

    async def _complete_absence_resumes(self, session_id: str) -> None:
        events = await self.store.journal(session_id).snapshot(session_id)
        acknowledged = {event.delivery.delivery_id for event in events
                        if event.delivery is not None and event.delivery.source == AGENT_SOURCE
                        and isinstance(event.payload, DomainFactCommitted)
                        and event.payload.fact_type == ROUTINES_UNWATCHED}
        for event in events:
            if not isinstance(event.payload, DomainFactCommitted) or event.payload.fact_type != RESUME_REQUESTED:
                continue
            if event.delivery is None or event.delivery.source != RESUME_SOURCE:
                raise ValueError("absence resume request has no operation identity")
            identity = event.delivery.delivery_id
            if identity + ":resumed" in acknowledged:
                continue
            data = event.payload.data
            at = datetime.fromisoformat(data["resume_at"])
            subscriptions = await self.events.resume_absence(
                session_id, at, operation_id=identity, subscription_ids=tuple(data["subscription_ids"]))
            restored = self.routines.store.resume_absence(
                session_id, at, operation_id=identity, routine_ids=tuple(data["routine_ids"]))
            await self._tell_absence(session_id, "resumed", restored, at, subscriptions,
                                     delivery_id=identity + ":resumed")
            self.routines.changed.set()
            await self._emit_schedule_changed(session_id)

    async def _review_absence_loop(self) -> None:
        while True:
            await asyncio.sleep(ABSENCE_REVIEW_SECONDS)
            if self.closed:
                return
            await self.review_absence()

    async def _finish_absence_pause(self, watch) -> None:
        if watch.fact_recorded:
            return
        identity = f"absence:{watch.session_id}:paused:{watch.asked_at.isoformat()}"
        events = await self.store.journal(watch.session_id).snapshot(watch.session_id)
        recorded = any(event.delivery is not None and event.delivery.source == AGENT_SOURCE
                       and event.delivery.delivery_id == identity
                       and isinstance(event.payload, DomainFactCommitted)
                       and event.payload.fact_type == ROUTINES_UNWATCHED for event in events)
        if not recorded:
            await self.events.pause_for_absence(watch.session_id)
            await self._tell_absence(watch.session_id, "paused", watch.paused_ids, watch.asked_at,
                                     self.events.absence_paused(watch.session_id))
        self.routines.store.mark_absence_told(watch.session_id)

    async def _tell_absence(self, session_id: str, action: str, routine_ids, asked_at: datetime,
                           subscription_ids=(), *, delivery_id: str | None = None) -> None:
        """Record the result on the Agent's timeline without starting a turn."""
        text = PAUSED_TEXT if action == "paused" else RESUMED_TEXT
        identity = asked_at.isoformat()
        await AgentRuntime(SqliteJournal(self.store.require(session_id)), None, {}).receive_domain_fact(
            session_id, **fact_arguments(
                RoutinesUnwatched(action=action, routine_ids=list(routine_ids),
                                 subscription_ids=list(subscription_ids), text=text,
                                 resumed_at=identity if action == "resumed" else None),
                delivery_id=delivery_id or f"absence:{session_id}:{action}:{identity}",
            ),
        )

    async def _emit_schedule_changed(self, session_id: str) -> None:
        if self.schedule_changed_sink is None:
            return
        emitted = self.schedule_changed_sink(session_id)
        if isawaitable(emitted):
            await emitted

    async def _deliver_scheduled(
        self, schedule: ScheduledCheck, fired_at
    ) -> None:
        try:
            if schedule.schedule_id.startswith(SCHEDULE_PREFIX):
                question_id = schedule.schedule_id.removeprefix(SCHEDULE_PREFIX)
                # The clock retires outstanding reminders for cards from before the upgrade.
                if is_retired_question_id(question_id):
                    return
                # Serialize with Web answers, including an answer committed just before a Host crash.
                async with self.turn_locks.setdefault(schedule.session_id, asyncio.Lock()):
                    events = await self.store.journal(schedule.session_id).snapshot(schedule.session_id)
                    question = questions_by_id(events)[question_id]
                    if not has_answer(events, question_id):
                        await self.request("fact", schedule.session_id, {
                            "fact_type": DEADLINE_REACHED,
                            "data": {"question_id": question_id, "plan": schedule.purpose,
                                     "planned_at": schedule.due_at.isoformat(), "fired_at": fired_at.isoformat()},
                            "delivery_id": schedule.schedule_id, "source": AUTOMATION_SOURCE,
                            "requests_decision": True, "causation_id": question.event_id,
                        })
                return
            await self.request(
                "fact",
                schedule.session_id,
                {
                    "fact_type": TIME_REACHED,
                    "data": {
                        "schedule_id": schedule.schedule_id,
                        "purpose": schedule.purpose,
                        "planned_at": schedule.due_at.isoformat(),
                        "fired_at": fired_at.isoformat(),
                    },
                    "delivery_id": schedule.schedule_id,
                    "source": AUTOMATION_SOURCE,
                    "requests_decision": True,
                    "causation_id": schedule.schedule_id,
                },
            )
        except AgentDeletedError:
            return
        except WorkerFailed as error:
            raise ScheduleDeliveryUnavailable(schedule.schedule_id) from error

    def next_scheduled_check(self, session_id: str) -> ScheduledCheck | None:
        return self.automation.schedules.next_pending(session_id, exclude_prefix=SCHEDULE_PREFIX)

    def _cancel_answered_deadline(self, session_id: str, schedule_id: str):
        return self.automation.cancel("answered:" + schedule_id, session_id, schedule_id)

    async def _start(self, session_id):
        path = self.store.require(session_id)
        events = await SqliteJournal(path).snapshot(session_id)
        is_subtask = project_parent(events) is not None
        reader_job = self.compact.store.reader_job(session_id)
        # Background compaction keeps the source's execution root and assembly.
        git_workspace = await self._git_workspace(session_id if reader_job is None else reader_job["source"])
        # close() may have taken its Worker snapshot while the Journal read waited.
        if self.closed:
            raise RuntimeError("Host closed")
        if await self.lifecycle.is_deleted(session_id):
            raise AgentDeletedError(session_id)
        context = multiprocessing.get_context("spawn")
        local, remote = context.Pipe()
        worker = None

        async def signal(kind, *values):
            if kind == "timing":
                from konden.timing import emit_worker_timing
                emit_worker_timing(values[0])
            elif kind == "usage":
                if (
                    self.context_usage_sink is not None
                    and self.compact.store.reader_job(session_id) is None
                ):
                    emitted = self.context_usage_sink(*values)
                    if isawaitable(emitted):
                        await emitted
            elif kind == "tool":
                _, phase, command_id, name, _ = values
                if phase == "start":
                    worker.live_tools[command_id] = name
                else:
                    worker.live_tools.pop(command_id, None)
                if (
                    self.tool_progress_sink is not None
                    and self.compact.store.reader_job(session_id) is None
                ):
                    emitted = self.tool_progress_sink(*values)
                    if isawaitable(emitted):
                        await emitted
            elif kind == "preview":
                if is_subtask and self.subtask_output_sink is None:
                    return
                _, phase, output_id, _ = values
                if phase == "started":
                    worker.active_preview = output_id
                elif phase == "aborted":
                    worker.active_preview = None
                if (
                    self.preview_sink is not None
                    and self.compact.store.reader_job(session_id) is None
                ):
                    await _emit(self.preview_sink(*values))
            elif kind == "thinking":
                if is_subtask and self.subtask_output_sink is None:
                    return
                _, phase, output_id, _ = values
                if phase == "started":
                    worker.active_thinking = output_id
                elif phase in {"finished", "aborted"}:
                    worker.active_thinking = None
                if (
                    self.thinking_sink is not None
                    and self.compact.store.reader_job(session_id) is None
                ):
                    await _emit(self.thinking_sink(*values))
            elif kind == "session_failed":
                await self._emit_session_failed(*values)
            elif kind == "idle":
                was_running = worker.running
                worker.idle_revision = values[0]
                worker.idle_has_open_subtasks = values[1]
                worker.running = False
                worker.changed.set()
                await self._stop_idle(session_id, worker)
                if was_running:
                    await self._emit_session_activity(session_id, "idle")
            elif kind == "busy":
                self._current_failures.pop(session_id, None)
                worker.idle_revision = None
                worker.idle_has_open_subtasks = False
                worker.running = True
                worker.stopping = False
                worker.transition.set()
                worker.changed.set()
                await self._emit_session_activity(session_id, "running")
            elif kind == "stopping":
                worker.stopping = True
                worker.changed.set()
            elif kind == "failure":
                worker.failure = WorkerFailed(session_id, values[0])
                worker.changed.set()
            elif kind == "return":
                worker.returned = tuple(values)
            else:
                raise ValueError(f"Unknown Host signal: {kind}")

        async def route(operation, target, arguments):
            if target != session_id and operation in {
                CREATE_GROUP, SEND_MESSAGE, SEND_GROUP_MESSAGE, LIST_COLLEAGUES, "llm_chat",
                *EXTERNAL_TOOLS,
            }:
                raise ValueError("request does not belong to this Worker")
            return await self._route(
                operation,
                target,
                arguments,
                worker=worker,
            )

        peer = PipePeer(local, route, signal, peer_alive=lambda: worker.process.is_alive())
        # Pipe handshake instead of Event: spawn children on some Linux
        # sandboxes cannot rebuild /dev/shm SemLocks (FileNotFoundError).
        admit_recv, admit_send = context.Pipe(duplex=False)
        process = context.Process(
            target=worker_main,
            args=(
                remote,
                session_id,
                path,
                self.config_factory,
                self.home.root,
                admit_recv,
                self.command_environment,
                git_workspace,
            ),
            name=f"session:{session_id}",
        )
        start_worker(process, extra_handles=(local, remote, admit_recv, admit_send))
        try:
            if self.job is not None:
                self.job.assign(process.pid)
            admit_send.send(None)
            admit_send.close()
        except BaseException:
            terminate_worker(process)
            await asyncio.to_thread(process.join)
            process.close()
            local.close()
            remote.close()
            with contextlib.suppress(OSError):
                admit_send.close()
            with contextlib.suppress(OSError):
                admit_recv.close()
            raise
        remote.close()
        with contextlib.suppress(OSError):
            admit_recv.close()
        worker = Worker(process, peer)
        self.workers[session_id] = worker
        worker.reader = asyncio.create_task(self._watch(session_id, worker))
        self._track(session_id, worker.reader)
        return worker

    def _track(self, session_id, task):
        self.watchers.add(task)

        def watched(task):
            self.watchers.remove(task)
            if (
                not task.cancelled()
                and task.exception() is not None
                and not isinstance(task.exception(), WorkerFailed)
                and session_id not in self.intentionally_stopped
            ):
                # WorkerFailed is already exposed by that Worker's lifecycle watcher.
                self.failures.put_nowait(
                    WorkerFailed(session_id, ProcessFailure.capture(task.exception()))
                )

        task.add_done_callback(watched)

    async def _watch(self, session_id, worker):
        try:
            try:
                await worker.peer.run()
            except (EOFError, ConnectionResetError, BrokenPipeError):
                # Pipe EOF is a process lifecycle fact, not a Command outcome.
                pass
            except Exception as error:
                # Host-side IPC or routing failure belongs to this Worker boundary.
                worker.failure = WorkerFailed(session_id, ProcessFailure.capture(error))
                terminate_worker(worker.process)
            await asyncio.to_thread(worker.process.join)
            if (
                worker.failure is None
                and worker.process.exitcode != 0
                and not self.closed
                and not worker.intentionally_stopped
                and session_id not in self.intentionally_stopped
            ):
                worker.failure = WorkerFailed(
                    session_id,
                    ProcessFailure(
                        "ProcessExit",
                        f"exit code {worker.process.exitcode}",
                        "",
                    ),
                )
        finally:
            worker.stopping = True
            await self._close_generation_display(session_id, worker)
            error = AgentDeletedError(session_id) if await self.lifecycle.is_deleted(session_id) else RuntimeError("Worker exited")
            await worker.peer.close(worker.failure or error)
            if self.commands is not None:
                await self.commands.manager.resume_launches(session_id)
            worker.peer.connection.close()
            worker.process.close()
            if self.workers.get(session_id) is worker:
                self.workers.pop(session_id)
            if self.models is not None:
                self.models.release_worker(session_id)
            worker.exited.set()
            worker.transition.set()
            worker.changed.set()
        # Release the dead Worker and its pending requests before waking the parent.
        if worker.failure is not None:
            self.compact.store.fail(session_id, asdict(worker.failure.failure))
            compact_job = self.compact.store.reader_job(session_id)
            if compact_job is None:
                self._current_failures[session_id] = f"Session 进程失败：{worker.failure.failure.render()}"
            if compact_job is not None:
                self.compact.notify_status(compact_job["source"])
            self.failures.put_nowait(worker.failure)
            if compact_job is not None and compact_job["published"] == 0 and not self.closed:
                self._track(
                    compact_job["source"],
                    asyncio.create_task(
                        self.request("compact_ready", compact_job["source"], {})
                    ),
                )
        if not self.closed and self.compact.store.job(session_id) is not None:
            events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
            if project_parent(events) is not None and project_returned(events):
                await self.compact.retire(session_id)
        if worker.returned is not None and not self.closed:
            if self.commands is not None:
                await self.commands.manager.stop_session(session_id)
            await self.external_execution.stop_owner(session_id)
            await self.events.expire_session(session_id)
            parent, arguments = worker.returned
            if not await self.lifecycle.is_deleted(parent):
                await self.request("fact", parent, arguments)

    async def _close_generation_display(self, session_id, worker):
        """Retire only transient display state owned by this Worker generation."""

        if self.compact.store.reader_job(session_id) is not None:
            worker.active_preview = None
            worker.active_thinking = None
            worker.live_tools.clear()
            worker.running = False
            return
        output_id = worker.active_preview
        worker.active_preview = None
        if output_id is not None and self.preview_sink is not None:
            await _emit(self.preview_sink(session_id, "aborted", output_id, None))
        thinking_id = worker.active_thinking
        worker.active_thinking = None
        if thinking_id is not None and self.thinking_sink is not None:
            await _emit(self.thinking_sink(session_id, "aborted", thinking_id, None))
        live_tools = tuple(worker.live_tools.items())
        worker.live_tools.clear()
        if self.tool_progress_sink is not None:
            for command_id, name in live_tools:
                emitted = self.tool_progress_sink(
                    session_id,
                    "fail",
                    command_id,
                    name,
                    None,
                )
                if isawaitable(emitted):
                    await emitted
        if worker.running:
            worker.running = False
            await self._emit_session_activity(session_id, "idle")

    async def _child_status(self, child_id, events):
        returned = next((e.payload.data for e in events if isinstance(e.payload, DomainFactCommitted)
                         and e.payload.fact_type == RETURN_FACT), None)
        if returned is not None:
            return "failed" if returned["failure"] is not None else "closed"
        state = replay(child_id, events).state
        commands_running = self.commands is not None and any(
            command["state"] == "running" for command in await self.commands.manager.list(child_id)
        )
        if self.activity(child_id) == "running" or commands_running or state.waiting_command_ids or session_view(state).should_wake:
            return "running"
        return "waiting"

    async def list_subtasks(self, parent_id):
        """Read every delegation and its current execution state without waking Sessions."""
        events = await self.store.journal(parent_id).snapshot(parent_id)
        children = []
        failed = project_failed_delegations(events)
        for intent in project_delegate_intents(events):
            if intent.child_session_id in failed:
                status = "failed"
            elif not self.store.path(intent.child_session_id).is_file():
                status = "creating"
            else:
                child_events = await self.store.journal(intent.child_session_id).snapshot(intent.child_session_id)
                status = await self._child_status(intent.child_session_id, child_events)
            children.append({"command_id": intent.command_id, "child_session_id": intent.child_session_id,
                             "task": intent.task, "status": status})
        return children

    async def _list_subtasks(self, parent_id):
        children = [{key: value for key, value in child.items() if key != "command_id"}
                    for child in await self.list_subtasks(parent_id)]
        return {"ok": True, "code": "SUBTASKS_READ", "data": {"subtasks": children}}

    async def _child_message(self, session_id, arguments):
        events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
        task = project_task(events)
        if task is None:
            raise ValueError("reply sender is not a child")
        fact = reply_arguments(session_id, arguments["command_id"], arguments["text"])
        if project_returned(events):
            parent_events = await SqliteJournal(self.store.require(task.parent_session_id)).snapshot(task.parent_session_id)
            delivered = any(event.delivery is not None
                            and event.delivery.source == fact["source"]
                            and event.delivery.delivery_id == fact["delivery_id"] for event in parent_events)
            if not delivered:
                return {"ok": False, "code": "CHILD_FINISHED", "error": "协作已结束，不能发送新的回复。"}
        await self.request("fact", task.parent_session_id, fact)
        return {"ok": True, "code": "REPLY_SENT"}

    async def child_fact(self, session_id, kind, identity, data, *, wake=False):
        await AgentRuntime(self.store.journal(session_id), None, {}).receive_domain_fact(
            session_id, kind, data, source="subtask", delivery_id=f"{kind}:{identity}", requests_decision=wake)

    async def _finish_child(self, session_id, arguments):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            events = await self.store.journal(session_id).snapshot(session_id)
            task = project_task(events)
            if task is None:
                raise ValueError("finish sender is not a sub-task")
            blocked = next((event.payload.data for event in events if isinstance(event.payload, DomainFactCommitted)
                and event.payload.fact_type == FINISH_BLOCKED and event.payload.data["command_id"] == arguments["command_id"]), None)
            if blocked is not None:
                return {key: blocked[key] for key in ("ok", "code", "data", "error")}
            if project_returned(events):
                previous = project_finish(events)
                if previous is not None and previous["command_id"] == arguments["command_id"]:
                    return {"ok": True, "code": "SUBTASK_FINISHED", "data": {"message": "这条工作线已结束，结果已交回主线。"}}
                return child_finished_result(session_id)
            pending = project_finish(events)
            if pending is not None and pending["command_id"] != arguments["command_id"]:
                return {"ok": False, "code": "SUBTASK_FINISHING", "error": "这条工作线已有结束请求，请等待收尾结果。"}
            await self.child_fact(session_id, FINISH_REQUESTED, arguments["command_id"], {
                **arguments, "parent_session_id": task.parent_session_id, "reason": "子任务已交回结果"})
        self._start_child_finish(session_id, task.parent_session_id, wait_for_turn=True)
        return {"ok": True, "code": "SUBTASK_FINISHING", "data": {"message": "正在停止执行并检查工作树；完成后交回主线，有阻碍会通知这条工作线继续处理。"}}

    def _start_child_finish(self, session_id, parent_session_id, *, wait_for_turn=False):
        previous = self._finishing.get(session_id)
        if previous is not None and not previous.done():
            return previous
        job = asyncio.create_task(self._run_child_finish(session_id, wait_for_turn=wait_for_turn))
        self._finishing[session_id] = job
        def finished(_done):
            if self._finishing.get(session_id) is job:
                self._finishing.pop(session_id)
        job.add_done_callback(finished)
        self._track(parent_session_id, job)
        return job

    async def _run_child_finish(self, session_id, *, wait_for_turn):
        worker = self.workers.get(session_id)
        while wait_for_turn and worker is not None and worker.running and not worker.exited.is_set():
            worker.changed.clear()
            await worker.changed.wait()
        while True:
            events = await self.store.journal(session_id).snapshot(session_id)
            intent = project_finish(events)
            if intent is None:
                return None
            result = await self._reclaim_child(session_id, intent)
            if result is not None and not result["ok"]:
                async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
                    current = project_finish(await self.store.journal(session_id).snapshot(session_id))
                    resume_on_block = current.get("resume_on_block", True)
                    await self.child_fact(session_id, FINISH_BLOCKED, intent["command_id"], {
                        "command_id": intent["command_id"], "resume_on_block": resume_on_block, **result},
                        wake=resume_on_block)
                    if self.commands is not None:
                        await self.commands.manager.reopen_session(session_id)
                if resume_on_block:
                    self.intentionally_stopped.discard(session_id)
                    await self.resume(session_id)
            elif "text" in intent:
                await self.request("fact", intent["parent_session_id"],
                    reply_arguments(session_id, intent["command_id"], intent["text"], finished=True))
            events = await self.store.journal(session_id).snapshot(session_id)
            if project_returned(events) or project_finish(events) is None:
                return result

    async def _request_child_reclaim(self, session_id, arguments):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            events = await self.store.journal(session_id).snapshot(session_id)
            task = project_task(events)
            if task is None or task.parent_session_id != arguments["parent_session_id"]:
                raise ValueError("stop_subtask parent does not own child")
            identity = f"reclaim:{arguments.get('command_id', 'user')}"
            blocked = next((event.payload.data for event in events if isinstance(event.payload, DomainFactCommitted)
                and event.payload.fact_type == FINISH_BLOCKED and event.payload.data["command_id"] == identity), None)
            if blocked is not None:
                return {key: blocked[key] for key in ("ok", "code", "data", "error")}
            if project_returned(events):
                return None
            pending = project_finish(events)
            if pending is None:
                await self.child_fact(session_id, FINISH_REQUESTED, identity, {**arguments, "command_id": identity})
            elif arguments.get("resume_on_block") is False:
                await self.child_fact(session_id, FINISH_PAUSE_REQUESTED, identity, {
                    "command_id": pending["command_id"]})
        return await self._complete_child_finish(session_id)

    async def _complete_child_finish(self, session_id):
        task = project_task(await self.store.journal(session_id).snapshot(session_id))
        return await asyncio.shield(self._start_child_finish(session_id, task.parent_session_id))

    async def _instruct_child(self, session_id, arguments):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            journal = SqliteJournal(self.store.require(session_id))
            events = await journal.snapshot(session_id)
            task = project_task(events)
            if task is None or task.parent_session_id != arguments["parent_session_id"]:
                raise ValueError("instruction parent does not own child")
            fact = instruction_arguments(arguments["parent_session_id"], arguments["command_id"], arguments["text"])
            for event in events:
                if (event.delivery is not None and event.delivery.source == fact["source"]
                        and event.delivery.delivery_id == fact["delivery_id"]):
                    expected = DomainFactCommitted(fact["fact_type"], fact["data"], requests_decision=True)
                    if event.payload != expected:
                        raise ValueError("instruction delivery conflicts with existing content")
                    return instructed_result(session_id)
            if project_returned(events) or project_finish(events) is not None:
                return child_finished_result(session_id)
            await self._interrupt_turn(session_id)
            if project_returned(await journal.snapshot(session_id)):
                return child_finished_result(session_id)
            await self.compact.application("fact", session_id, fact)
            self.intentionally_stopped.discard(session_id)
            return instructed_result(session_id)

    async def _reclaim_child(self, session_id, arguments):
        """Stop child execution and notify its parent of the closed collaboration.

        Host writes the child's Journal only after that Session has no Worker.
        """

        parent_session_id = arguments["parent_session_id"]
        reason = arguments.get("reason")
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            self.intentionally_stopped.add(session_id)
            async with self.locks.setdefault(session_id, asyncio.Lock()):
                worker = self.workers.get(session_id)
                if worker is not None and not worker.exited.is_set():
                    worker.intentionally_stopped = True
                    # An idle stop may already have closed the pipe. Wait for
                    # its exit or rejection before requesting forced shutdown.
                    if worker.stopping:
                        await worker.transition.wait()
                    if not worker.exited.is_set():
                        worker.stopping = True
                        worker.transition.clear()
                        await worker.peer.send(("shutdown",))
                if self.commands is not None:
                    await self.commands.manager.stop_session(session_id)
                if worker is not None:
                    await worker.exited.wait()
                await self.external_execution.stop_owner(session_id)
                if worker is not None and worker.failure is not None:
                    raise worker.failure
                events = await self.store.journal(session_id).snapshot(session_id)
                for event in events:
                    if not isinstance(event.payload, DomainFactCommitted) or event.payload.fact_type != "subtask.worktree":
                        continue
                    linked = ProjectLinked.model_validate(dict(event.payload.data))
                    project = self.workspaces.get(linked.workspace_id)
                    if Path(linked.worktree).exists():
                        await asyncio.to_thread(self.agent_worktrees._validate, project.task_root,
                                                GitWorktree(Path(linked.worktree), linked.branch))
                    blocked = await asyncio.to_thread(self.agent_worktrees.unlink, project, linked, recovering=True)
                    if blocked is not None:
                        return {"ok": False, "code": "SUBTASK_WORKTREE_BLOCKED", "data": {
                            "directory": linked.worktree, "branch": linked.branch, **asdict(blocked)},
                            "error": "工作树仍有未提交修改、未落地提交或 Git 阻碍，已保留。请提交改动，把分支与提交交给主线验收并合入项目集成分支，再重新结束。"}
                returned = await persist_return(
                    SqliteJournal(self.store.require(session_id)),
                    session_id,
                    return_data(
                        session_id,
                        failure=None,
                        reason=reason,
                    ),
                )
        await self.events.expire_session(session_id)
        await self.compact.retire(session_id)
        await self.request(
            "fact",
            parent_session_id,
            closed_arguments(session_id, returned.payload.data),
        )
        return None

    def _selected(self, session_id):
        return session_id in self.selections.values()

    def _being_selected(self, session_id):
        return session_id in self.selecting.values()

    async def _stop_idle(self, session_id, worker):
        if (
            worker.requests == 0
            and worker.idle_revision is not None
            and not worker.stopping
            and not self._selected(session_id)
            and not self._being_selected(session_id)
        ):
            worker.stopping = True
            worker.transition.clear()
            await worker.peer.send(("stop", worker.idle_revision))

    async def request(self, operation, session_id, arguments, *, settle_dispatched=False):
        assert not self.closed
        if await self.lifecycle.is_deleted(session_id):
            raise AgentDeletedError(session_id)
        if operation == "fact" and arguments["fact_type"] == CLOSED_FACT and self.commands is not None:
            await self.commands.manager.stop_session(arguments["data"]["child_session_id"])
        lock = self.locks.setdefault(session_id, asyncio.Lock())
        while True:
            async with lock:
                if self.closed:
                    raise RuntimeError("Host closed")
                if await self.lifecycle.is_deleted(session_id):
                    raise AgentDeletedError(session_id)
                worker = self.workers.get(session_id)
                if worker is None:
                    worker = await self._start(session_id)
                if not worker.stopping:
                    worker.requests += 1
                    worker.idle_revision = None
                    break
            await worker.transition.wait()
        try:
            if worker.failure is not None:
                raise worker.failure
            exchange = worker.peer.request(operation, session_id, arguments)
            # Only the exchange can still commit the caller's resources. Waiting
            # for a stopping Worker above must remain cancellable by its own peer.
            if settle_dispatched:
                return await finish_on_cancel(exchange)
            return await exchange
        except (EOFError, ConnectionResetError, BrokenPipeError):
            # The lifecycle reader drains the Worker's original failure before exit.
            await worker.exited.wait()
            if worker.failure is not None:
                raise worker.failure from None
            raise
        finally:
            worker.requests -= 1
            if not worker.exited.is_set():
                await self._stop_idle(session_id, worker)

    def _with_host_metadata(self, view, session_id):
        return replace(
            view,
            last_error=self.current_failure(session_id),
        )

    def current_failure(self, session_id):
        return self._current_failures.get(session_id)

    def conversation_status(self, session_id):
        return self.compact.store.status(session_id)

    def activity(self, session_id):
        worker = self.workers.get(session_id)
        if worker is not None and worker.running:
            return "running"
        return "idle"

    async def _emit_session_activity(self, session_id, activity):
        if (
            self.session_activity_sink is None
            or self.compact.store.reader_job(session_id) is not None
        ):
            return
        emitted = self.session_activity_sink(session_id, activity)
        if isawaitable(emitted):
            await emitted

    async def _emit_session_failed(self, session_id, message):
        if self.compact.store.reader_job(session_id) is not None:
            return
        self._current_failures[session_id] = message
        if self.session_failed_sink is None:
            return
        emitted = self.session_failed_sink(session_id, message)
        if isawaitable(emitted):
            await emitted

    async def create_agent(
        self, *, name: str, workspace_id: str | None = None, path: str | None = None,
        model: str | None = None,
    ) -> AgentRecord:
        """Create a persistent Bot directory, optionally preparing a coding project."""
        project = None if workspace_id is None else self.workspaces.get(workspace_id)
        session_id = f"agent-{uuid4().hex}"
        directory = self.home.agent_directories_root / hashlib.sha256(session_id.encode()).hexdigest()[:20]
        if name == USER_RECIPIENT:
            raise AgentNameTaken("user 是用户的私信地址，请换一个 Bot 名字。")
        async with self._agent_creation_lock:
            entries = await self.agents.list(include_deleted=True)
            for entry in entries:
                if not entry.deleted and name in entry.names:
                    pending = self.store.require(entry.session_id).parent / "agent-creation.json"
                    if pending.exists() and entry.name == name:
                        return await finish_on_cancel(self._finish_agent_creation(entry))
                    raise AgentNameTaken(f"已有 Agent：{name}")
            profile = None if self.models is None else self.models.agent_profile(model)
            # A cancelled request must not leave a worktree without its identity fact.
            if path is not None:
                project = self.agent_projects.resolve(path=path)
            identity = AgentCreated(name=name, directory=str(directory),
                                    reused_name=any(name in entry.names for entry in entries))
            return await finish_on_cancel(self._create_agent(project, session_id, identity, profile))

    async def _create_agent(self, project, session_id, identity, profile: dict | None) -> AgentRecord:
        colleagues = tuple(entry.session_id for entry in await self.agents.list())
        creation = {"colleagues": colleagues}
        if profile is not None:
            creation["model_profile"] = profile
        directory = Path(identity.directory)
        directory.mkdir(parents=True)
        linked = None
        try:
            # The link fact is written with the identity, so the first decision already sees it.
            if project is not None:
                linked = await asyncio.to_thread(self.agent_projects.prepare, directory, session_id, project, ())
            await self.store.create(
                session_id, directory=directory,
                initial_fact=fact_arguments(identity, delivery_id="created"),
                additional_facts=(() if linked is None else (fact_arguments(linked, delivery_id="link:created"),)),
                agent_creation=creation,
            )
        except BaseException as error:
            try:
                if linked is not None:
                    await asyncio.to_thread(self.agent_worktrees.remove, project,
                                            GitWorktree(Path(linked.worktree), linked.branch))
                for leftover in sorted(directory.rglob("*"), reverse=True):
                    leftover.rmdir()
                directory.rmdir()
            except BaseException as cleanup_error:
                raise BaseExceptionGroup("Agent registration and worktree cleanup failed", [error, cleanup_error]) from None
            raise
        agent = AgentRecord(session_id, identity, () if linked is None else (linked,))
        # The identity is durable now; the roster must know it before anything else can fail,
        # or a retry would publish a second Agent under the same name.
        await self.agents.add(agent)
        return await self._finish_agent_creation(agent)

    async def _ensure_proactive(self, agent: AgentRecord) -> None:
        await asyncio.to_thread(ProactiveRecords(agent.directory).initialize)
        await asyncio.to_thread(
            self.routines.store.ensure_default, f"proactive-review:{agent.session_id}", agent.session_id,
            name=REVIEW_NAME, intent=REVIEW_INTENT, schedule="15 8 * * *",
        )
        self.routines.changed.set()

    async def _finish_agent_creation(self, agent: AgentRecord) -> AgentRecord:
        await self._ensure_proactive(agent)
        session_id, identity = agent.session_id, agent.identity
        pending = self.store.require(session_id).parent / "agent-creation.json"
        creation = json.loads(pending.read_text(encoding="utf-8"))
        if self.models is not None:
            self.models.initialize_session(session_id, profile=creation.get("model_profile"))
        # Colleagues learn of the join before anything the new Agent does;
        # replaying its creation fact then starts the Worker for its first decision.
        await self.agent_messages.joined(agent, creation["colleagues"])
        await self.request("fact", session_id, fact_arguments(identity, delivery_id="created"))
        pending.unlink()
        return agent

    async def rename_agent(self, session_id: str, name: str) -> AgentRecord:
        async with self._agent_creation_lock:
            return await finish_on_cancel(self._rename_agent(session_id, name))

    async def _rename_agent(self, session_id: str, name: str) -> AgentRecord:
        agent = await self.agents.by_session(session_id)
        if agent is None or agent.deleted:
            raise AgentNotFound(session_id)
        if name == USER_RECIPIENT:
            raise AgentNameTaken("user 是用户的私信地址，请换一个 Bot 名字。")
        entries = await self.agents.list(include_deleted=True)
        if any(name in entry.names and entry.session_id != session_id
               for entry in entries if not entry.deleted):
            raise AgentNameTaken(f"这个名字已被其他 Bot 使用：{name}")
        if name != agent.name:
            fact = AgentRenamed(session_id=session_id, old_name=agent.name, name=name,
                                old_name_reused=not agent.originally_owned(agent.name),
                                reused_name=any(name in entry.names for entry in entries if entry.deleted))
            try:
                await self.request("fact", session_id, fact_arguments(fact, delivery_id=f"rename:{uuid4().hex}"))
            finally:
                # A lost acknowledgement must not leave the live roster on the old name.
                agent = await self.agents.refresh(session_id)
        events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
        latest = next((event for event in reversed(events) if isinstance(event.payload, DomainFactCommitted)
                       and event.payload.fact_type == AGENT_RENAMED
                       and event.payload.data["session_id"] == session_id), None)
        if latest is not None:
            await self._notify_rename(latest)
        return agent

    async def _notify_rename(self, event) -> None:
        agent = await self.agents.by_session(event.session_id)
        await self.agent_messages._broadcast(agent, parse_agent_fact(event.payload),
                                            f"renamed:{event.session_id}:{event.event_id}")
        for group in await self.agent_groups.list():
            if agent.session_id in group.member_sessions.values():
                self.agent_groups._changed(group.group_id)

    async def delete_agent(self, session_id: str) -> None:
        async with self._agent_creation_lock:
            await finish_on_cancel(self.lifecycle.delete(session_id))

    async def dissolve_group(self, group_id: str) -> None:
        await finish_on_cancel(self.agent_groups.dissolve(group_id))

    async def select(self, owner, session_id):
        async with self.selection_locks.setdefault(owner, asyncio.Lock()):
            self.store.require(session_id)
            previous = self.selections.get(owner)
            self.selecting[owner] = session_id
            self.selections[owner] = session_id
            try:
                view = await self._select_view(session_id)
            except BaseException:
                if previous is None:
                    self.selections.pop(owner, None)
                else:
                    self.selections[owner] = previous
                raise
            finally:
                del self.selecting[owner]
                worker = self.workers.get(session_id)
                if worker is not None:
                    await self._stop_idle(session_id, worker)
            if previous is not None and previous != session_id:
                worker = self.workers.get(previous)
                if worker is not None:
                    await self._stop_idle(previous, worker)
            return view

    async def _journal_state(self, session_id):
        return await self.store.projected(session_id)

    async def _project_view(self, session_id):
        events, state = await self._journal_state(session_id)
        return self._view_from_state(session_id, events, state)

    def _view_from_state(self, session_id, events, state):
        return self._with_host_metadata(
            session_view(
                state,
                control_approvals=pending_approval_views(events),
                control_message=project_control_message(events),
                has_open_subtasks=bool(project_pending(events)),
            ),
            session_id,
        )

    async def _select_view(self, session_id):
        deleted = await self.lifecycle.is_deleted(session_id)
        failed = self.current_failure(session_id) is not None
        events, state = await self._journal_state(session_id)
        view = self._view_from_state(session_id, events, state)
        if not deleted and not failed and view.should_wake:
            return await self.resume(session_id)
        return view

    async def release(self, owner):
        async with self.selection_locks.setdefault(owner, asyncio.Lock()):
            session_id = self.selections.pop(owner, None)
            if session_id is None:
                return
            worker = self.workers.get(session_id)
            if worker is not None:
                await self._stop_idle(session_id, worker)

    async def resume(self, session_id):
        return self._with_host_metadata(
            await self.compact.application("resume", session_id, {}),
            session_id,
        )

    async def retry(self, session_id):
        return await self.resume(session_id)

    async def view(self, session_id):
        if await self.lifecycle.is_deleted(session_id):
            return await self._project_view(session_id)
        return self._with_host_metadata(
            await self.compact.application("view", session_id, {}),
            session_id,
        )

    async def receive_user_message(self, session_id, content, **kwargs):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            events = await self.store.journal(session_id).snapshot(session_id)
            if project_returned(events) or project_finish(events) is not None:
                raise ValueError("这条工作线正在结束或已经结束，不能继续发送消息。")
            self.intentionally_stopped.discard(session_id)
            if self.models is not None:
                self.store.require(session_id)
                self.models.require_ready(session_id)
            await self.compact.application(
                "receive_user_message", session_id, dict(content=content, **kwargs)
            )

    async def accept_input(
        self, session_id, content, *, delivery_id, source="user", artifact_refs=(), interrupt=False,
    ):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            events = await self.store.journal(session_id).snapshot(session_id)
            if project_returned(events) or project_finish(events) is not None:
                raise ValueError("这条工作线正在结束或已经结束，不能继续发送消息。")
            self.intentionally_stopped.discard(session_id)
            if self.models is not None:
                self.store.require(session_id)
                self.models.require_ready(session_id)
            if interrupt:
                events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
                # Replayed input is validated by accept_input below; it must not
                # cancel the work already started for that same delivery.
                delivered = any(
                    event.delivery is not None
                    and event.delivery.source == source
                    and event.delivery.delivery_id == delivery_id
                    for event in events
                )
                if not delivered:
                    await self._interrupt_turn(session_id)
            view = await self.compact.application(
                "accept_input", session_id,
                {"content": content, "delivery_id": delivery_id, "source": source, "artifact_refs": artifact_refs},
            )
            if source == ANSWER_SOURCE:
                schedule_id = SCHEDULE_PREFIX + delivery_id
                if self.automation.schedules.registered(schedule_id):
                    self._cancel_answered_deadline(session_id, schedule_id)
                    await self._emit_schedule_changed(session_id)
            return self._with_host_metadata(view, session_id)

    async def list_commands(self, session_id):
        self.store.require(session_id)
        return [] if self.commands is None else await self.commands.manager.list(session_id)

    async def stop_command(self, session_id, command_id):
        self.store.require(session_id)
        return None if self.commands is None else await self.commands.manager.stop(session_id, command_id)

    def model_selection(self, session_id):
        self.store.require(session_id)
        return self.models.selection(session_id)

    def set_model(self, session_id, model, reasoning_effort=None):
        self.store.require(session_id)
        return self.models.select(session_id, model, reasoning_effort)

    async def resolve_control(self, session_id, request_id, *, approved):
        return await self.compact.application(
            "resolve_control",
            session_id,
            {"request_id": request_id, "approved": approved},
        )

    async def cancel_turn(self, session_id):
        async with self.turn_locks.setdefault(session_id, asyncio.Lock()):
            return await self._cancel_turn(session_id, "用户中断父会话")

    async def _interrupt_turn(self, session_id):
        await self.compact.application("cancel_turn", session_id, {})
        # Settle direct commands before accepting new input or reclaiming:
        # a committed start_subtask may still be creating its Session.
        worker = self.workers.get(session_id)
        if worker is not None:
            while True:
                worker.changed.clear()
                if worker.failure is not None:
                    raise worker.failure
                if worker.idle_revision is not None or worker.exited.is_set():
                    break
                await worker.changed.wait()

    async def _cancel_turn(self, session_id, reason):
        await self._interrupt_turn(session_id)
        stopped = await asyncio.gather(*(
            self._request_child_reclaim(
                child_id,
                {"parent_session_id": session_id, "reason": reason,
                 "command_id": f"user:{uuid4().hex}", "resume_on_block": False},
            )
            for child_id in await self._running_children(session_id)
        ), return_exceptions=True)
        errors = [result for result in stopped if isinstance(result, BaseException)]
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup("收回子任务失败", errors)
        blocked = [result for result in stopped if result is not None and result.get("ok") is False]
        if blocked:
            raise ValueError("子任务已停止，工作树已保留：" + "；".join(result["error"] for result in blocked))
        return await self.wait_quiescent(session_id)

    async def wait_quiescent(self, session_id):
        worker = self.workers.get(session_id)
        if worker is None:
            return await self.view(session_id)
        while True:
            worker.changed.clear()
            if worker.failure is not None:
                raise worker.failure
            if worker.idle_revision is not None:
                return await self.view(session_id)
            if worker.exited.is_set():
                return await self.view(session_id)
            if worker.changed.is_set():
                continue
            await worker.changed.wait()

    async def _running_children(self, session_id):
        events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
        running = []
        for child_id in project_pending(events):
            if not self.store.path(child_id).parent.exists():
                running.append(child_id)
                continue
            child_events = await SqliteJournal(self.store.require(child_id)).snapshot(child_id)
            if not project_returned(child_events):
                running.append(child_id)
        return tuple(running)

    async def wait_failure(self):
        return await self.failures.get()

    async def close(self):
        for task in (self._automation_task, self._routine_task, self._absence_task, self._events_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.closed = True
        await self.external_execution.close()
        workers = tuple(self.workers.values())
        for worker in workers:
            if worker.process.is_alive():
                terminate_worker(worker.process)
        if self.commands is not None:
            await self.commands.close()
        await asyncio.gather(*self.watchers, return_exceptions=True)
        if self.job is not None:
            self.job.close()
            self.job = None
