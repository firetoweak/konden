"""Resolve Session working directories from committed directory bindings."""

from __future__ import annotations

from pathlib import Path

from konden.filesystem.workspace import EnvironmentInputError, FileAccess
from konden.runtime import DomainFactCommitted, Event

SESSION_WORKSPACE_FACT = "session.workspace"
SESSION_DIRECTORY_FACT = "session.directory"


def delegation_directory(files: FileAccess, cwd: str) -> Path | dict:
    try:
        directory = files.resolver.resolve(cwd, access="write").native_path
    except EnvironmentInputError as error:
        return {"ok": False, "code": error.code, "error": str(error)}
    if not directory.exists():
        return {"ok": False, "code": "CWD_NOT_FOUND", "error": f"工作目录不存在: {cwd}"}
    if not directory.is_dir():
        return {"ok": False, "code": "CWD_NOT_A_DIRECTORY", "error": f"工作目录不是目录: {cwd}"}
    return directory


def directory_binding(directory: Path) -> DomainFactCommitted:
    return DomainFactCommitted(SESSION_DIRECTORY_FACT, {"directory": str(directory.resolve())}, requests_decision=False)


def bound_directory(events: tuple[Event, ...]) -> Path | None:
    for event in events:
        payload = event.payload
        if isinstance(payload, DomainFactCommitted) and payload.fact_type == SESSION_DIRECTORY_FACT:
            if set(payload.data) != {"directory"} or payload.requests_decision:
                raise ValueError("invalid session directory fact")
            value = payload.data["directory"]
            if type(value) is not str or not Path(value).is_absolute():
                raise ValueError("session directory must be an absolute path")
            return Path(value)
    return None


class UnboundSessionError(ValueError):
    """A running Session has no working directory."""

    code = "unbound_session"

    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"会话没有工作目录归属：{session_id}")
