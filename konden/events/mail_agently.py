"""Agently's installed, locally authorized mailbox as a source of mail events."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import time

from konden.execution.owned_process import start_owned_process

from .types import ExternalEvent, SourceUnavailable

SOURCE_KEY = "mail:agently"
BODY_LIMIT = 6000
INSTALL_TEXT = "请先安装 Agently CLI：npm install -g @tencent-qqmail/agently-cli，再运行 agently-cli auth login 完成邮箱授权。"
AUTHORIZE_TEXT = "Agently 邮箱尚未授权或授权已失效，请在本机运行 agently-cli auth login。"


def _exit_error(code: int) -> SourceUnavailable:
    if code == 3:
        return SourceUnavailable("unauthorized", "Agently 邮箱授权已失效，请重新运行 agently-cli auth login。", retry=False)
    if code == 7:
        return SourceUnavailable("rate_limited", "Agently 邮箱请求过于频繁，稍后自动重连。", retry=True)
    if code in {0, 1, 4}:
        return SourceUnavailable("connection", "Agently 邮箱连接中断，稍后自动重连。", retry=True)
    return SourceUnavailable("cli_error", f"Agently 邮箱命令未成功（退出码 {code}），请检查本机 CLI。", retry=False)


def _json(value: str) -> dict:
    try:
        data = json.loads(value)
    except json.JSONDecodeError as error:
        raise SourceUnavailable("protocol", "Agently 返回了无法识别的数据，请检查本机 CLI 版本。", retry=False) from error
    if not isinstance(data, dict):
        raise SourceUnavailable("protocol", "Agently 返回的资料格式不正确。", retry=False)
    return data


def _data(value: dict) -> dict:
    if value.get("ok") is not True or not isinstance(value.get("data"), dict):
        raise SourceUnavailable("protocol", "Agently 未返回预期的邮箱资料。", retry=False)
    return value["data"]


async def _close_process(running) -> None:
    cleanup = asyncio.create_task(asyncio.to_thread(running.close))
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await cleanup
        raise


def message_event(message: dict) -> ExternalEvent | None:
    """Validate the external record and expose only bounded mail information."""
    if not isinstance(message, dict):
        raise SourceUnavailable("protocol", "Agently 邮件缺少收件箱标识。", retry=False)
    folder = message.get("dir")
    if isinstance(folder, dict):
        folder = folder.get("dir_name")
    if not isinstance(folder, str):
        raise SourceUnavailable("protocol", "Agently 邮件缺少收件箱标识。", retry=False)
    if folder.lower() != "inbox":
        return None
    identity, created = message.get("message_id"), message.get("created_at")
    sender = message.get("from")
    if (not isinstance(identity, str) or re.fullmatch(r"msg_[A-Za-z0-9_-]+", identity) is None
            or not isinstance(created, str) or not isinstance(sender, dict)
            or not isinstance(sender.get("email"), str)):
        raise SourceUnavailable("protocol", "Agently 邮件缺少有效的邮件标识、时间或发件人。", retry=False)
    try:
        occurred = datetime.fromisoformat(created)
    except ValueError as error:
        raise SourceUnavailable("protocol", "Agently 邮件的时间格式不正确。", retry=False) from error
    if occurred.tzinfo is None:
        raise SourceUnavailable("protocol", "Agently 邮件的时间缺少时区。", retry=False)
    body, subject = message.get("body", ""), message.get("subject", "")
    if not isinstance(body, str) or not isinstance(subject, str):
        raise SourceUnavailable("protocol", "Agently 邮件的主题或正文格式不正确。", retry=False)
    return ExternalEvent(
        source="mail", source_key=SOURCE_KEY, event_id=f"{SOURCE_KEY}:{identity}", kind="mail_received",
        occurred_at=occurred.astimezone(UTC),
        fields={"sender": sender["email"][:320], "subject": subject[:500], "message_id": identity},
        payload={"body": body[:BODY_LIMIT], "body_truncated": len(body) > BODY_LIMIT,
                 "read_more": f"agently-cli message +read --id {identity}"},
    )


class AgentlyMail:
    def __init__(self, state_root: Path):
        self.process_root = state_root / "event_ingress_processes"
        self.process_root.mkdir(parents=True, exist_ok=True)
        self._ready_lock = asyncio.Lock()
        self._ready: dict | None = None
        self._ready_at = 0.0

    @staticmethod
    def _command() -> list[str]:
        command = shutil.which("agently-cli")
        if command is None:
            raise SourceUnavailable("not_installed", INSTALL_TEXT, retry=False)
        path = Path(command)
        if os.name == "nt" and path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
            # npm's Windows shim is not a Win32 executable. Run its JS entry directly.
            script = path.parent / "node_modules" / "@tencent-qqmail" / "agently-cli" / "scripts" / "run.js"
            node = shutil.which("node")
            if node is None or not script.is_file():
                raise SourceUnavailable("not_installed", INSTALL_TEXT, retry=False)
            return [node, str(script)]
        return [command]

    @asynccontextmanager
    async def _process(self, arguments):
        with TemporaryDirectory(prefix="agently-", dir=self.process_root) as temporary:
            directory = Path(temporary)
            spawn = asyncio.create_task(asyncio.to_thread(
                start_owned_process, [*self._command(), *arguments], Path.cwd(), dict(os.environ), directory,
            ))
            try:
                running = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                running = await spawn
                await _close_process(running)
                raise
            except FileNotFoundError as error:
                raise SourceUnavailable("not_installed", INSTALL_TEXT, retry=False) from error
            try:
                yield running, directory
            except BaseException as run_error:
                try:
                    await _close_process(running)
                except BaseException as close_error:
                    if close_error is not run_error:
                        raise BaseExceptionGroup("Agently 运行失败且清理失败", [run_error, close_error]) from None
                    raise
                raise
            else:
                await _close_process(running)

    async def _run(self, *arguments: str) -> dict:
        async with self._process(arguments) as (running, directory):
            try:
                async with asyncio.timeout(25):
                    while (code := await asyncio.to_thread(running.poll, leader_only=True)) is None:
                        await asyncio.sleep(.05)
            except TimeoutError as error:
                raise SourceUnavailable("connection", "Agently 邮箱响应超时，稍后自动重连。", retry=True) from error
            if code != 0:
                self._ready = None
                raise _exit_error(code)
            return _json((directory / "stdout.bin").read_text(encoding="utf-8"))

    async def readiness(self, *, refresh: bool = False) -> dict:
        async with self._ready_lock:
            try:
                status = _data(await self._run("auth", "status"))
                if status.get("logged_in") is not True:
                    self._ready = None
                    return self._availability(False, "unauthorized", AUTHORIZE_TEXT)
                if not refresh and self._ready is not None and time.monotonic() - self._ready_at < 60:
                    return dict(self._ready)
                account = _data(await self._run("+me"))
                aliases = account.get("aliases")
                if (not isinstance(aliases, list) or not aliases
                        or any(not isinstance(alias, dict) or not isinstance(alias.get("email"), str) for alias in aliases)):
                    raise SourceUnavailable("protocol", "Agently 未返回已授权的邮箱地址，请重新运行 agently-cli auth login。", retry=False)
                primary = next((alias for alias in aliases if alias.get("is_primary") is True), aliases[0])
                self._ready = self._availability(True, "ready", None, address=primary["email"])
                self._ready_at = time.monotonic()
                return dict(self._ready)
            except SourceUnavailable as error:
                return self._availability(False, error.kind if error.kind in {"unauthorized", "not_installed"} else "error", str(error))

    @staticmethod
    def _availability(ready: bool, status: str, message: str | None, *, address: str | None = None) -> dict:
        return {"source": "mail", "label": "邮箱 · Agently", "ready": ready, "address": address,
                "status": status, "message": message}

    async def catch_up(self, cursor: dict) -> AsyncIterator[ExternalEvent]:
        after = (datetime.fromisoformat(cursor["last_created_at"]) - timedelta(seconds=60)).isoformat()
        messages, page, visited = [], None, set()
        while True:
            arguments = ["message", "+list", "--dir", "inbox", "--after", after, "--limit", "50"]
            if page is not None:
                arguments.extend(["--cursor", page])
            result = _data(await self._run(*arguments))
            items, pagination = result.get("data"), result.get("pagination")
            if not isinstance(items, list) or not isinstance(pagination, dict):
                raise SourceUnavailable("protocol", "Agently 未返回预期的邮件列表。", retry=False)
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("message_id"), str) or not isinstance(item.get("created_at"), str):
                    raise SourceUnavailable("protocol", "Agently 邮件列表包含无效的邮件标识或时间。", retry=False)
                if f"{SOURCE_KEY}:{item['message_id']}" in cursor["message_ids"]:
                    continue
                event = message_event({**item, "dir": "inbox", "body": item.get("snippet", "")})
                event.payload["body_truncated"] = True
                messages.append(event)
            if pagination.get("has_more") is not True:
                break
            following = pagination.get("next_cursor")
            if not isinstance(following, str) or not following or following in visited:
                raise SourceUnavailable("protocol", "Agently 邮件列表未返回下一页标识。", retry=False)
            visited.add(following)
            page = following
        for event in sorted(messages, key=lambda event: (event.occurred_at, event.event_id)):
            yield event

    async def events(self, cursor: dict, *, catch_up: bool = True) -> AsyncIterator[ExternalEvent]:
        if catch_up:
            async for event in self.catch_up(cursor):
                yield event
        async with self._process(("message", "+watch", "--msg-format", "full")) as (running, directory):
            with (directory / "stdout.bin").open("rb") as output:
                partial = b""
                while True:
                    partial += output.read()
                    lines = partial.split(b"\n")
                    partial = lines.pop()
                    for line in lines:
                        if line.strip():
                            event = self._watch_record(line)
                            if event is not None:
                                yield event
                    code = await asyncio.to_thread(running.poll, leader_only=True)
                    if code is not None:
                        # Drain bytes written just before exit before interpreting its status.
                        partial += output.read()
                        for line in partial.splitlines():
                            if line.strip():
                                event = self._watch_record(line)
                                if event is not None:
                                    yield event
                        self._ready = None
                        raise _exit_error(code)
                    await asyncio.sleep(.1)

    @staticmethod
    def _watch_record(line: bytes) -> ExternalEvent | None:
        try:
            record = _json(line.decode("utf-8"))
        except UnicodeDecodeError as error:
            raise SourceUnavailable("protocol", "Agently 邮件通知不是有效的 UTF-8 资料。", retry=False) from error
        if "fetch_error" in record:
            # Reconnect with catch-up instead of advancing past mail whose details were not fetched.
            raise SourceUnavailable("fetch_error", "Agently 暂时无法读取一封新邮件，将重连补收。", retry=True)
        return message_event(record.get("message"))
