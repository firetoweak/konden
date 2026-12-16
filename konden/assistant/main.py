"""One durable foreground Session per data root, independent of conversation views."""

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
from konden.assistant.rest import recover_rest_attempts
from konden.assistant.session_tools import (
    FORK,
    FORK_FACT,
    MAIN_SESSION_ID,
    SessionTools,
)
from konden.assistant.sessions import SessionView
from konden.assistant.workspaces import UnboundSessionError, bound_directory
from konden.config import AssistantConfig
from konden.filesystem.workspace import FileWorkspace
from konden.paths import KondenHome
from konden.runtime import StepCommitted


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

    async def start(self):
        if not self.store.path(MAIN_SESSION_ID).parent.exists():
            directory = self.home.root / "workspace"
            directory.mkdir(exist_ok=True)
            await self.store.create(MAIN_SESSION_ID, directory=directory)

        # Recover cross-session deliveries only after every address can accept
        # facts, and before any session may start a fresh decision.
        tools = [await self._open(identity) for identity in await self.store.identities()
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

    async def _prefix(self, identity):
        if identity == MAIN_SESSION_ID:
            return []
        parent, command_id = identity.rsplit("/", 1)
        events = await self.store.journal(parent).snapshot(parent)
        step = next(event for event in events if isinstance(event.payload, StepCommitted)
                    and any(command.command_id == command_id for command in event.payload.step.commands))
        (ref,) = step.artifact_refs
        manifest = load_document(self.gateway, parent, ref)
        return manifest["request"]["messages"]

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
        sink = self.sink if identity == MAIN_SESSION_ID else None
        if identity == MAIN_SESSION_ID:
            await recover_clarification_attempts(journal, identity, None, sink)
            await recover_message_attempts(journal, identity, sink)
        tools = SessionTools(identity, self._deliver, await self._prefix(identity))
        assembly = await build_assistant_assembly(
            self.config, sink, journal, session_id=identity, home=self.home, session_tools=tools,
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
        if name == FORK:
            return await self._fork(sender, command_id, arguments["task"])
        target = arguments["target"]
        if target == sender or target not in self.active:
            return {"ok": False, "code": "INVALID_TARGET", "error": "请使用已知的其他会话地址。"}
        await self._notify(sender, target, "session.message", arguments["text"], command_id)
        return {"ok": True, "code": "MESSAGE_ACCEPTED", "data": {"target": target}}

    async def _fork(self, parent, command_id, task):
        identity = f"{parent}/{command_id}"
        if identity not in self.active:
            directory = self.home.state_root / "forks" / self.store.path(identity).parent.name
            directory.mkdir(parents=True, exist_ok=True)
            await self.store.create(identity, directory=directory, initial_fact={
                "fact_type": FORK_FACT, "source": parent, "delivery_id": command_id,
                "data": {"parent": parent, "address": identity, "task": task, "directory": str(directory)},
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
