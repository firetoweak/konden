"""Background jobs publish a window into the same business Session."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
import json

from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.compact.core import (
    TASK,
    compact_seed,
    load_document,
    projected_tail,
    save_document,
    window_preamble,
)
from konden.assistant.compact.store import CompactStore
from konden.assistant.failures import assistant_failure_message
from konden.assistant.workspaces import bound_directory
from konden.filesystem.workspace import FileWorkspace
from konden.llm.api import (
    InvalidLLMResponse,
    LLMAuthenticationError,
    LLMContextLengthError,
    LLMProviderError,
    LLMTransientError,
)


class CompactHost:
    def __init__(self, host):
        self.host = host
        self.store = CompactStore(host.store.root)
        self.gateway = FileArtifactGateway(host.store.root)
        self.locks = {}
        self.readers = {}
        self.tasks = asyncio.TaskGroup()

    def lock(self, session):
        return self.locks.setdefault(session, asyncio.Lock())

    def cancel_readers(self):
        for task in self.readers.values():
            task.cancel()

    async def route(self, operation, identity, arguments):
        if operation == "compact_complete":
            return await self.complete(identity, arguments)
        if operation != "compact_boundary":
            raise ValueError(operation)
        return await self.boundary(identity, arguments["pressure"])

    async def read(self, job):
        reader, source = job["reader"], job["source"]
        try:
            sessions = self.host.store
            directory = bound_directory(await sessions.journal(source).snapshot(source))
            data = dict(source=source, upto=job["upto"], window=job["window"], **json.loads(job["bundle"]))
            if not sessions.path(reader).parent.exists():
                await sessions.create(reader, directory=directory, initial_fact={
                    "fact_type": TASK, "data": data, "source": "compact",
                    "delivery_id": TASK, "requests_decision": True,
                })
            journal = sessions.journal(reader)
            await journal.prepare_recovery(reader)
            if compact_seed(await journal.snapshot(reader)) != (TASK, data):
                raise ValueError("invalid handoff reader seed")
            async with AsyncExitStack() as resources:
                assembly = await build_assistant_assembly(
                    self.host.config, None, journal, session_id=reader, home=self.host.home,
                    compact_transport=self.route, workspace=FileWorkspace(directory),
                    personal_directory=sessions.path(reader).parent,
                )
                resources.push_async_callback(assembly.mcp.client_manager.aclose)
                resources.push_async_callback(assembly.scheduler.close)
                await assembly.scheduler.wake(reader)
                await assembly.scheduler.wait_idle()
        except (InvalidLLMResponse, LLMAuthenticationError, LLMContextLengthError,
                LLMProviderError, LLMTransientError) as error:
            self.store.fail(reader, assistant_failure_message(error))
        finally:
            self.readers.pop(reader)

    async def boundary(self, source, pressure):
        if not self.host.ready:
            return "continue"
        async with self.lock(source):
            boundary = self.host.active[source].compact
            job = self.store.job(source)
            if job is None:
                if not pressure:
                    return "continue"
                snapshot = await boundary.snapshot()
                if not snapshot["safe"]:
                    return "continue"
                job = self.store.start(source, snapshot)
            if job["failure"] is not None:
                return "continue"
            if job["summary"] is None:
                reader = job["reader"]
                if reader not in self.readers:
                    self.readers[reader] = self.tasks.create_task(self.read(job))
                return "continue"
            if job["prepared"] is None:
                snapshot = await boundary.snapshot()
                if not snapshot["safe"]:
                    return "continue"
                self.prepare_window(job, snapshot)
                job = self.store.reader_job(job["reader"])
            await boundary.publish(json.loads(job["prepared"]))
            self.store.publish(job["reader"])
            return "continue"

    def prepare_window(self, job, snapshot):
        if snapshot["window"] != job["window"]:
            raise ValueError("stale handoff")
        source = job["source"]
        material = json.loads(job["bundle"])
        bundle = load_document(self.gateway, source, snapshot["bundle"])
        # Restate P's observations, then replay (P,Q] in its original order.
        frozen = load_document(self.gateway, source, material["bundle"])
        p, q = job["upto"], snapshot["position"]
        provenance = {
            "source": source,
            "source_window": job["window"],
            "upto": p,
            "request": material["inherited"],
        }
        before = window_preamble(
            job["summary"], p, snapshot["catalog"], snapshot["assignment"], frozen["memories"],
            frozen["controls"], frozen.get("proactive"),
        )
        after = projected_tail(bundle["records"], p, q)
        messages = [*before, *after]
        context = save_document(self.gateway, source, {"messages": messages})
        handoff = save_document(
            self.gateway, source, {"text": job["summary"], **provenance}
        )
        self.store.prepare(
            job["reader"],
            {
                "handoff": {"reader": job["reader"], "artifact": handoff, **provenance},
                "window": {
                    "id": job["reader"],
                    "parent": job["window"],
                    "upto": p,
                    "cutover": q,
                    "context": context,
                    "bundle": snapshot["bundle"],
                },
            },
        )

    async def complete(self, reader, arguments):
        job = self.store.reader_job(reader)
        if job is None:
            raise ValueError("unknown handoff worker")
        async with self.lock(job["source"]):
            job = self.store.reader_job(reader)
            if job["published"] == 2:
                return
            self.store.finish(reader, arguments["handoff"])
        if self.host.ready:
            await self.host.active[job["source"]].scheduler.wake(job["source"])
