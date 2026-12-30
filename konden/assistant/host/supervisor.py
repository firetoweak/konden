"""Host-owned processes. Presence here means residency, never Session existence."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
import multiprocessing
import os

from konden.assistant.host.ipc import PipePeer, ProcessFailure, WorkerFailed
from konden.assistant.host.llm_port import complete_llm_chat
from konden.assistant.host.spawn import start_worker, terminate_worker
from konden.assistant.host.worker import worker_main
from konden.assistant.session_tools import MAIN_SESSION_ID
from konden.execution.local.windows_job import WindowsJob


class WorkerExited(WorkerFailed):
    """Interrupted execution that can be recovered after the process exits."""


class Worker:
    def __init__(self, identity, owner, *, recovering):
        self.identity = identity
        self.owner = owner
        self.recovering = recovering
        self.started = self.updated = datetime.now(UTC)
        self.revision = 0
        self.idle_revision = -1
        self.closing = False
        self.exited = asyncio.Event()
        self.changed = asyncio.Event()
        self.failure = None
        self.requests = 0

    @property
    def busy(self):
        return self.idle_revision != self.revision

    def start(self):
        host = self.owner.host
        context = multiprocessing.get_context("spawn")
        local, remote = context.Pipe()
        admitted, admit = context.Pipe(duplex=False)
        # Provider connections stay here. Only immutable settings cross the spawn boundary.
        self.process = context.Process(
            target=worker_main, name=f"session:{self.identity}",
            args=(remote, admitted, self.identity, host.home, replace(host.config, llm=None),
                  host.command_environment, host.enable_external_events),
        )
        try:
            start_worker(self.process, extra_handles=(local, remote, admitted, admit))
            if self.owner.job is not None:
                self.owner.job.assign(self.process.pid)
            if not self.recovering:
                admit.send(None)
        except BaseException:
            admit.close()
            local.close()
            if self.process.pid is not None:
                terminate_worker(self.process)
                self.process.join()
            self.process.close()
            raise
        finally:
            remote.close()
            with suppress(OSError):
                admitted.close()
            if not self.recovering:
                admit.close()
        self.admit = admit
        self.peer = PipePeer(local, self.route, self.signal, peer_alive=self.process.is_alive)
        self.reader = asyncio.create_task(self.watch(), name=f"worker:{self.identity}")
        self.reader.add_done_callback(self._finished)

    def _finished(self, task):
        if task.cancelled():
            return
        # Callers observe main failures via wait_idle or the next read. An asynchronous
        # delivery to another Session may have no waiter to observe an internal error.
        error = task.exception()
        if error is None and self.identity != MAIN_SESSION_ID and not isinstance(self.failure, WorkerExited):
            error = self.failure
        if error is not None and (self.identity != MAIN_SESSION_ID or error is not self.failure):
            task.get_loop().call_exception_handler({
                "message": f"Worker failed: {self.identity}", "exception": error, "task": task,
            })

    async def route(self, operation, target, arguments):
        if target != self.identity:
            raise ValueError("request does not belong to this Worker")
        self.updated = datetime.now(UTC)
        if operation == "llm_chat":
            request_id = self.peer.active_request_id

            async def delta(text):
                self.updated = datetime.now(UTC)
                await self.peer.send(("delta", request_id, text))

            async def reasoning(text):
                self.updated = datetime.now(UTC)
                await self.peer.send(("reasoning_delta", request_id, text))

            return await complete_llm_chat(
                self.owner.host.config.llm, arguments, delta, reasoning, session_id=target,
            )
        return await self.owner.host.route(operation, target, arguments)

    async def signal(self, kind, *values):
        if kind == "idle":
            self.idle_revision, = values
            self.changed.set()
            self.owner.host.inbox_changed()
            await self.owner.host.worker_idle(self.identity)
            await self.retire()
        elif kind == "interrupted":
            self.failure = WorkerExited(self.identity, values[0])
        elif kind == "failure":
            self.failure = WorkerFailed(self.identity, values[0])
        elif kind == "stopping":
            self.closing = True
        else:
            raise ValueError(kind)

    async def retire(self):
        # A new reservation invalidates even an idle message already in the pipe.
        if self.identity != MAIN_SESSION_ID and not self.requests and not self.busy:
            await self.shutdown()

    async def shutdown(self):
        if not self.closing:
            self.closing = True
            with suppress(EOFError, BrokenPipeError, ConnectionResetError):
                await self.peer.send(("shutdown",))

    async def watch(self):
        try:
            if self.recovering:
                with self.admit:
                    await self.owner.host.recover_worker(self.identity)
                    # A concurrent stop can commit directly until we admit this Worker.
                    async with self.owner.host._delivery_lock:
                        self.recovering = False
                        self.admit.send(None)
            await self.peer.run()
        except (EOFError, ConnectionResetError, BrokenPipeError) as error:
            if self.peer.failure is not None:
                self.failure = self.peer.failure
            elif not self.closing and self.failure is None:
                self.failure = WorkerExited(self.identity, ProcessFailure.capture(error))
        except Exception as error:
            self.failure = error
            raise
        finally:
            self.closing = True
            if self.failure is not None and self.process.is_alive():
                terminate_worker(self.process)
            await self.peer.close(self.failure or RuntimeError("Worker closed"))
            self.peer.connection.close()
            await asyncio.to_thread(self.process.join)
            code = self.process.exitcode
            self.process.close()
            if code and self.failure is None and not self.owner.closed:
                self.failure = WorkerExited(self.identity, ProcessFailure("ProcessExit", f"exit code {code}", ""))
            del self.owner.live[self.identity]
            if self.failure is not None and not self.owner.closed:
                self.owner.failures[self.identity] = self.failure
            self.exited.set()
            self.changed.set()
            if isinstance(self.failure, WorkerExited) and not self.owner.closed:
                await self.owner.host.worker_exited(self.identity)

    async def request(self, operation, arguments):
        self.requests += 1
        self.revision += 1
        try:
            return await self.peer.request(operation, self.identity, dict(arguments, revision=self.revision))
        except (EOFError, ConnectionResetError, BrokenPipeError):
            await self.exited.wait()
            if self.failure is not None:
                raise self.failure from None
            raise
        finally:
            self.requests -= 1
            await self.retire()


class SessionWorkers:
    def __init__(self, host):
        self.host = host
        self.live: dict[str, Worker] = {}
        self.failures: dict[str, BaseException] = {}
        self.closed = False
        self.job = WindowsJob.create() if os.name == "nt" else None

    def require_open(self, identity):
        if self.closed:
            raise RuntimeError("Session host closed")
        failure = self.failures.get(identity)
        if failure is not None and not isinstance(failure, WorkerExited):
            raise failure

    async def _get(self, identity, *, start=True):
        while True:
            self.require_open(identity)
            worker = self.live.get(identity)
            if worker is None:
                if not start:
                    return None
                # No await between testing the slot and reserving it.
                worker = Worker(identity, self, recovering=identity in self.failures)
                worker.start()
                self.failures.pop(identity, None)
                self.live[identity] = worker
            if not worker.closing:
                return worker
            await worker.exited.wait()

    async def request(self, identity, operation, **arguments):
        worker = await self._get(identity)
        return await worker.request(operation, arguments)

    async def wake(self, identity, *, cancel_before=0):
        # Admission happened in the Journal. A cold start must not delay the sender.
        worker = await self._get(identity)
        if not worker.busy:
            worker.started = worker.updated = datetime.now(UTC)
        worker.revision += 1
        await worker.peer.send(("wake", worker.revision, cancel_before))

    async def wait_idle(self, identity):
        while True:
            worker = await self._get(identity, start=False)
            if worker is None and identity in self.failures:
                raise self.failures[identity]
            if worker is None or not worker.busy:
                return
            worker.changed.clear()
            await worker.changed.wait()

    async def interrupt(self, identity, **arguments):
        worker = await self._get(identity, start=False)
        if worker is None or worker.recovering:
            return False
        await worker.request("interrupt", arguments)
        return True

    async def close(self):
        self.closed = True
        workers = list(self.live.values())
        try:
            await asyncio.gather(*(worker.shutdown() for worker in workers))
            if workers:
                _, pending = await asyncio.wait([w.reader for w in workers], timeout=5)
                for worker in workers:
                    if worker.reader in pending and not worker.exited.is_set() and worker.process.is_alive():
                        terminate_worker(worker.process)
                await asyncio.gather(*(w.reader for w in workers))
        finally:
            if self.job is not None:
                self.job.close()
