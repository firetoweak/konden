from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Protocol

# 终端控制序列与有害控制字符。命令输出是 untrusted external data：
# ANSI/OSC 可伪造界面、隐藏文本，进模型上下文前统一剥除。
_TERMINAL_CONTROL_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC：BEL 或 ST 终止
    r"|\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b[()][0-2]"  # 字符集选择
    r"|\x1b[@-Z\\-_]"  # 两字符转义
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"  # C0 控制字符（保留 \t \n \r）与 DEL
)


def strip_terminal_control(text: str) -> str:
    return _TERMINAL_CONTROL_RE.sub("", text)


@dataclass(frozen=True)
class CapturedOutput:
    content: str
    total_chars: int
    truncated: bool
    omitted_chars: int
    image_offsets: tuple[int, ...] = ()

    @classmethod
    def complete(cls, text: str) -> CapturedOutput:
        content = strip_terminal_control(text)
        return cls(content, len(content), False, 0)

    def to_dict(self) -> dict[str, object]:
        return {
            "content": self.content,
            "total_chars": self.total_chars,
            "truncated": self.truncated,
            "omitted_chars": self.omitted_chars,
            **({"image_offsets": list(self.image_offsets)} if self.image_offsets else {}),
        }


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None
    stdout: CapturedOutput
    stderr: CapturedOutput
    duration_ms: int
    timed_out: bool
    io_errors: tuple[str, ...] = ()
    interrupted: bool = False
    background: dict[str, object] | None = None
    images: tuple[dict, ...] = ()


class ShellNotFoundError(FileNotFoundError):
    def __init__(self, shell_name: str, executable: str) -> None:
        self.shell_name = shell_name
        self.executable = executable
        super().__init__(
            f"未找到 Shell 可执行程序: {shell_name} ({executable})"
        )


class CommandStartError(OSError):
    pass


class CommandExecutor(Protocol):
    async def run(
        self,
        command: str,
        cwd: Path,
        timeout_seconds: int | None,
        *,
        interrupt: asyncio.Event | None = None,
    ) -> CommandResult:
        ...


async def wait_process(
    proc: asyncio.subprocess.Process,
    timeout_seconds: float | None,
    interrupt: asyncio.Event | None,
) -> str:
    """等待进程退出、超时，或打断。进程已经退出时，已知结果优先于打断。"""

    exit_task = asyncio.create_task(proc.wait())
    interrupt_task = (
        asyncio.create_task(interrupt.wait()) if interrupt is not None else None
    )
    try:
        waiters = {exit_task}
        if interrupt_task is not None:
            waiters.add(interrupt_task)
        done, _pending = await asyncio.wait(
            waiters,
            timeout=timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
    except BaseException:
        cleanup = asyncio.create_task(_consume_waits(exit_task, interrupt_task))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
        raise
    if proc.returncode is not None or exit_task in done:
        await _consume_waits(exit_task, interrupt_task)
        return "exited"
    if interrupt_task is not None and interrupt_task in done:
        await _consume_waits(exit_task, interrupt_task)
        return "interrupted"
    await _consume_waits(exit_task, interrupt_task)
    return "timed_out"


async def _consume_waits(*tasks: asyncio.Task[object] | None) -> None:
    for task in tasks:
        if task is None:
            continue
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            continue
