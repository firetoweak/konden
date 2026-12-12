"""A real Host whose model observes command results before deciding its next action."""
from __future__ import annotations

import asyncio
from functools import partial
import json
from pathlib import Path
import sys

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.filesystem.registry import WorkspaceRegistry
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from tests.fixtures.bots import bot_journal
from tests.fixtures.rest import finish
from tests.fixtures.session_worker import config_for, load_toolsets


class ObservingCommandLlm:
    def __init__(self, root):
        self.root = root

    async def chat(self, messages, model, **kwargs):
        with (self.root / "model-calls").open("a") as stream:
            stream.write("call\n")
        if "execute_command" not in {tool["function"]["name"] for tool in kwargs["tools"]}:
            return load_toolsets("commands")
        background = (self.root / "background-mode").exists()
        if any(message["role"] == "tool" and json.loads(message["content"])["code"] != "TOOLSET_LOADED"
               for message in messages):
            (self.root / "observed.json").write_text(json.dumps(messages), encoding="utf-8")
            (self.root / "handoff").touch()
            return LLMCallResult(finish(kwargs["tools"], "done"), LLMUsage(input_tokens=10, output_tokens=5))
        command = (self.root / "command").read_text(encoding="utf-8")
        return LLMCallResult(LLMResponse(calls=(ToolCall(
            "repeat", "execute_command", json.dumps({"command": command, "wait_seconds": 0 if background else 30}),
        ),)), LLMUsage(input_tokens=10, output_tokens=5))


async def main(root):
    home = KondenHome(root / "home")
    home.initialize()
    registry = WorkspaceRegistry.load(home.workspaces_path)
    store = SessionStore(home.runtime_sessions_root)
    host = HostSupervisor(store, partial(config_for, root), home, None, llm=ObservingCommandLlm(root))
    try:
        if not store.path("session").is_file():
            workspace = registry.register_path(root)
            # Host loaded the same empty registry before initial registration.
            host.workspaces = registry
            await host.store.create("session", directory=workspace.task_root)
            await bot_journal(store.journal("session"), "session", root)
            await host.receive_user_message("session", "run the command", delivery_id="run")
        else:
            await host.resume_unfinished_sessions()
        (root / "ready").touch()
        while not (root / "close-host").exists():
            await asyncio.sleep(.02)
    finally:
        await host.close()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve()))
