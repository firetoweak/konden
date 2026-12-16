"""One durable foreground Session per data root, independent of conversation views."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from uuid import uuid4

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.assembly import AssistantAssembly, build_assistant_assembly
from konden.assistant.clarification import recover_clarification_attempts
from konden.assistant.compact.core import load_document
from konden.assistant.control import recover_control_attempts
from konden.assistant.delivery import DeliverySink
from konden.assistant.host.data_root import hold_data_root
from konden.assistant.host.session_store import SessionStore
from konden.assistant.management import project_management_activations
from konden.assistant.rest import REST, recover_rest_attempts
from konden.assistant.session_tools import (
    FORK,
    FORK_FACT,
    MAIN_SESSION_ID,
    SessionTools,
)
from konden.assistant.sessions import SessionView
from konden.assistant.toolsets import project_toolset_activations
from konden.assistant.workspaces import UnboundSessionError, bound_directory
from konden.config import AssistantConfig
from konden.filesystem.workspace import FileWorkspace
from konden.paths import KondenHome
from konden.runtime import CommandPhase, DomainFactCommitted, StepCommitted
from konden.runtime.state import TURN_STOPPED, last_stop


class MainSession:
    """A live handle. Only the Journal survives closing and reopening the handle."""

    def __init__(self, assembly: AssistantAssembly):
        self._assembly = assembly

    async def send(self, text: str, *, delivery_id: str) -> SessionView:
        """Commit input and wake the main session without waiting for a reply."""
        self._assembly.scheduler.require_open()
        return await self._assembly.sessions.accept_input(MAIN_SESSION_ID, text, delivery_id=delivery_id)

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
        self.gateway = FileArtifactGateway(home.runtime_sessions_root)
        self.active: dict[str, AssistantAssembly] = {}
        self.ready = False
        self._delivery_lock = asyncio.Lock()

    async def start(self):
        if not self.store.path(MAIN_SESSION_ID).parent.exists():
            directory = self.home.root / "workspace"
            directory.mkdir(exist_ok=True)
            await self.store.create(MAIN_SESSION_ID, directory=directory)

        # Recover cross-session deliveries only after every address can accept
        # facts, and before any session may start a fresh decision.
        tools = [await self._open(identity) for identity in sorted(await self.store.identities())
                 if identity == MAIN_SESSION_ID or identity.startswith(MAIN_SESSION_ID + "/")]
        for scope in tools:
            await scope.recover(self.store.journal(scope.session_id))
        pending = []
        for identity, assembly in self.active.items():
            if (await assembly.sessions.restore(identity)).should_wake:
                pending.append((identity, assembly.scheduler))
        self.ready = True
        for identity, scheduler in pending:
            await scheduler.wake(identity)
        return MainSession(self.active[MAIN_SESSION_ID])

    async def _session_tools(self, identity):
        messages = []
        toolsets = {}
        domains = set()
        current = identity
        while current != MAIN_SESSION_ID:
            parent, command_id = current.rsplit("/", 1)
            events = await self.store.journal(parent).snapshot(parent)
            origin = next(event for event in events if isinstance(event.payload, StepCommitted)
                          and any(c.command_id == command_id for c in event.payload.step.commands))
            if current == identity:
                (ref,) = origin.artifact_refs
                messages = load_document(self.gateway, parent, ref)["request"]["messages"]
            # Only capabilities already active at this decision belong to the fork.
            # The nearest activation wins. Parent commands never run in the child.
            seen = tuple(e for e in events if e.sequence <= origin.payload.step.observed_journal_position)
            for activation in project_toolset_activations(seen):
                toolsets.setdefault(activation.toolset_id, activation)
            domains.update(a.domain for a in project_management_activations(seen))
            current = parent
        return SessionTools(identity, self._deliver, messages, tuple(toolsets.values()), frozenset(domains))

    async def _open(self, identity):
        journal = self.store.journal(identity)
        await journal.prepare_recovery(identity)
        directory = bound_directory(await journal.snapshot(identity))
        if directory is None:
            raise UnboundSessionError(identity)
        if not directory.is_dir():
            raise NotADirectoryError(directory)

        await recover_control_attempts(journal, identity)
        await recover_rest_attempts(journal, identity)
        await recover_clarification_attempts(journal, identity, None, self.sink)
        await recover_message_attempts(journal, identity, self.sink)
        tools = await self._session_tools(identity)
        assembly = await build_assistant_assembly(
            self.config, self.sink, journal, session_id=identity, home=self.home, session_tools=tools,
            workspace=FileWorkspace(directory), personal_directory=directory,
            session_failed_sink=self._report_failure if identity != MAIN_SESSION_ID else None,
        )
        assembly.scheduler.propagate_failures = identity == MAIN_SESSION_ID
        self.resources.push_async_callback(assembly.mcp.client_manager.aclose)
        self.resources.push_async_callback(assembly.scheduler.close)
        self.active[identity] = assembly
        return tools

    async def _report_failure(self, identity, text):
        parent, _ = identity.rsplit("/", 1)
        await self._notify(identity, parent, "session.failure", text, uuid4().hex)

    async def _notify(self, sender, target, fact, text, delivery_id):
        receiver = self.active[target]
        await receiver.runtime.receive_domain_fact(
            target, fact, {"sender": sender, "text": text},
            source=f"{fact}:{sender}", delivery_id=delivery_id, requests_decision=True,
        )
        if self.ready:
            await receiver.scheduler.wake(target)

    async def _deliver(self, sender, command_id, name, arguments):
        # A concurrent fork must either join the stopped subtree or never start.
        async with self._delivery_lock:
            if sender != MAIN_SESSION_ID:
                events = await self.active[sender].runtime.snapshot(sender)
                cutoff = last_stop(events)
                if cutoff and any(
                    isinstance(e.payload, StepCommitted) and e.sequence < cutoff
                    and any(c.command_id == command_id for c in e.payload.step.commands)
                    for e in events
                ):
                    return {"ok": False, "code": "STOPPED", "error": "此前的委派已被叫停。"}
            return await self._deliver_current(sender, command_id, name, arguments)

    async def _deliver_current(self, sender, command_id, name, arguments):
        if name == FORK:
            return await self._fork(sender, command_id, arguments["task"])
        target = arguments["target"]
        if target == sender or target not in self.active:
            return {"ok": False, "code": "INVALID_TARGET", "error": "请使用已知的其他会话地址。"}
        if name == REST:
            if target.rpartition("/")[0] != sender:
                return {"ok": False, "code": "NOT_DIRECT_CHILD", "error": "只能叫停自己直接委派的分身。"}
            affected = [s for s in self.active if s == target or s.startswith(target + "/")]
            async with asyncio.TaskGroup() as group:
                for identity in affected:
                    group.create_task(self._stop(identity, sender, command_id, target, arguments.get("reason")))
            return {"ok": True, "code": "SUBTREE_STOPPED", "data": {"target": target, "count": len(affected)}}
        await self._notify(sender, target, "session.message", arguments["text"], command_id)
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
        await assembly.scheduler.interrupt(lambda: assembly.runtime.stop_turn(
            identity, data, source=TURN_STOPPED, delivery_id=command_id,
        ))

    async def _fork(self, parent, command_id, task):
        if parent.count("/") >= 2:
            return {"ok": False, "code": "FORK_DEPTH_LIMIT", "error": "已到第三级，请自行处理或向主线说明阻碍。"}
        identity = f"{parent}/{command_id}"
        if identity not in self.active:
            directory = self.home.state_root / "forks" / self.store.path(identity).parent.name
            directory.mkdir(parents=True, exist_ok=True)
            await self.store.create(identity, directory=directory, initial_fact={
                "fact_type": FORK_FACT, "source": parent, "delivery_id": command_id,
                "data": {
                    "parent": parent, "address": identity, "task": task, "directory": str(directory),
                    "instruction": "你是并行分身。只执行本次委派，之前的对话是背景。进度、结果、阻碍和待确认问题"
                                   "都只用 send 发给 main。不要直接联系用户，不使用 send_message 或 ask_user。"
                                   "汇报后没有其他工作时调用 rest。",
                },
                "requests_decision": True,
            })
            await self._open(identity)
            if self.ready:
                await self.active[identity].sessions.resume(identity)
        events = await self.store.journal(identity).snapshot(identity)
        return {"ok": True, "code": "FORKED",
                "data": {"address": identity, "directory": str(bound_directory(events))}}


@asynccontextmanager
async def open_main_session(
    home: KondenHome, config: AssistantConfig, sink: DeliverySink,
) -> AsyncIterator[MainSession]:
    """Open the sole user-facing session and resume its durable descendants."""
    with hold_data_root(home):
        async with AsyncExitStack() as resources:
            host = _SessionHost(home, config, sink, resources)
            yield await host.start()
