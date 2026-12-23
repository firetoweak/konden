"""Bidirectional ACP over a round-owned process's stdio."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import json
import os
from pathlib import Path
import threading

from pydantic import ValidationError

from konden.execution.owned_process import start_owned_process
from konden.external_execution.protocol import (
    AcpDisconnected,
    AcpProtocolError,
    AcpRequestError,
    InitializeResult,
    PermissionRequest,
    RpcError,
    SessionUpdate,
)
from konden.external_execution.registry import ExternalAgent, resolve_executable

MAX_PACKET_BYTES = 4 * 1024 * 1024
PermissionHandler = Callable[[int | str, PermissionRequest], Awaitable[dict]]
UpdateHandler = Callable[[SessionUpdate], Awaitable[None]]


class AcpConnection:
    def __init__(self, on_update: UpdateHandler, on_permission: PermissionHandler):
        self.on_update, self.on_permission = on_update, on_permission
        self.pending: dict[int, asyncio.Future] = {}
        self.permissions: set[asyncio.Task] = set()
        self.serial = 0
        self.write_lock = asyncio.Lock()
        self.stderr = b""
        self.running = None
        self.streams = []
        self.closed = False
        self.permission_failure = None
        self.close_task = None
        self.process_lock = threading.Lock()

    async def start(self, agent: ExternalAgent, cwd: Path, environment: Mapping[str, str], log_dir: Path) -> InitializeResult:
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = log_dir
        environment = {
            key: value for key, value in environment.items()
            if not key.upper().startswith("ANTIGRAVITY_")
        }
        environment.update(agent.env)
        argv = [resolve_executable(agent.command, environment.get("PATH")) or agent.command[0], *agent.command[1:]]
        children = []
        for index in range(3):
            read_fd, write_fd = os.pipe()
            reader, writer = os.fdopen(read_fd, "rb"), os.fdopen(write_fd, "wb")
            children.append(reader if index == 0 else writer)
            self.streams.append(writer if index == 0 else reader)
        try:
            spawning = asyncio.create_task(asyncio.to_thread(start_owned_process, argv, cwd, environment, log_dir, stdio=children))
            try:
                self.running = await asyncio.shield(spawning)
            except asyncio.CancelledError:
                self.running = await spawning
                await self.close()
                raise
        finally:
            for stream in children:
                stream.close()
        self.reader = asyncio.create_task(self._receive(), name="acp-receive")
        self.errors = asyncio.create_task(self._stderr(), name="acp-stderr")
        self.monitor = asyncio.create_task(self._monitor(), name="acp-process")
        self.permission_failure = asyncio.get_running_loop().create_future()
        result = await self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "konden", "version": "1"}})
        return parse(InitializeResult, result)

    async def _stderr(self):
        with (self.log_dir / "stderr.log").open("ab") as log:
            while chunk := await asyncio.to_thread(self.streams[2].read1, 8192):
                self.stderr = (self.stderr + chunk)[-16384:]
                log.write(chunk)
                log.flush()

    async def _monitor(self):
        while not self.closed:
            if await asyncio.to_thread(self._poll) is not None:
                return
            await asyncio.sleep(.05)

    def _poll(self):
        with self.process_lock:
            if self.closed:
                return 0
            return self.running.poll(leader_only=True)

    def _close_process(self):
        with self.process_lock:
            self.running.close()

    async def _send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode()
        async with self.write_lock:
            if self.closed:
                raise AcpDisconnected("外部 Agent 的连接已关闭。")
            try:
                await asyncio.to_thread(self._write, data)
            except (BrokenPipeError, ConnectionResetError) as error:
                raise AcpDisconnected("外部 Agent 的连接已结束。") from error

    def _write(self, data):
        self.streams[0].write(data)
        self.streams[0].flush()

    async def notify(self, method: str, params: dict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def call(self, method: str, params: dict) -> object:
        self.serial += 1
        identity = self.serial
        future = asyncio.get_running_loop().create_future()
        self.pending[identity] = future
        try:
            await self._send({"jsonrpc": "2.0", "id": identity, "method": method, "params": params})
            done, _ = await asyncio.wait((future, self.reader, self.monitor, self.permission_failure), return_when=asyncio.FIRST_COMPLETED)
            if self.permission_failure in done:
                raise self.permission_failure.result()
            if future in done:
                response = future.result()
                if "error" in response:
                    raise AcpRequestError(parse(RpcError, response["error"]))
                return response["result"]
            if self.closed:
                raise AcpDisconnected("外部 Agent 的连接已关闭。")
            if self.reader in done:
                await self.reader
            if self.monitor in done:
                await self.monitor
            raise AcpDisconnected("外部 Agent 进程已退出。" + self.stderr.decode("utf-8", errors="replace"))
        finally:
            self.pending.pop(identity, None)

    async def _permission(self, identity: int | str, request: PermissionRequest):
        result = await self.on_permission(identity, request)
        await self._send({"jsonrpc": "2.0", "id": identity, "result": result})

    def _permission_finished(self, task):
        if not task.cancelled() and (error := task.exception()) is not None and not self.permission_failure.done():
            self.permission_failure.set_result(error)

    async def _receive(self):
        while line := await asyncio.to_thread(self.streams[1].readline, MAX_PACKET_BYTES + 1):
            if len(line) > MAX_PACKET_BYTES:
                raise AcpProtocolError("外部 Agent 返回的协议消息过大。")
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise AcpProtocolError("外部 Agent 返回了无效的 JSON。") from error
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise AcpProtocolError("外部 Agent 返回了无效的 JSON-RPC 消息。")
            if "method" not in message:
                if ("result" in message) == ("error" in message):
                    raise AcpProtocolError("外部 Agent 的响应缺少结果或错误。")
                if type(message.get("id")) not in (int, str):
                    raise AcpProtocolError("外部 Agent 的响应标识无效。")
                future = self.pending.get(message["id"])
                if future is not None and not future.done():
                    future.set_result(message)
            elif message["method"] == "session/update":
                await self.on_update(parse(SessionUpdate, message.get("params")))
            elif message["method"] == "session/request_permission":
                identity = message.get("id")
                if type(identity) not in (int, str):
                    raise AcpProtocolError("外部 Agent 的请求标识无效。")
                task = asyncio.create_task(self._permission(identity, parse(PermissionRequest, message.get("params"))))
                self.permissions.add(task)
                task.add_done_callback(self._permission_finished)
            elif "id" in message:
                await self._send({"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": -32601, "message": "Client method is not supported"}})
        raise AcpDisconnected("外部 Agent 的输出已关闭。")

    async def close(self):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close())
        await asyncio.shield(self.close_task)

    async def _close(self):
        self.closed = True
        if self.running is not None:
            await asyncio.to_thread(self._close_process)
        if hasattr(self, "errors"):
            await self.errors
        async with self.write_lock:
            for stream in self.streams:
                stream.close()
        tasks = [getattr(self, name) for name in ("reader", "errors", "monitor") if hasattr(self, name)]
        tasks.extend(self.permissions)
        for task in tasks:
            if not task.done():
                task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, AcpDisconnected, AcpProtocolError):
                continue


def parse(model, value):
    try:
        return model.model_validate(value)
    except ValidationError as error:
        raise AcpProtocolError(f"外部 Agent 返回的 {model.__name__} 数据无效：{error}") from error
