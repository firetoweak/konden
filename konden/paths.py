from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

HOME_PATH_ENV = "KONDEN_HOME"


@dataclass(frozen=True, slots=True)
class KondenHome:
    """konden 自身的持久数据目录，不是 Agent 任务 Workspace。"""

    root: Path
    connection_file: Path | None = None
    model_config_file: Path | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", self.root.resolve())

    @classmethod
    def default(cls) -> KondenHome:
        if HOME_PATH_ENV in os.environ:
            return cls(Path(os.environ[HOME_PATH_ENV]))
        return cls(Path.home() / ".konden")

    @property
    def sessions_root(self) -> Path:
        return self.root / "sessions"

    @property
    def config_path(self) -> Path:
        return self.model_config_file or self.root / "config.json"

    @property
    def connections_path(self) -> Path:
        return self.connection_file or self.root / "connections.json"

    @property
    def mcp_root(self) -> Path:
        return self.root / "mcp"

    @property
    def skills_root(self) -> Path:
        return self.root / "skills"

    @property
    def clis_root(self) -> Path:
        return self.root / "clis"

    @property
    def personal_tools(self) -> Path:
        return self.root / "tools"

    @property
    def state_root(self) -> Path:
        return self.root / "state"

    @property
    def browser_profile_dir(self) -> Path:
        return self.root / "browser/profile"

    @property
    def runtime_sessions_root(self) -> Path:
        return self.root / "runtime_sessions"

    def initialize(self) -> None:
        self.sessions_root.mkdir(parents=True, exist_ok=True)
        self.mcp_root.mkdir(parents=True, exist_ok=True)
        self.skills_root.mkdir(parents=True, exist_ok=True)
        self.clis_root.mkdir(parents=True, exist_ok=True)
        self.personal_tools.mkdir(parents=True, exist_ok=True)
        self.state_root.mkdir(parents=True, exist_ok=True)


def runtime_data_root() -> Path:
    root = KondenHome.default().runtime_sessions_root
    root.mkdir(parents=True, exist_ok=True)
    return root
