"""Human-owned ACP launch settings; execution never installs an agent."""
from __future__ import annotations

import os
from pathlib import Path

from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field, field_validator

from konden.config import write_json

ROOT = Path(__file__).resolve().parents[2]
CODEX_ENTRY = ROOT / "scripts/external_agents/node_modules/@agentclientprotocol/codex-acp/dist/index.js"


class ExternalAgent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=80)
    command: list[str] = Field(min_length=1, max_length=40)
    mode: str = Field(default="workspace-write", min_length=1, max_length=100)
    enabled: bool = True

    @field_validator("name", "command")
    @classmethod
    def nonblank(cls, value):
        values = value if isinstance(value, list) else [value]
        if any(not item.strip() or "\x00" in item for item in values):
            raise ValueError("名称和启动参数不能为空白或含空字符")
        return value


class ExternalAgents(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    agents: list[ExternalAgent]

    @field_validator("agents")
    @classmethod
    def unique_ids(cls, agents):
        if len({agent.id for agent in agents}) != len(agents):
            raise ValueError("外部 Agent 标识不能重复")
        return agents


class ExternalAgentNotFound(ValueError):
    pass


def default_codex() -> ExternalAgent:
    runtime = ROOT / ".tools/runtime" / ("node/node.exe" if os.name == "nt" else "node/bin/node")
    return ExternalAgent(id="codex", name="Codex", command=[str(runtime) if runtime.is_file() else "node",
        "--import", (ROOT / "scripts/external_agents/codex-environment.mjs").as_uri(), str(CODEX_ENTRY)])


class ExternalAgentRegistry:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> ExternalAgents:
        if not self.path.exists():
            return ExternalAgents(agents=[default_codex()] if CODEX_ENTRY.is_file() else [])
        return ExternalAgents.model_validate_json(self.path.read_text(encoding="utf-8"))

    def save(self, settings: ExternalAgents) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.path) + ".lock"):
            write_json(self.path, settings.model_dump(mode="json"))

    def require(self, identity: str) -> ExternalAgent:
        for agent in self.read().agents:
            if agent.id == identity and agent.enabled:
                return agent
        raise ExternalAgentNotFound(f"外部 Agent 未启用或未登记：{identity}")

    def catalog(self) -> list[dict]:
        return [{"agent": a.id, "name": a.name} for a in self.read().agents if a.enabled]
