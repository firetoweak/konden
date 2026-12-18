"""Trusted CLI registrations for line-delimited event streams."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import ExitStack, asynccontextmanager
from datetime import UTC, datetime
import errno
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from konden.cli.registry import CliRegistry
from konden.execution.owned_process import start_owned_process

from .types import ExternalEvent, SourceUnavailable

Name = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]
Key = Annotated[str, Field(min_length=1, max_length=100)]
MAX_LINE = 256 * 1024


class Stream(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: Key
    cli: Name
    args: list[Annotated[str, Field(pattern=r"^[^\x00]*$")]]
    kind: Key
    id_field: Key
    time_ms_field: Key
    fields: list[Key] = Field(max_length=16)
    content_field: Key
    require: dict[Key, Key] = {}

    def parse(self, name: str, line: bytes) -> ExternalEvent | None:
        try:
            record = json.loads(line.decode("utf-8"))
            if not isinstance(record, dict):
                raise ValueError
            if any(record.get(k) != v for k, v in self.require.items()):
                return None
            identity = record[self.id_field]
            timestamp = record[self.time_ms_field]
            content = record[self.content_field]
            if not isinstance(identity, str) or not identity.strip() or len(identity) > 256:
                raise ValueError
            if type(timestamp) not in (str, int) or not str(timestamp).isascii() or not str(timestamp).isdigit():
                raise ValueError
            millis = int(timestamp)
            if not 0 < millis < 253402300800000 or not isinstance(content, str):
                raise ValueError
            fields = {key: record[key] for key in self.fields if key in record}
            if any(not isinstance(v, str) or len(v) > 512 for v in fields.values()):
                raise ValueError
            # JSON escapes can encode isolated surrogates that SQLite cannot store.
            "".join([identity, content, *fields.values()]).encode("utf-8")
        except (KeyError, ValueError, RecursionError) as error:
            raise SourceUnavailable("protocol", f"{self.label} 事件格式无效，请检查登记的字段。", retry=False) from error
        key = f"stream:{name}"
        return ExternalEvent(name, key, f"{key}:{identity}", self.kind, datetime.fromtimestamp(millis / 1000, UTC),
                             fields, {"content": content[:6000], "truncated": len(content) > 6000})


FEISHU = Stream(
    label="飞书机器人收到的用户消息", cli="lark-cli",
    args=["event", "consume", "im.message.receive_v1", "--as", "bot"],
    kind="im.message.receive_v1", id_field="message_id", time_ms_field="create_time",
    fields=["message_id", "chat_id", "chat_type", "sender_id", "message_type"],
    content_field="content", require={"sender_type": "user"},
)


class Streams:
    def __init__(self, home: Path):
        self.clis = CliRegistry(home / "clis")
        self.root = home / "state" / "event_ingress_processes"
        path = home / "event-sources.json"
        custom = TypeAdapter(dict[Name, Stream]).validate_json(path.read_bytes()) if path.exists() else {}
        if custom.keys() & {"feishu", "mail", "github"}:
            raise ValueError("event-sources.json 不可覆盖内置来源。")
        self.sources = {"feishu": FEISHU, **custom}

    def validate(self, name: str, match: dict) -> None:
        source = self.sources.get(name)
        if source is None:
            raise ValueError("请先用 list_subscriptions 查看可订阅的来源。")
        if (not isinstance(match, dict) or set(match) - set(source.fields)
                or any(not isinstance(v, str) or not 0 < len(v) <= 512 for v in match.values())):
            raise ValueError(f"请用 match 提供要精确匹配的字符串字段，可选字段：{source.fields}")

    async def command(self, name: str) -> list[str]:
        source = self.sources.get(name)
        if source is None:
            raise SourceUnavailable("not_installed", "事件来源已移除，请检查本机登记。", retry=False)
        record = await self.clis.get(source.cli)
        path = Path(record.resolved_path) if record and record.resolved_path else None
        if not path or not path.is_absolute() or not path.is_file():
            raise SourceUnavailable("not_installed", f"请先安装并登记 {source.cli}。", retry=False)
        return [str(path), *source.args]

    async def readiness(self, name: str) -> dict:
        source = self.sources.get(name)
        info = {"source": name, "label": source.label if source else name,
                "match_fields": source.fields if source else []}
        try:
            await self.command(name)
        except SourceUnavailable as error:
            return dict(info, ready=False, status=error.kind, message=str(error))
        return dict(info, ready=True, status="installed", message=None)

    async def events(self, name: str) -> AsyncIterator[ExternalEvent]:
        command = await self.command(name)
        source = self.sources[name]
        self.root.mkdir(parents=True, exist_ok=True)
        async with _stdout(command, self.root) as (reader, running):
            pending = bytearray()
            while True:
                chunk = reader.read(65536)
                if chunk is None:
                    if await asyncio.to_thread(running.poll, leader_only=True) is None:
                        await asyncio.sleep(.1)
                        continue
                    chunk = reader.read(65536)
                if chunk:
                    pending.extend(chunk)
                lines = pending.split(b"\n")
                pending = lines.pop() if chunk else bytearray()
                if len(pending) > MAX_LINE or any(len(line) > MAX_LINE for line in lines):
                    raise SourceUnavailable("protocol", f"{source.label} 单条事件过长。", retry=False)
                for line in lines:
                    if line.strip() and (event := source.parse(name, line)) is not None:
                        yield event
                if not chunk:
                    raise SourceUnavailable("connection", f"{source.label} 监听已断开，请检查授权，稍后自动重连。", retry=True)
                await asyncio.sleep(0)


@asynccontextmanager
async def _stdout(command: list[str], root: Path):
    # A pipe keeps raw messages and CLI diagnostics out of persistent logs.
    with TemporaryDirectory(dir=root) as tmp, ExitStack() as stack:
        read_fd, write_fd = os.pipe()
        reader = stack.enter_context(os.fdopen(read_fd, "rb", buffering=0))
        writer = stack.enter_context(os.fdopen(write_fd, "wb"))
        os.set_blocking(read_fd, False)
        # Some listeners use stdin EOF to detect the loss of their parent.
        control, keep_alive = os.pipe()
        stdin = stack.enter_context(os.fdopen(control, "rb"))
        stack.enter_context(os.fdopen(keep_alive, "wb"))
        stderr = stack.enter_context(Path(os.devnull).open("wb"))
        spawn = asyncio.create_task(asyncio.to_thread(
            start_owned_process, command, Path(tmp), dict(os.environ), Path(tmp), stdio=[stdin, writer, stderr],
        ))
        running = None
        try:
            try:
                running = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                running = await spawn
                raise
            except OSError as error:
                if error.errno not in {errno.ENOENT, errno.EACCES, errno.ENOEXEC} and getattr(error, "winerror", None) != 193:
                    raise
                raise SourceUnavailable("not_installed", "无法启动已登记的监听程序。", retry=False) from error
            writer.close()
            yield reader, running
        finally:
            if running is not None:
                cleanup = asyncio.create_task(asyncio.to_thread(running.close))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise
