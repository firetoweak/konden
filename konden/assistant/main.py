"""One durable foreground Session per data root, independent of conversation views."""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.assembly import AssistantAssembly, build_assistant_assembly
from konden.assistant.clarification import recover_clarification_attempts
from konden.assistant.control import recover_control_attempts
from konden.assistant.delivery import DeliverySink
from konden.assistant.host.data_root import hold_data_root
from konden.assistant.host.session_store import SessionStore
from konden.assistant.rest import recover_rest_attempts
from konden.assistant.sessions import SessionView
from konden.assistant.workspaces import UnboundSessionError, bound_directory
from konden.config import AssistantConfig
from konden.filesystem.workspace import FileWorkspace
from konden.paths import KondenHome

MAIN_SESSION_ID = "main"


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


@asynccontextmanager
async def open_main_session(
    home: KondenHome, config: AssistantConfig, sink: DeliverySink,
) -> AsyncIterator[MainSession]:
    """Bind the main identity once. Reopening never creates a new conversation."""
    with hold_data_root(home):
        store = SessionStore(home.runtime_sessions_root)
        if not store.path(MAIN_SESSION_ID).parent.exists():
            directory = home.root / "workspace"
            directory.mkdir(exist_ok=True)
            await store.create(MAIN_SESSION_ID, directory=directory)

        journal = store.journal(MAIN_SESSION_ID)
        await journal.prepare_recovery(MAIN_SESSION_ID)
        directory = bound_directory(await journal.snapshot(MAIN_SESSION_ID))
        if directory is None:
            raise UnboundSessionError(MAIN_SESSION_ID)
        if not directory.is_dir():
            raise NotADirectoryError(directory)

        await recover_control_attempts(journal, MAIN_SESSION_ID)
        await recover_rest_attempts(journal, MAIN_SESSION_ID)
        await recover_clarification_attempts(journal, MAIN_SESSION_ID, None, sink)
        await recover_message_attempts(journal, MAIN_SESSION_ID, sink)
        assembly = await build_assistant_assembly(
            config, sink, journal, session_id=MAIN_SESSION_ID, home=home,
            workspace=FileWorkspace(directory), personal_directory=directory,
        )
        assembly.scheduler.propagate_failures = True
        async with AsyncExitStack() as resources:
            resources.push_async_callback(assembly.mcp.client_manager.aclose)
            resources.push_async_callback(assembly.scheduler.close)
            await assembly.sessions.resume(MAIN_SESSION_ID)
            yield MainSession(assembly)
