"""Shared virtual clock controller backed by ``konden.runtime.clock``."""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
import re

from konden.runtime.clock import write_sim_clock

_DURATION_PART = re.compile(r"(\d+)\s*([dhms])", re.IGNORECASE)
_UNITS = {
    "d": "days",
    "h": "hours",
    "m": "minutes",
    "s": "seconds",
}


def parse_duration(spec: str) -> timedelta:
    """Parse human-friendly durations such as ``'30s'``, ``'2h'``, ``'1h30m'``, ``'1d'``."""
    cleaned = spec.strip().lstrip("+")
    if not cleaned:
        raise ValueError("duration cannot be empty")
    pos = 0
    total = timedelta()
    for match in _DURATION_PART.finditer(cleaned):
        if match.start() != pos:
            raise ValueError(f"invalid duration syntax: {spec!r}")
        amount = int(match.group(1))
        unit = _UNITS[match.group(2).lower()]
        total += timedelta(**{unit: amount})
        pos = match.end()
    if pos != len(cleaned):
        raise ValueError(f"invalid duration syntax: {spec!r}")
    return total


def ensure_utc(value: datetime | str) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp must be timezone-aware: {value!r}")
    return parsed.astimezone(UTC)


class SimClock:
    """Single owner of the experiment's simulated UTC clock file."""

    def __init__(self, path: Path, initial: datetime | str) -> None:
        self.path = path.resolve()
        self._now = ensure_utc(initial)
        self._listeners: list[Callable[[datetime], None]] = []
        write_sim_clock(self.path, self._now)

    @property
    def now(self) -> datetime:
        return self._now

    def on_change(self, callback: Callable[[datetime], None]) -> None:
        self._listeners.append(callback)

    def _publish(self) -> datetime:
        write_sim_clock(self.path, self._now)
        for listener in self._listeners:
            listener(self._now)
        return self._now

    def set_time(self, target: datetime | str, *, allow_rewind: bool = False) -> datetime:
        next_time = ensure_utc(target)
        if not allow_rewind and next_time < self._now:
            raise ValueError(
                f"cannot move virtual clock backwards from {self._now.isoformat()} "
                f"to {next_time.isoformat()}"
            )
        self._now = next_time
        return self._publish()

    def set_time_silent(self, target: datetime | str) -> datetime:
        """Write the new clock file without notifying listeners yet."""
        next_time = ensure_utc(target)
        if next_time < self._now:
            raise ValueError(
                f"cannot move virtual clock backwards from {self._now.isoformat()} "
                f"to {next_time.isoformat()}"
            )
        self._now = next_time
        write_sim_clock(self.path, self._now)
        return self._now

    def advance_by(self, delta: timedelta | str) -> datetime:
        step = parse_duration(delta) if isinstance(delta, str) else delta
        if step < timedelta(0):
            raise ValueError("advance_by delta must be non-negative")
        return self.set_time(self._now + step)

    def advance_to(self, target: datetime | str) -> datetime:
        return self.set_time(target, allow_rewind=False)
