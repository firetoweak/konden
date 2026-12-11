from __future__ import annotations

import asyncio
from dataclasses import replace
import multiprocessing
from pathlib import Path
import threading

from konden.assistant.agent_git import identity as git_identity
from konden.assistant.agent_messages import recover_message_attempts
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.clarification import recover_clarification_attempts
from konden.assistant.commands import recover_command_attempts
from konden.assistant.control import recover_control_attempts
from konden.assistant.host.ipc import PipePeer, ProcessFailure
from konden.assistant.host.llm_port import WorkerLlmPort
from konden.assistant.host.spawn import (
    enter_worker_process_group,
    exit_worker_tree_with_parent,
    reclaim_worker_tree,
)
from konden.assistant.subtasks import (
    project_parent,
    project_task,
    record_interrupted_return,
    record_unexpected_return,
)
from konden.assistant.workspaces import bound_workspace
from konden.automation.recovery import recover_schedule_attempts
from konden.automation.routine_tool import recover_routine_attempts
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from konden.runtime import SqliteJournal
from konden.timing import install_timing_logging


async def run_worker(connection, session_id, path, config_factory, home_root, command_environment, git_workspace=None):
    journal = SqliteJournal(path)
    try:
        await _run_session(connection, session_id, journal, config_factory, home_root, command_environment, git_workspace)
    except Exception as error:
        try:
            returned = await record_unexpected_return(journal, session_id, error)
            if returned is not None:
                # One-way handoff: no dependency on the failed Worker's reader.
                await asyncio.to_thread(connection.send, ("return", *returned))
        except Exception as reporting_error:
            raise ExceptionGroup(
                "Worker failure and return handoff failure", [error, reporting_error]
            ) from None
        raise


