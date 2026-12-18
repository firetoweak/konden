"""Generic supervised external CLI adapter protocol (JSONL over stdio).

External adapters (Feishu, CRM, calendar, webhooks) run as independent child
processes managed by Konden only while matching subscriptions are active.
Protocol messages (one JSON object per line):
- Adapter -> Host (stdout):
    {"type": "ready", "source": "...", "filter_fields": [...]}
    {"type": "event", "event": { ...ExternalEvent... }}
    {"type": "status", "state": "ok|unauthorized|rate_limited|error", "message": "...", "retry_after": 30}
- Host -> Adapter (stdin):
    {"type": "ack", "event_id": "..."}
    {"type": "shutdown"}
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import signal

from konden.execution.local.windows_job import WindowsJob

from .types import (
    BUILTIN_SOURCES,
    ExternalEvent,
    SourceUnavailable,
    parse_external_event,
)

ADAPTERS_FILENAME = "event_adapters.json"
MAX_STDERR_TAIL_BYTES = 4096
MAX_JSONL_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class AdapterSpec:
    source: str
    command: tuple[str, ...]
    label: str
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    filter_fields: tuple[str, ...] = ()


def load_adapter_specs(state_root: Path) -> dict[str, AdapterSpec]:
    """Load configured external CLI adapters from state_root/event_adapters.json."""
    path = state_root / ADAPTERS_FILENAME
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("event_adapters.json must be a JSON object")
    items = raw.get("adapters", raw)
    if not isinstance(items, dict):
        raise ValueError("event_adapters.json adapters must be an object")
    specs: dict[str, AdapterSpec] = {}
    for source, entry in items.items():
        if type(source) is not str or not source.strip():
            raise ValueError("adapter source name must be non-empty str")
        if not isinstance(entry, dict):
            raise ValueError(f"adapter entry for {source} must be an object")
        command = entry.get("command")
        if not isinstance(command, list) or not command or any(type(part) is not str or not part for part in command):
            raise ValueError(f"adapter {source} command must be a non-empty list of strings")
        label = entry.get("label", source)
        if type(label) is not str or not label.strip():
            raise ValueError(f"adapter {source} label must be non-empty str")
        env = entry.get("env", {})
        if not isinstance(env, dict) or any(type(k) is not str or type(v) is not str for k, v in env.items()):
            raise ValueError(f"adapter {source} env must be string mapping")
        cwd = entry.get("cwd")
        if cwd is not None and (type(cwd) is not str or not cwd.strip()):
            raise ValueError(f"adapter {source} cwd must be str or null")
        fields = entry.get("filter_fields", [])
        if not isinstance(fields, list) or any(type(f) is not str or not f for f in fields):
            raise ValueError(f"adapter {source} filter_fields must be a list of strings")
        normalized = source.strip().lower()
        if normalized in BUILTIN_SOURCES:
            raise ValueError(f"adapter source {normalized} is reserved for built-in sources")
        specs[normalized] = AdapterSpec(
            source=normalized,
            command=tuple(command),
            label=label.strip(),
            env=dict(env),
            cwd=cwd,
            filter_fields=tuple(fields),
        )
    return specs


def _resolve_executable(command: tuple[str, ...]) -> str | None:
    head = command[0]
    candidate = Path(head)
    if candidate.is_file():
        return str(candidate)
    return shutil.which(head)


async def _terminate_process(process: asyncio.subprocess.Process, job: WindowsJob | None) -> None:
    if process.returncode is None:
        if process.stdin is not None and not process.stdin.is_closing():
            with suppress(OSError, BrokenPipeError, ConnectionResetError):
                process.stdin.write(b'{"type":"shutdown"}\n')
                await process.stdin.drain()
                process.stdin.close()
        with suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=2.0)
    if process.returncode is None:
        if os.name != "nt":
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGTERM)
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=2.0)
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), timeout=2.0)
    if job is not None:
        with suppress(OSError):
            job.close()


class ManagedCliAdapter:
    """Supervise one external JSONL CLI adapter process."""

    def __init__(self, spec: AdapterSpec) -> None:
        self.spec = spec
        self.filter_fields: tuple[str, ...] = spec.filter_fields

    async def readiness(self, *, refresh: bool = False) -> dict[str, object]:
        executable = _resolve_executable(self.spec.command)
        if executable is None:
            return {
                "source": self.spec.source,
                "label": self.spec.label,
                "ready": False,
                "status": "not_installed",
                "message": f"找不到外部适配器命令：{self.spec.command[0]}",
            }
        return {
            "source": self.spec.source,
            "label": self.spec.label,
            "ready": True,
            "status": "ready",
            "message": None,
            "filter_fields": list(self.filter_fields),
        }

    async def stream(
        self,
        on_event: Callable[[ExternalEvent], Awaitable[None]],
        on_status: Callable[[str, str | None], None] | None = None,
    ) -> None:
        executable = _resolve_executable(self.spec.command)
        if executable is None:
            raise SourceUnavailable(
                "not_installed",
                f"找不到外部适配器命令：{self.spec.command[0]}",
                retry=False,
            )
        env = {**os.environ, **self.spec.env}
        kwargs: dict[str, object] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "limit": MAX_JSONL_BYTES,
            "stderr": asyncio.subprocess.PIPE,
            "env": env,
            "cwd": self.spec.cwd,
        }
        if os.name != "nt":
            kwargs["start_new_session"] = True
        process = await asyncio.create_subprocess_exec(executable, *self.spec.command[1:], **kwargs)
        job = WindowsJob.create() if os.name == "nt" else None
        if job is not None and process.pid is not None:
            with suppress(OSError):
                job.assign(process.pid)
        stderr_chunks: deque[bytes] = deque()
        stderr_size = 0

        async def drain_stderr() -> None:
            nonlocal stderr_size
            if process.stderr is None:
                return
            while True:
                chunk = await process.stderr.read(1024)
                if not chunk:
                    return
                stderr_chunks.append(chunk)
                stderr_size += len(chunk)
                while stderr_size > MAX_STDERR_TAIL_BYTES and stderr_chunks:
                    dropped = stderr_chunks.popleft()
                    stderr_size -= len(dropped)

        stderr_task = asyncio.create_task(drain_stderr())
        try:
            assert process.stdout is not None and process.stdin is not None
            while True:
                try:
                    raw_line = await process.stdout.readuntil(b"\n")
                except asyncio.IncompleteReadError as error:
                    raw_line = error.partial
                except asyncio.LimitOverrunError as error:
                    raise SourceUnavailable(
                        "protocol", f"外部适配器 {self.spec.source} 单行超过 {MAX_JSONL_BYTES} 字节。", retry=False,
                    ) from error
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except json.JSONDecodeError as error:
                    raise SourceUnavailable(
                        "protocol",
                        f"外部适配器 {self.spec.source} 输出了无效 JSON。",
                        retry=False,
                    ) from error
                if not isinstance(message, dict) or type(message.get("type")) is not str:
                    raise SourceUnavailable(
                        "protocol",
                        f"外部适配器 {self.spec.source} 消息缺少 type 字段。",
                        retry=False,
                    )
                msg_type = message["type"]
                if msg_type == "ready":
                    fields = message.get("filter_fields")
                    if isinstance(fields, list) and all(type(f) is str and f for f in fields):
                        self.filter_fields = tuple(fields)
                    if on_status is not None:
                        on_status("ok", None)
                elif msg_type == "event":
                    try:
                        event = parse_external_event(message.get("event"))
                    except ValueError as error:
                        raise SourceUnavailable("protocol", str(error), retry=False) from error
                    if event.source != self.spec.source:
                        raise SourceUnavailable(
                            "protocol",
                            f"适配器 {self.spec.source} 上报了不匹配的来源 {event.source}。",
                            retry=False,
                        )
                    await on_event(event)
                    ack = json.dumps({"type": "ack", "event_id": event.event_id}, ensure_ascii=False) + "\n"
                    process.stdin.write(ack.encode("utf-8"))
                    await process.stdin.drain()
                elif msg_type == "status":
                    state = message.get("state")
                    detail = message.get("message")
                    retry_after = message.get("retry_after")
                    if state == "ok":
                        if on_status is not None:
                            on_status("ok", None)
                    elif state == "unauthorized":
                        raise SourceUnavailable(
                            "unauthorized",
                            str(detail or f"{self.spec.label} 授权已失效，请重新登录。"),
                            retry=False,
                        )
                    elif state == "rate_limited":
                        raise SourceUnavailable(
                            "rate_limited",
                            str(detail or f"{self.spec.label} 触发限流，稍后重试。"),
                            retry=True,
                            retry_after=float(retry_after) if isinstance(retry_after, (int, float)) else None,
                        )
                    else:
                        raise SourceUnavailable(
                            "connection",
                            str(detail or f"{self.spec.label} 连接异常，稍后重连。"),
                            retry=True,
                            retry_after=float(retry_after) if isinstance(retry_after, (int, float)) else None,
                        )
                else:
                    raise SourceUnavailable(
                        "protocol",
                        f"外部适配器 {self.spec.source} 发出了未知消息类型：{msg_type}",
                        retry=False,
                    )
            code = await process.wait()
            with suppress(asyncio.CancelledError):
                await stderr_task
            stderr_text = b"".join(stderr_chunks)[-MAX_STDERR_TAIL_BYTES:].decode("utf-8", errors="replace").strip()
            detail = f"{self.spec.label} 适配器已退出（退出码 {code}）"
            if stderr_text:
                detail += f"：{stderr_text[:240]}"
            raise SourceUnavailable("connection", detail, retry=True)
        finally:
            await _terminate_process(process, job)
            if not stderr_task.done():
                stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)
