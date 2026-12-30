"""Host command ownership, durable completion, and Journal-backed delivery."""
import asyncio
from datetime import datetime
from pathlib import Path

from konden.assistant.commands import (
    background_commands,
    completed_commands,
)
from konden.execution.command import CommandStartError, ShellNotFoundError
from konden.execution.processes import CommandManager
from konden.runtime import CommandOutcomeReceived, utc_now


class CommandHost:
    def __init__(self, host):
        self.host = host
        self.started_at = utc_now()
        self.manager = CommandManager(
            host.home.state_root / "commands", host.command_environment,
            snapshot_image=lambda session, path: host.attachments.for_session(session).snapshot_image(path),
        )
        self.deliveries: dict[tuple[str, str, str], asyncio.Task] = {}
        self.closing = False

    def watch(self, session_id, initiating_id, identity):
        key = session_id, initiating_id, identity
        current = self.deliveries.get(key)
        if self.closing or (current is not None and not current.done()):
            return
        if current is not None and not current.cancelled():
            current.exception()
        self.deliveries[key] = asyncio.create_task(self._watch(key))

    async def _watch(self, key):
        try:
            await self._deliver(*key)
        except BaseException as error:
            if not self.closing:
                asyncio.get_running_loop().call_exception_handler({
                    "message": "Background command delivery interrupted", "exception": error,
                })
                await self.host.session_failed(key[0], "后台命令结果未能送达。可重试获取结果，不会重新执行命令。")
            raise
        else:
            del self.deliveries[key]

    def retry(self, session_id):
        for key in tuple(self.deliveries):
            if key[0] == session_id:
                self.watch(*key)

    async def stop(self, session_id):
        for entry in await self.manager.list(session_id):
            if entry["state"] == "running":
                await self.manager.stop(session_id, entry["command_id"])

    async def restore(self, session_id, events):
        delivered = completed_commands(events)
        for initiating_id, reference in background_commands(events):
            await self.manager.restore(session_id, reference)
            if reference["command_id"] not in delivered:
                self.watch(session_id, initiating_id, reference["command_id"])

    async def route(self, operation, session_id, arguments):
        identity = arguments.get("command_id")
        if operation == "command_pause":
            await self.manager.pause_launches(session_id)
            return None
        if operation == "command_resume":
            await self.manager.resume_launches(session_id, arguments["command_ids"])
            return None
        if operation == "command_execute":
            try:
                result = await self.manager.execute(
                    session_id, identity, arguments["command"], Path(arguments["cwd"]), arguments["wait_seconds"],
                )
            except ShellNotFoundError as exc:
                return {"ok": False, "code": "SHELL_NOT_FOUND", "shell": exc.shell_name,
                        "executable": exc.executable}
            except CommandStartError as exc:
                return {"ok": False, "code": "COMMAND_START_FAILED", "error": str(exc)}
            if result["backgrounded"]:
                self.watch(session_id, arguments["initiating_id"], identity)
            return {"ok": True, "command": result}
        if operation == "command_query":
            result = await self.manager.lookup(session_id, identity)
            if result is None:
                status = "not_started" if datetime.fromisoformat(arguments["started_at"]) >= self.started_at else "unknown"
                return {"status": status}
            if result["state"] == "running":
                self.manager.background(session_id, identity)
                result["backgrounded"] = True
                self.watch(session_id, arguments["initiating_id"], identity)
            else:
                # This is recovery of an uncommitted foreground Outcome.
                result["backgrounded"] = False
            return {"status": "found", "command": result}
        if operation == "command_read":
            return await self.manager.read(session_id, identity, arguments["stdout_offset"], arguments["stderr_offset"])
        if operation == "command_stop":
            return await self.manager.stop(session_id, identity)
        if operation == "command_interrupt":
            await self.manager.interrupt(session_id, identity)
            return None
        if operation == "command_list":
            return await self.manager.list(session_id)
        raise ValueError(operation)

    async def _deliver(self, session_id, initiating_id, identity):
        journal = self.host.store.journal(session_id)
        # The process may finish before the session commits the handoff Outcome.
        while True:
            events = await journal.snapshot(session_id)
            if identity in completed_commands(events):
                return
            if any(reference["command_id"] == identity for _, reference in background_commands(events)):
                break
            if any(isinstance(event.payload, CommandOutcomeReceived)
                   and event.payload.command_id == initiating_id for event in events):
                return
            await asyncio.sleep(.1)
        result = await self.manager.wait(session_id, identity)
        data = {key: value for key, value in result.items() if key != "backgrounded"}
        await self.host.command_finished(session_id, initiating_id, identity, data)

    async def close(self):
        self.closing = True
        for task in self.deliveries.values():
            task.cancel()
        results = await asyncio.gather(*self.deliveries.values(), return_exceptions=True)
        await self.manager.close()
        for result in results:
            if isinstance(result, Exception):
                raise result