async def _run_session(connection, session_id, journal, config_factory, home_root, command_environment, git_workspace=None):
    # Each process owns execution clients, caches and its single Journal.
    # The model implementation lives on the Host; this Worker only holds a Port.
    home = KondenHome(Path(home_root))
    await journal.prepare_recovery(session_id)
    config = config_factory()
    events = await journal.snapshot(session_id)
    workspace = bound_workspace(
        session_id,
        events,
        WorkspaceRegistry.load(home.workspaces_path),
    )
    task = project_task(events)
    if task is not None and task.cwd is not None:
        workspace = replace(workspace, task_root=(workspace.task_root / task.cwd).resolve())
    if git_workspace is not None:
        # Git identity belongs to this Bot, not the person launching the Host.
        # Environment defaults leave commit decisions and commands to the model.
        identity = git_identity(git_workspace.author)
        command_environment = {
            key: value for key, value in command_environment.items()
            if key.upper() not in identity
        } | identity
    stop = asyncio.Event()
    active_requests = 0
    ready = asyncio.Event()
    recovery_complete = asyncio.Event()
    revision = 0
    advertised = -1
    advertised_busy = False

    async def handle(operation, target, arguments):
        nonlocal revision, active_requests, advertised, advertised_busy
        assert target == session_id
        await ready.wait()
        if operation == "resume":
            # Rehydration must observe returns recorded by startup recovery.
            await recovery_complete.wait()
        active_requests += 1
        revision += 1
        try:
            if operation == "compact_publish":
                result = await assembly.compact.publish(arguments)
            elif operation == "compact_snapshot":
                result = await assembly.compact.snapshot(**arguments)
            elif operation == "compact_ready":
                await assembly.scheduler.wake(session_id)
                result = None
            elif operation == "fact":
                await assembly.runtime.receive_domain_fact(session_id, **arguments)
                parent = project_parent(await journal.snapshot(session_id))
                if parent is not None:
                    assembly.subtasks._parents[session_id] = parent
                if not await assembly.subtasks.note_returned(session_id):
                    await assembly.scheduler.wake(session_id)
                result = None
            elif operation == "create":
                result = await assembly.sessions.view(session_id)
            else:
                result = await getattr(assembly.sessions, operation)(
                    session_id, **arguments
                )
            # A startup idle notice may already be in transit. Invalidate it
            # before acknowledging a request that has started new work.
            if not assembly.scheduler.idle and not advertised_busy:
                advertised_busy = True
                advertised = -1
                await peer.send(("busy",))
            return result
        finally:
            active_requests -= 1
            assembly.scheduler.changed.set()

    async def signal(kind, *payload):
        nonlocal advertised
        if kind == "shutdown":
            stop.set()
            return
        if kind != "stop":
            raise ValueError(f"Unknown Worker signal: {kind}")
        (observed_revision,) = payload
        if (
            observed_revision == revision
            and active_requests == 0
            and assembly.scheduler.idle
        ):
            stop.set()
        else:
            advertised = -1
            await peer.send(("busy",))
            assembly.scheduler.changed.set()

    peer = PipePeer(connection, handle, signal)
    config = replace(config, llm=WorkerLlmPort(peer, session_id))

    async def model_selection_source(apply):
        return await peer.request("model_settings", session_id, {"apply": apply})

    async def sink(target, output_id, text):
        await peer.request(
            "output",
            target,
            {"output_id": output_id, "text": text},
        )

    async def preview_sink(target, phase, output_id, text):
        await peer.send(("preview", target, phase, output_id, text))

    async def subtask_output_sink(target, output_id, text):
        await peer.request("subtask_output", target, {"output_id": output_id, "text": text})

    async def thinking_sink(target, phase, output_id, text):
        await peer.send(("thinking", target, phase, output_id, text))

    # These callbacks only affect display; queue their IPC in the same event loop.
    notifications: set[asyncio.Task] = set()

    def notify(kind, *values):
        task = asyncio.create_task(peer.send((kind, *values)))
        notifications.add(task)

        def completed(done):
            notifications.discard(done)
            if not done.cancelled() and done.exception() is not None:
                peer.failure = done.exception()

        task.add_done_callback(completed)

    loop = asyncio.get_running_loop()
    install_timing_logging(forward=lambda values: loop.call_soon_threadsafe(notify, "timing", values))

    assembly = await build_assistant_assembly(
        config,
        sink,
        journal,
        session_id=session_id,
        workspace=workspace,
        command_environment=command_environment,
        context_usage_sink=lambda *values: notify("usage", *values),
        tool_progress_sink=lambda *values: notify("tool", *values),
        session_failed_sink=lambda *values: notify("session_failed", *values),
        preview_sink=preview_sink,
        thinking_sink=thinking_sink,
        subtask_output_sink=subtask_output_sink,
        session_transport=peer.request,
        model_selection_source=model_selection_source,
        home=home,
    )
    config.llm.bind_attachment_reader(assembly.read_attachment)
    before_advance = assembly.scheduler.before_advance

    async def after_recovery():
        await recovery_complete.wait()
        return await before_advance()

    assembly.scheduler.before_advance = after_recovery
    async with config.llm, assembly.mcp.client_manager:
        reader = asyncio.create_task(peer.run())
        stopped = asyncio.create_task(stop.wait())
        try:
            # Rebuild only this Session. An explicit resume separately resumes its children.
            from konden.assistant.runner import resume_session

            await recover_command_attempts(journal, session_id, peer.request)
            await recover_schedule_attempts(journal, session_id, peer.request)
            await recover_control_attempts(journal, session_id)
            await recover_clarification_attempts(journal, session_id, peer.request, sink)
            await recover_routine_attempts(journal, session_id, peer.request)
            await resume_session(
                assembly.runtime,
                assembly.surface,
                session_id,
                assembly.sessions._management,
                assembly.catalog,
            )
            # Accept facts while peers recover each other's sends, but do not
            # let either model advance until its unknown sends are resolved.
            ready.set()
            await recover_message_attempts(journal, session_id, peer.request, sink,
                                           subtask=assembly.subtasks.is_subtask(session_id))
            await assembly.subtasks.recover_messages(session_id)
            await record_interrupted_return(journal, session_id)
            await assembly.sessions.recover_control(session_id)
            parent = project_parent(events)
            if parent is not None:
                assembly.subtasks._parents[session_id] = parent
            recovery_complete.set()
            while not stop.is_set():
                changed = asyncio.create_task(assembly.scheduler.changed.wait())
                done, _ = await asyncio.wait(
                    (reader, stopped, changed), return_when=asyncio.FIRST_COMPLETED
                )
                if not changed.done():
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
                if reader in done:
                    await reader
                if assembly.scheduler._failure is not None:
                    raise assembly.scheduler._failure
                assembly.scheduler.changed.clear()
                if not assembly.scheduler.idle:
                    if not advertised_busy:
                        advertised_busy = True
                        advertised = -1
                        await peer.send(("busy",))
                    continue
                if (
                    active_requests == 0
                    and advertised != revision
                ):
                    observed_revision = revision
                    view = await assembly.sessions.view(session_id)
                    # Reading the view yields: a new request or decision may
                    # have started since the idle check above.
                    if (revision != observed_revision or active_requests != 0
                            or not assembly.scheduler.idle):
                        assembly.scheduler.changed.set()
                        continue
                    advertised = observed_revision
                    advertised_busy = False
                    await peer.send(
                        (
                            "idle",
                            observed_revision,
                            view.has_open_subtasks,
                        )
                    )
            await peer.send(("stopping",))
        finally:
            await peer.close(RuntimeError("Worker closed"))
            reader.cancel()
            stopped.cancel()
            await asyncio.gather(reader, stopped, return_exceptions=True)
            await assembly.scheduler.close()
            if notifications:
                await asyncio.gather(*notifications)


def worker_main(connection, session_id, path, config_factory, home_root, admitted, command_environment, git_workspace=None):
    enter_worker_process_group()
    parent = multiprocessing.parent_process()
    assert parent is not None
    threading.Thread(target=exit_worker_tree_with_parent, args=(parent,), daemon=True).start()
    try:
        # admitted is a one-shot Pipe end from the Host (was Event; SemLock
        # rebuild breaks under some Linux sandbox /dev/shm setups).
        admitted.recv()
        admitted.close()
        asyncio.run(run_worker(connection, session_id, path, config_factory, home_root, command_environment, git_workspace))
    except BaseException as error:
        # Process boundary: transport original diagnostics, then let the process fail.
        connection.send(("failure", ProcessFailure.capture(error)))
        raise
    finally:
        connection.close()
        reclaim_worker_tree()
