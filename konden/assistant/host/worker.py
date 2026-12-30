"""One replaceable execution process. Durable addresses and live resources stay with Host."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import replace
import multiprocessing
import threading

from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.compact.core import compact_seed
from konden.assistant.host.ipc import PipePeer, ProcessFailure
from konden.assistant.host.llm_port import WorkerLlmPort
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.spawn import (
    enter_worker_process_group,
    exit_worker_tree_with_parent,
    reclaim_worker_tree,
)
from konden.assistant.session_tools import MAIN_SESSION_ID, SessionTools
from konden.assistant.workspaces import UnboundSessionError
from konden.filesystem.workspace import FileWorkspace
from konden.runtime.dispatcher import ExecutionInterrupted
from konden.runtime.state import TURN_STOPPED


async def assemble(home, config, identity, peer, command_environment, *, enable_external_events: bool = True):
    store = SessionStore(home.runtime_sessions_root)
    journal = store.journal(identity)
    events = await journal.snapshot(identity)
    directory = await store.bound_directory(events)
    if directory is None:
        raise UnboundSessionError(identity)
    if not directory.is_dir():
        raise NotADirectoryError(directory)
    config = replace(config, llm=WorkerLlmPort(peer, identity))
    workspace = FileWorkspace(directory)

    async def failed(sender, text):
        await peer.request("model_failure", sender, {"text": text})

    if compact_seed(events):
        return await build_assistant_assembly(
            config, None, journal, session_id=identity, home=home, workspace=workspace,
            compact_transport=peer.request, personal_directory=store.path(identity).parent, session_failed_sink=failed,
        )

    async def deliver(sender, command_id, name, arguments):
        return await peer.request("deliver", sender, {
            "command_id": command_id, "name": name, "arguments": dict(arguments),
        })

    async def sink(sender, output_id, text):
        await peer.request("output", sender, {"command_id": output_id, "text": text})

    if identity == MAIN_SESSION_ID:
        personal = directory if directory == home.root / "workspace" else home.state_root / "main"
    else:
        personal = home.state_root / "delegates" / store.path(identity).parent.name
    personal.mkdir(parents=True, exist_ok=True)
    return await build_assistant_assembly(
        config, sink, journal, session_id=identity, home=home, workspace=workspace,
        history_store=store if identity == MAIN_SESSION_ID else None,
        session_tools=SessionTools(identity, deliver), personal_directory=personal,
        compact_transport=peer.request,
        external_transport=peer.request, automation_transport=peer.request,
        event_transport=peer.request if enable_external_events else None,
        command_transport=peer.request,
        command_environment=command_environment, session_failed_sink=failed,
    )


async def run_worker(connection, identity, home, config, command_environment, enable_external_events: bool = True):
    stop = asyncio.Event()
    ready = asyncio.Event()
    revision = 0
    requests = 0
    # Keep a parent stop and acceptance of an earlier human decision in one order.
    decisions = nullcontext() if identity == MAIN_SESSION_ID else asyncio.Lock()

    async def handle(operation, target, arguments):
        nonlocal requests, revision
        if target != identity:
            raise ValueError("wrong Session address")
        await ready.wait()
        requests += 1
        revision = max(revision, arguments.pop("revision"))
        try:
            if operation == "open":
                return None
            if operation == "accept_input":
                async with decisions:
                    return await assembly.sessions.accept_input(identity, **arguments)
            if operation == "resolve_control":
                async with decisions:
                    return await assembly.sessions.resolve_control(identity, **arguments)
            if operation == "interrupt":
                async def close_turn():
                    await assembly.runtime.stop_turn(identity, source=TURN_STOPPED, **arguments)
                async with decisions:
                    await scheduler.interrupt(close_turn)
                return None
            if operation == "compact_snapshot":
                return await assembly.compact.snapshot()
            if operation == "compact_publish":
                return await assembly.compact.publish(arguments)
            raise ValueError(operation)
        finally:
            requests -= 1
            scheduler.changed.set()

    async def signal(kind, *values):
        nonlocal revision
        if kind == "shutdown":
            stop.set()
        elif kind == "wake":
            revision = max(revision, values[0])
            assembly.runtime.cancel_before(identity, values[1])
            if ready.is_set():
                await scheduler.wake(identity)
        else:
            raise ValueError(kind)

    peer = PipePeer(connection, handle, signal)
    assembly = await assemble(
        home, config, identity, peer, command_environment,
        enable_external_events=enable_external_events,
    )
    scheduler = assembly.scheduler
    async with assembly.mcp.client_manager:
        reader = asyncio.create_task(peer.run())
        stopped = asyncio.create_task(stop.wait())
        failed = asyncio.create_task(scheduler.wait_failure())
        changed = None
        try:
            if not assembly.compact or not assembly.compact.context.is_reader:
                await assembly.sessions.restore(identity)
            ready.set()
            if revision:
                await scheduler.wake(identity)
            advertised = 0
            while not stop.is_set():
                changed = asyncio.create_task(scheduler.changed.wait())
                done, _ = await asyncio.wait((changed, reader, stopped, failed), return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    await reader
                if failed in done:
                    raise failed.result()
                if changed in done:
                    scheduler.changed.clear()
                    if revision != advertised and requests == 0 and scheduler.idle:
                        advertised = revision
                        await peer.send(("idle", advertised))
            await peer.send(("stopping",))
        finally:
            await peer.close(RuntimeError("Worker closed"))
            tasks = [reader, stopped, failed]
            if changed is not None:
                tasks.append(changed)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await scheduler.close()


def worker_main(connection, admitted, identity, home, config, command_environment, enable_external_events: bool = True):
    enter_worker_process_group()
    parent = multiprocessing.parent_process()
    assert parent is not None
    threading.Thread(target=exit_worker_tree_with_parent, args=(parent,), daemon=True).start()
    try:
        with admitted:
            admitted.recv()
        asyncio.run(run_worker(connection, identity, home, config, command_environment, enable_external_events))
    except BaseException as error:
        kind = "interrupted" if isinstance(error, ExecutionInterrupted) else "failure"
        connection.send((kind, ProcessFailure.capture(error)))
        raise
    finally:
        connection.close()
        reclaim_worker_tree()
