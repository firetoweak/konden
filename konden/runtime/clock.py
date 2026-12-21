"""Process-wide business wall clock.

Production reads ``datetime.now(UTC)`` directly. When ``KONDEN_SIM_CLOCK_FILE``
is configured by a simulation harness, Host, spawned Workers, and external mock
servers all read the same UTC timestamp from that file without changing
infrastructure timers (monotonic timeouts, locks, or DB leases).
"""
from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time

SIM_CLOCK_FILE_ENV = "KONDEN_SIM_CLOCK_FILE"
_WIN_RETRY_ATTEMPTS = 10
_WIN_RETRY_DELAY_SECONDS = 0.005


def _read_clock_text(path: Path) -> str:
    for attempt in range(_WIN_RETRY_ATTEMPTS):
        try:
            return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == _WIN_RETRY_ATTEMPTS - 1:
                raise
            time.sleep(_WIN_RETRY_DELAY_SECONDS)
    raise AssertionError("unreachable")


def sim_utc_now() -> datetime | None:
    """Return the shared simulated UTC timestamp when configured, else ``None``."""
    raw_path = os.environ.get(SIM_CLOCK_FILE_ENV)
    if not raw_path:
        return None
    text = _read_clock_text(Path(raw_path)).strip()
    if not text:
        raise ValueError(f"{SIM_CLOCK_FILE_ENV} 文件为空：{raw_path}")
    current = datetime.fromisoformat(text)
    if current.tzinfo is None:
        raise ValueError(f"{SIM_CLOCK_FILE_ENV} 必须包含带时区的 ISO 时间：{text!r}")
    return current.astimezone(UTC)


def utc_now() -> datetime:
    """Return the current business wall-clock time in UTC."""
    simulated = sim_utc_now()
    return datetime.now(UTC) if simulated is None else simulated


def local_now() -> datetime:
    """Return the current business wall-clock time in the local timezone."""
    return utc_now().astimezone()


def write_sim_clock(path: Path, now: datetime) -> None:
    """Atomically publish a simulated UTC timestamp for all processes to read."""
    if now.tzinfo is None:
        raise ValueError("simulated clock timestamp must be timezone-aware")
    utc_value = now.astimezone(UTC)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(utc_value.isoformat())
            handle.write("\n")
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(_WIN_RETRY_ATTEMPTS):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == _WIN_RETRY_ATTEMPTS - 1:
                    raise
                time.sleep(_WIN_RETRY_DELAY_SECONDS)
    finally:
        temporary.unlink(missing_ok=True)
