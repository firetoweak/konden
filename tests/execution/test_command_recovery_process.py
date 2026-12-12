"""Worker loss must query the surviving owner, never relaunch a Command."""
import asyncio
from functools import partial
import json
import os
import sqlite3
import sys
import threading
from unittest.mock import patch

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.filesystem.registry import WorkspaceRegistry
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from tests.execution.test_host_process_process import shell, until
from tests.fixtures.bots import bot_journal
from tests.fixtures.rest import finish
from tests.fixtures.session_worker import config_for, load_toolsets

pytestmark = [pytest.mark.process, pytest.mark.skipif(sys.platform not in {"win32", "linux", "darwin"}, reason="Host ownership")]


@pytest.mark.parametrize("at_recovery", ["running", "completed", "not_started"])
def test_worker_loss_recovers_actual_command_without_reexecution(tmp_path, at_recovery):
    async def scenario():
        root = tmp_path / "project"
        root.mkdir()
        home = KondenHome(tmp_path / "home")
        store = SessionStore(home.runtime_sessions_root)
        workspace = WorkspaceRegistry.load(home.workspaces_path).register_path(root)
        results = []
        output = []

        class Llm:
            async def chat(self, messages, model, **kwargs):
                if "execute_command" not in {tool["function"]["name"] for tool in kwargs["tools"]}:
                    return load_toolsets("commands")
                tools = [message for message in messages if message["role"] == "tool"
                         and json.loads(message["content"])["code"] != "TOOLSET_LOADED"]
                if tools:
                    results.append(json.loads(tools[-1]["content"]))
                    response = finish(kwargs["tools"], "recovered")
                else:
                    code = ("import time;from pathlib import Path;"
                            "Path('runs').write_text(Path('runs').read_text()+'run\\n' if Path('runs').exists() else 'run\\n');"
                            "\nwhile not Path('finish').exists(): time.sleep(.02)")
                    response = LLMResponse(calls=(ToolCall("command", "execute_command", json.dumps({
                        "command": shell(sys.executable, "-u", "-c", code), "wait_seconds": 30,
                    })),))
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        host = HostSupervisor(store, partial(config_for, root), home, lambda *args: output.append(args), llm=Llm())
        blocked = asyncio.Event()
        release = asyncio.Event()
        execute = host.commands.manager.execute

        async def before_spawn(*args, **kwargs):
            blocked.set()
            await release.wait()
            return await execute(*args, **kwargs)

        if at_recovery == "not_started":
            host.commands.manager.execute = before_spawn
        try:
            await host.store.create("a", directory=workspace.task_root)
            await bot_journal(store.journal("a"), "a", root)
            await host.accept_input("a", "run", delivery_id="one")

            async def started():
                return blocked.is_set() if at_recovery == "not_started" else (root / "runs").exists()

            await until(started)
            worker = host.workers["a"]
            worker.process.terminate()
            await asyncio.wait_for(worker.exited.wait(), 15)
            host.commands.manager.execute = execute
            if at_recovery == "completed":
                (root / "finish").touch()
                (entry,) = host.commands.manager._commands.values()
                await host.commands.manager.wait("a", entry.command_id)
            await host.resume("a")

            async def recovered():
                return bool(output)

            await until(recovered)
            expected = {"running": "COMMAND_BACKGROUND", "completed": "COMMAND_COMPLETED",
                        "not_started": "COMMAND_NOT_STARTED"}[at_recovery]
            assert results[-1]["code"] == expected, results
            if at_recovery == "not_started":
                assert not (root / "runs").exists()
            else:
                assert (root / "runs").read_text().splitlines() == ["run"]
        finally:
            await host.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("at_cancel", ["metadata", "spawn"])
