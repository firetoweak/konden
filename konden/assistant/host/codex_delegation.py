"""Delegate to Codex sessions and import completed A2A deliveries."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from io import BytesIO
from uuid import UUID, uuid4

from pydantic import ValidationError

from konden.assistant.a2a import (
    A2A_ACCEPTED,
    A2A_COMPLETED,
    CodexWork,
)
from konden.assistant.a2a_facts import (
    A2A_DISPATCHED,
    A2A_FINISHED,
    A2A_PREPARED,
    A2A_SOURCE,
    A2A_STARTED,
)
from konden.assistant.attachments import AttachmentGateway, AttachmentSnapshot
from konden.assistant.host.agent_roster import AgentDeletedError
from konden.assistant.host.codex_app_server import CodexDisconnected
from konden.assistant.host.ipc import WorkerFailed
from konden.assistant.subagent.subagent import project_returned
from konden.runtime import DeliveryIdentity, DomainFactCommitted, EventDraft
from konden.runtime.json_values import thaw_value

DISPATCH_TIMEOUT_SECONDS = 30


def _unknown(started=None):
    return {"ok": None, "code": "A2A_RESULT_UNKNOWN",
            "error": "结果未确认，请先核对原任务，避免重复派单。",
            "data": {} if started is None else {key: started[key] for key in ("task_id", "codex_thread_id") if key in started}}


class CodexDelegation:
    def __init__(self, host):
        self.host = host
        self.workspaces = host.home.state_root / "a2a_tasks"
        self.attachments = AttachmentGateway(host.store.root)
        self.external = host.external_messages
        self.tasks: dict[tuple[str, str], asyncio.Task] = {}
        self.closing = False

    def _watch(self, session_id, command_id, coroutine):
        identity = (session_id, command_id)
        task = asyncio.create_task(coroutine)
        self.tasks[identity] = task
        task.add_done_callback(lambda _: self.tasks.pop(identity))
        self.host._track(session_id, task)
        return task

    async def _record(self, session_id, command_id, kind, data):
        await self.host.store.journal(session_id).accept_delivery(EventDraft(
            event_id=f"{kind}:{command_id}", session_id=session_id,
            payload=DomainFactCommitted(kind, data), occurred_at=datetime.now(UTC),
            causation_id=command_id, delivery=DeliveryIdentity(A2A_SOURCE, f"{kind}:{command_id}"),
        ))

    async def delegate(self, session_id, arguments):
        deadline = asyncio.get_running_loop().time() + DISPATCH_TIMEOUT_SECONDS
        arguments = dict(arguments)
        command_id = arguments.pop("command_id")
        try:
            work = CodexWork.model_validate(arguments)
        except ValidationError as error:
            return {"ok": False, "code": "INVALID_ARGUMENT", "error": str(error)}
        if work.codex_session_id is not None and not self.external.has_local_codex(work.codex_session_id):
            return {"ok": False, "code": "CODEX_SESSION_NOT_FOUND", "error": "请选择已关联的 Codex 会话。"}
        try:
            async with asyncio.timeout_at(deadline):
                server = await self.external.codex_link.require()
        except CodexDisconnected as error:
            return {"ok": False, "code": "CODEX_DISCONNECTED", "error": str(error)}
        except TimeoutError:
            return {"ok": False, "code": "CODEX_DISCONNECTED", "error": "连接 Codex 超时，尚未派单。"}
        workspace = None
        if work.codex_session_id is None:
            workspace = (self.workspaces / uuid4().hex).resolve()
            workspace.mkdir(parents=True)
        await self._record(session_id, command_id, A2A_DISPATCHED, {"work": work.model_dump()})
        ready = asyncio.get_running_loop().create_future()
        reference = {} if work.codex_session_id is None else {"codex_thread_id": str(UUID(work.codex_session_id))}
        task = self._watch(session_id, command_id,
                           self._follow(session_id, command_id, server, workspace, work, ready, reference))
        try:
            async with asyncio.timeout_at(deadline):
                done, _ = await asyncio.wait((ready, task), return_when=asyncio.FIRST_COMPLETED)
                if ready in done:
                    return ready.result()
                # Internal failures remain visible to the caller and Host boundary.
                return await task
        except TimeoutError:
            task.cancel()
            return _unknown(reference)

    async def _follow(self, session_id, command_id, server, workspace, work, ready, reference):
        from konden.a2a_transport import ResultUnknown, WorkFailed
        from konden.assistant.host.a2a_codex import run_a2a_task

        async def prepared(task_id, thread_id, name, output):
            data = {"task_id": task_id, "codex_thread_id": str(UUID(thread_id)),
                    "codex_session_name": name, "output": output}
            await self._record(session_id, command_id, A2A_PREPARED, data)
            reference.update(data)

        async def accepted(turn_id):
            await self._record(session_id, command_id, A2A_STARTED, {**reference, "turn_id": turn_id})
            reference["turn_id"] = turn_id
            if work.codex_session_id is None:
                await self.external.bind_local_codex(UUID(reference["codex_thread_id"]).hex)
            ready.set_result({"ok": True, "code": A2A_ACCEPTED, "data": {
                "task_id": reference["task_id"], "codex_thread_id": reference["codex_thread_id"],
                "message": f"已交给 Codex：{reference['codex_session_name'] or '新会话'}。完成后报告和文件会送到这里，不用等待，也不要重复派单。",
            }})
            await self.external.notify_changed()

        try:
            task = await run_a2a_task(server, workspace, work, prepared, accepted)
            result = await self._result(session_id, work, task, reference["codex_thread_id"])
        except WorkFailed as error:
            result = {"ok": False, "code": "A2A_TASK_FAILED", "error": str(error),
                      "data": _unknown(reference)["data"]}
        except (ResultUnknown, CodexDisconnected, TimeoutError):
            result = _unknown(reference)
        except asyncio.CancelledError:
            if self.closing:
                raise
            result = _unknown(reference)
        if ready.done():
            await self._deliver(session_id, command_id, result)
        else:
            await self._record(session_id, command_id, A2A_FINISHED, result)
            ready.set_result(result)
        return result

    async def _result(self, session_id, work, task, accepted_thread):
        files, report, name = await asyncio.to_thread(self._receive_delivery, session_id, work, task, accepted_thread)
        return {"ok": True, "code": A2A_COMPLETED, "data": {
            "codex_session_name": name, "task_id": task.id, "report": report, "files": files,
            "codex_thread_id": accepted_thread,
        }}

    async def _deliver(self, session_id, command_id, result):
        journal = self.host.store.journal(session_id)
        while True:
            if session_id in self.host.intentionally_stopped or project_returned(await journal.snapshot(session_id)):
                return
            try:
                await self.host.request("fact", session_id, {
                    "source": A2A_SOURCE, "fact_type": A2A_FINISHED,
                    "delivery_id": f"{A2A_FINISHED}:{command_id}", "requests_decision": True,
                    "causation_id": command_id, "data": result,
                    "artifact_refs": tuple(file["attachment_id"] for file in result.get("data", {}).get("files", ())),
                })
            except AgentDeletedError:
                return
            except WorkerFailed:
                await asyncio.sleep(30)
            else:
                return

    async def restore(self, session_id, events):
        pending, started = {}, {}
        for event in events:
            if not isinstance(event.payload, DomainFactCommitted):
                continue
            if event.payload.fact_type == A2A_DISPATCHED:
                pending[event.causation_id] = CodexWork.model_validate(thaw_value(event.payload.data)["work"])
            elif event.payload.fact_type in {A2A_PREPARED, A2A_STARTED}:
                started[event.causation_id] = thaw_value(event.payload.data)
            elif event.payload.fact_type == A2A_FINISHED:
                pending.pop(event.causation_id)
        for command_id, work in pending.items():
            if (session_id, command_id) not in self.tasks:
                self._watch(session_id, command_id, self._recover(session_id, command_id, work, started.get(command_id)))

    async def _recover(self, session_id, command_id, work, started):
        from a2a.types import Artifact, Part, Task

        from konden.a2a_transport import ResultUnknown, WorkFailed
        from konden.assistant.host.a2a_codex import read_codex_delivery
        from konden.assistant.host.codex_chat import (
            CodexChatUnavailable,
            native_codex_thread,
        )

        result = _unknown(started)
        if started is not None and "turn_id" in started:
            try:
                async with asyncio.timeout(DISPATCH_TIMEOUT_SECONDS):
                    server = await self.external.codex_link.require()
                    await native_codex_thread(server, UUID(started["codex_thread_id"]).hex)
                    delivery = await read_codex_delivery(server, started["task_id"], started["codex_thread_id"],
                        started["turn_id"], started["codex_session_name"], started["output"], work)
                    task = Task(id=started["task_id"], artifacts=[
                        Artifact(parts=[Part(text=delivery.report.strip()[:6000])], metadata=delivery.metadata),
                        *(Artifact(parts=[part]) for part in delivery.parts),
                    ])
                    result = await self._result(session_id, work, task, started["codex_thread_id"])
            except WorkFailed as error:
                result = {"ok": False, "code": "A2A_TASK_FAILED", "error": str(error),
                          "data": {"codex_thread_id": started["codex_thread_id"]}}
            except (ResultUnknown, CodexChatUnavailable, CodexDisconnected, TimeoutError):
                pass
        await self._deliver(session_id, command_id, result)

    async def close(self):
        self.closing = True
        tasks = tuple(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _receive_delivery(self, session_id, work, task, accepted_thread):
        from konden.a2a_transport import MAX_ARTIFACT_BYTES
        from konden.assistant.host.a2a_codex import CODEX_SESSION_NAME, CODEX_THREAD_ID

        (receipt,) = (dict(artifact.metadata) for artifact in task.artifacts if CODEX_THREAD_ID in artifact.metadata)
        if str(UUID(receipt[CODEX_THREAD_ID])) != accepted_thread:
            raise ValueError("A2A returned a different Codex session")
        name = receipt.get(CODEX_SESSION_NAME, "Codex")
        parts = [part for artifact in task.artifacts for part in artifact.parts]
        incoming = [part for part in parts if part.HasField("raw")]
        if sorted(part.filename for part in incoming) != sorted(work.output_files):
            raise ValueError("A2A completed task returned a different set of files")
        if sum(len(part.raw) for part in incoming) > MAX_ARTIFACT_BYTES:
            raise ValueError("A2A completed task exceeded the file limit")
        report = "\n\n".join(part.text for part in parts if part.HasField("text"))
        store = self.attachments.for_session(session_id)
        snapshot = AttachmentSnapshot()
        try:
            saved = [store.save_file_stream(BytesIO(part.raw), part.filename, snapshot=snapshot) for part in incoming]
        except BaseException as error:
            try:
                snapshot.discard()
            except OSError as cleanup_error:
                raise BaseExceptionGroup("A2A attachment write and cleanup failed", [error, cleanup_error]) from None
            raise
        snapshot.publish()
        files = [asdict(file) | {"path": str(store.files.materialize(file.attachment_id))} for file in saved]
        return files, report, name
