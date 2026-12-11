"""A real Host and Worker with a long-lived Worker-owned child process."""
from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
import sys

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from tests.fixtures.bots import bot_journal
from tests.fixtures.session_worker import ProcessLlm, worker_child_config


async def main(root: Path) -> None:
    home = KondenHome(root / "home")
    home.initialize()
    registry = WorkspaceRegistry.load(home.workspaces_path)
    store = SessionStore(home.runtime_sessions_root)
    host = HostSupervisor(
        store,
        partial(worker_child_config, root),
        home,
        None,
        llm=ProcessLlm(root),
    )
    try:
        workspace = registry.register_path(root)
        host.workspaces = registry
        await host.store.create("session", directory=workspace.task_root)
        await bot_journal(store.journal("session"), "session", root)
        await host.receive_user_message("session", "BLOCK_TOOL", delivery_id="run")
        while not (root / "worker-detached-child-pid").exists():
            await asyncio.sleep(0.02)
        (root / "worker-pid").write_text(str(host.workers["session"].process.pid))
        (root / "ready").touch()
        await asyncio.Event().wait()
    finally:
        await host.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