def test_cancel_seals_launches_before_closing_continuation(tmp_path, at_cancel):
    from konden.runtime import SqliteJournal, StepContinuationCancelled

    async def scenario():
        root = tmp_path / "project"
        root.mkdir()
        home = KondenHome(tmp_path / "home")
        store = SessionStore(home.runtime_sessions_root)
        workspace = WorkspaceRegistry.load(home.workspaces_path).register_path(root)
        calls = 0

        class Llm:
            async def chat(self, messages, model, **kwargs):
                if "execute_command" not in {tool["function"]["name"] for tool in kwargs["tools"]}:
                    return load_toolsets("commands")
                nonlocal calls
                calls += 1
                if calls <= 2:
                    code = ("import time;time.sleep(60)" if calls == 1 else
                            "from pathlib import Path;Path('new-turn').touch()")
                    response = LLMResponse(calls=(ToolCall(f"run-{calls}", "execute_command", json.dumps({
                        "command": shell(sys.executable, "-u", "-c", code), "wait_seconds": 30,
                    })),))
                else:
                    response = finish(kwargs["tools"], "done")
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        host = HostSupervisor(store, partial(config_for, root), home, lambda *args: None, llm=Llm())
        metadata_entered, release_metadata = asyncio.Event(), asyncio.Event()
        pause_entered, stop_sent, release_stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
        spawn_entered, release_spawn = threading.Event(), threading.Event()
        closed_at_spawn = []
        workspace_lookup, route = host._git_workspace, host._route
        executing = False

        async def held_workspace(session_id):
            if executing:
                metadata_entered.set()
                await release_metadata.wait()
            return await workspace_lookup(session_id)

        async def held_route(operation, session_id, arguments, **kwargs):
            nonlocal executing
            if operation == "command_execute":
                executing = True
            if operation == "command_pause":
                pause_entered.set()
            if operation == "command_interrupt":
                stop_sent.set()
                await release_stop.wait()
            result = await route(operation, session_id, arguments, **kwargs)
            if operation == "command_resume":
                release_metadata.set()
            return result

        if os.name == "nt":
            from konden.execution.process_win import Running
            module = "konden.execution.process_win"
        else:
            from konden.execution.process_owner import Running
            module = "konden.execution.process_owner"

        def held_spawn(*args, **kwargs):
            if not spawn_entered.is_set():
                spawn_entered.set()
                assert release_spawn.wait(15)
                with sqlite3.connect(store.require("a")) as database:
                    closed_at_spawn.append(bool(database.execute(
                        "SELECT 1 FROM events WHERE event_type = 'step.continuation.cancelled'"
                    ).fetchone()))
            return Running(*args, **kwargs)

        host._git_workspace, host._route = held_workspace, held_route
        cancelling = None
        if at_cancel == "spawn":
            release_metadata.set()
        else:
            release_spawn.set()
        try:
            with patch(module + ".Running", held_spawn):
                await store.create("a", directory=workspace.task_root)
                await bot_journal(store.journal("a"), "a", root)
                await host.accept_input("a", "run", delivery_id="one")
                async def reached_metadata():
                    assert not host.current_failure("a"), host.current_failure("a")
                    return metadata_entered.is_set()

                await until(reached_metadata)
                if at_cancel == "spawn":
                    assert await asyncio.to_thread(spawn_entered.wait, 15)
                cancelling = asyncio.create_task(host.cancel_turn("a"))
                await asyncio.wait_for(pause_entered.wait(), 15)
                if at_cancel == "spawn":
                    events = await SqliteJournal(store.require("a")).snapshot("a")
                    assert not any(isinstance(event.payload, StepContinuationCancelled) for event in events)
                release_spawn.set()
                await asyncio.wait_for(stop_sent.wait(), 15)
                events = await SqliteJournal(store.require("a")).snapshot("a")
                assert any(isinstance(event.payload, StepContinuationCancelled) for event in events)

                async def admitted():
                    return bool(host.commands.manager._commands)

                await until(admitted)
                old, = host.commands.manager._commands.values()
                # Even with stop IPC held back, an old queued command cannot acquire a PID.
                if at_cancel == "metadata":
                    assert old.pid is None
                    assert old.state == "stopped"
                else:
                    assert old.pid is not None
                    assert closed_at_spawn == [False]
                release_stop.set()
                await asyncio.wait_for(cancelling, 15)
                # The old Worker may exit instead of sending command_resume.
                # The metadata latch only belongs to that cancelled launch.
                release_metadata.set()
                assert old.state == "stopped"
                events = await SqliteJournal(store.require("a")).snapshot("a")
                assert any(isinstance(event.payload, StepContinuationCancelled) for event in events)
                await host.accept_input("a", "run again", delivery_id="two")

                async def new_turn_started():
                    return (root / "new-turn").exists()

                await until(new_turn_started)
        finally:
            release_metadata.set()
            release_spawn.set()
            release_stop.set()
            if cancelling is not None:
                await asyncio.gather(cancelling, return_exceptions=True)
            await host.close()

    asyncio.run(scenario())


def test_foreground_cancel_stops_writer_and_does_not_continue(tmp_path):
    async def scenario():
        root = tmp_path / "project"
        root.mkdir()
        home = KondenHome(tmp_path / "home")
        store = SessionStore(home.runtime_sessions_root)
        workspace = WorkspaceRegistry.load(home.workspaces_path).register_path(root)
        output = []

        class Llm:
            async def chat(self, messages, model, **kwargs):
                if "execute_command" not in {tool["function"]["name"] for tool in kwargs["tools"]}:
                    return load_toolsets("commands")
                code = "import time;from pathlib import Path;\nwhile True:\n with Path('writes').open('a') as f: f.write('x')\n time.sleep(.02)"
                return LLMCallResult(LLMResponse(calls=(ToolCall("write", "execute_command", json.dumps({
                    "command": shell(sys.executable, "-u", "-c", code), "wait_seconds": 30,
                })),)), LLMUsage(input_tokens=10, output_tokens=5))

        host = HostSupervisor(store, partial(config_for, root), home, lambda *args: output.append(args), llm=Llm())
        try:
            await host.store.create("a", directory=workspace.task_root)
            await bot_journal(store.journal("a"), "a", root)
            await host.accept_input("a", "write", delivery_id="one")

            async def started():
                return (root / "writes").exists()

            await until(started)
            await asyncio.wait_for(host.cancel_turn("a"), 15)
            captured = (root / "writes").read_bytes()
            await asyncio.sleep(.15)
            assert (root / "writes").read_bytes() == captured
            assert not output
            from konden.runtime import CommandOutcomeReceived, SqliteJournal
            events = await SqliteJournal(store.require("a")).snapshot("a")
            outcomes = [event.payload.outcome.value for event in events if isinstance(event.payload, CommandOutcomeReceived)]
            assert outcomes[-1]["code"] == "COMMAND_INTERRUPTED"
            assert not await host.commands.manager.list("a")
        finally:
            await host.close()

    asyncio.run(scenario())
