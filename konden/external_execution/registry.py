"""Human-owned ACP launch settings; execution never installs an agent."""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import shutil
from typing import Annotated, Literal

from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from konden.config import write_json

ROOT = Path(__file__).resolve().parents[2]
CODEX_ENTRY = ROOT / "scripts/external_agents/node_modules/@agentclientprotocol/codex-acp/dist/index.js"
Selections = dict[Literal["model", "thought_level", "speed"], Annotated[str, Field(min_length=1)]]


class ExternalAgent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    id: str = Field(min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str = Field(min_length=1, max_length=80)
    command: list[str] = Field(min_length=1, max_length=40)
    mode: str | None = Field(default=None, min_length=1, max_length=100)
    options: Selections = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True

    @property
    def preferences(self) -> dict[str, str]:
        return {**self.options, **({"mode": self.mode} if self.mode else {})}

    @field_validator("name", "command")
    @classmethod
    def nonblank(cls, value):
        values = value if isinstance(value, list) else [value]
        if any(not item.strip() or "\x00" in item for item in values):
            raise ValueError("名称和启动参数不能为空白或含空字符")
        return value

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value):
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("权限预设不能为空白或含空字符")
        return value

    @field_validator("env")
    @classmethod
    def valid_env(cls, value):
        for key, item in value.items():
            if not key.strip() or "\x00" in key or "=" in key or "\x00" in item:
                raise ValueError("环境变量键值无效")
        return value


class ExternalAgents(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    agents: list[ExternalAgent]
    default: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode="after")
    def validate_agents(self):
        by_id = {agent.id: agent for agent in self.agents}
        if len(by_id) != len(self.agents):
            raise ValueError("外部 Agent 标识不能重复")
        if self.default is not None:
            target = by_id.get(self.default)
            if target is None or not target.enabled:
                raise ValueError("默认外部 Agent 必须已登记且处于启用状态")
        return self


class ExternalAgentNotFound(ValueError):
    pass


class ExternalAgentUnavailable(ValueError):
    pass


def _effective_path(path: str | None, env: Mapping[str, str] | None) -> str | None:
    if path is not None:
        return path
    if env is not None:
        # 显式空 PATH 表示不搜索，不能把 None 传给 which 再探测宿主机。
        return env.get("PATH", env.get("Path"))
    return os.environ.get("PATH")


def resolve_executable(command: list[str], path: str | None = None) -> str | None:
    if not command:
        return None
    head = command[0]
    candidate = Path(head)
    has_separator = os.path.sep in head or (os.path.altsep is not None and os.path.altsep in head)
    if has_separator or candidate.is_absolute():
        return str(candidate) if candidate.is_file() else None
    return shutil.which(head, path=path)


def is_installed(agent: ExternalAgent, path: str | None = None) -> bool:
    return resolve_executable(agent.command, path) is not None


def find_agy(path: str | None = None, *, env: Mapping[str, str] | None = None) -> str | None:
    resolved_path = _effective_path(path, env)
    found = shutil.which("agy", path=resolved_path)
    if found:
        return found
    source = os.environ if env is None else env
    if os.name == "nt":
        local = source.get("LOCALAPPDATA") or source.get("LocalAppData")
        if local:
            candidate = Path(local) / "agy" / "bin" / "agy.exe"
            if candidate.is_file():
                return str(candidate)
    else:
        home = source.get("HOME")
        base = Path(home) if home else Path.home()
        candidate = base / ".local" / "bin" / "agy"
        if candidate.is_file():
            return str(candidate)
    return None


def default_codex(path: str | None = None) -> ExternalAgent | None:
    if not CODEX_ENTRY.is_file():
        return None
    runtime = ROOT / ".tools/runtime" / ("node/node.exe" if os.name == "nt" else "node/bin/node")
    node = str(runtime) if runtime.is_file() else shutil.which("node", path=path)
    if node is None:
        return None
    return ExternalAgent(
        id="codex",
        name="Codex",
        command=[node, "--import", (ROOT / "scripts/external_agents/codex-environment.mjs").as_uri(), str(CODEX_ENTRY)],
        mode="workspace-write",
    )


def default_antigravity(path: str | None = None, *, env: Mapping[str, str] | None = None) -> ExternalAgent | None:
    agy = find_agy(path, env=env)
    if agy is None:
        return None
    return ExternalAgent(
        id="antigravity",
        name="Antigravity",
        command=[agy, "acp", "--process-per-session"],
        mode="accept-edits",
    )


def discover_builtin_agents(path: str | None = None, *, env: Mapping[str, str] | None = None) -> list[ExternalAgent]:
    resolved_path = _effective_path(path, env)
    return [
        agent for agent in (default_codex(resolved_path), default_antigravity(resolved_path, env=env))
        if agent is not None
    ]


class ExternalAgentRegistry:
    def __init__(self, path: Path):
        self.path = path

    def read(self, path: str | None = None, *, env: Mapping[str, str] | None = None) -> ExternalAgents:
        if not self.path.exists():
            discovered = discover_builtin_agents(path, env=env)
            return ExternalAgents(agents=discovered, default=discovered[0].id if discovered else None)
        return ExternalAgents.model_validate_json(self.path.read_text(encoding="utf-8"))

    def save(self, settings: ExternalAgents) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.path) + ".lock"):
            write_json(self.path, settings.model_dump(mode="json"))

    def available(
        self, path: str | None = None, *, env: Mapping[str, str] | None = None,
    ) -> tuple[list[ExternalAgent], str | None]:
        resolved_path = _effective_path(path, env)
        settings = self.read(resolved_path, env=env)
        ready = [agent for agent in settings.agents if agent.enabled and is_installed(agent, resolved_path)]
        default = settings.default if any(agent.id == settings.default for agent in ready) else None
        return ready, default

    def catalog(self, path: str | None = None, *, env: Mapping[str, str] | None = None) -> dict:
        ready, default = self.available(path, env=env)
        return {
            "agents": [{"agent": agent.id, "name": agent.name} for agent in ready],
            "default": default,
        }

    def require(self, identity: str, path: str | None = None, *, env: Mapping[str, str] | None = None) -> ExternalAgent:
        resolved_path = _effective_path(path, env)
        for agent in self.read(resolved_path, env=env).agents:
            if agent.id == identity and agent.enabled:
                if not is_installed(agent, resolved_path):
                    raise ExternalAgentUnavailable(
                        f"外部助手「{agent.name}」在本机未安装（找不到可执行文件：{agent.command[0]}），本机未提供该执行器。"
                    )
                return agent
        raise ExternalAgentNotFound(f"外部助手未启用或未登记：{identity}")

    def _mutate(
        self,
        transform,
        *,
        path: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> ExternalAgents:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(self.path) + ".lock"):
            current = self.read(path, env=env)
            updated = transform(current)
            write_json(self.path, updated.model_dump(mode="json"))
            return updated

    def configure(self, original: ExternalAgent, updated: ExternalAgent, *, env: Mapping[str, str]) -> None:
        def transform(current: ExternalAgents) -> ExternalAgents:
            if original not in current.agents:
                raise ExternalAgentUnavailable("助手配置已变化，请刷新后重试。")
            return ExternalAgents(agents=[updated if a == original else a for a in current.agents], default=current.default)

        self._mutate(transform, env=env)

    def set_enabled(
        self, identity: str, enabled: bool, *, path: str | None = None, env: Mapping[str, str] | None = None,
    ) -> ExternalAgents:
        def transform(current: ExternalAgents) -> ExternalAgents:
            if not any(agent.id == identity for agent in current.agents):
                raise ExternalAgentNotFound(f"外部助手未登记：{identity}")
            agents = [
                agent.model_copy(update={"enabled": enabled}) if agent.id == identity else agent
                for agent in current.agents
            ]
            default = None if (not enabled and current.default == identity) else current.default
            return ExternalAgents(agents=agents, default=default)

        return self._mutate(transform, path=path, env=env)

    def set_default(
        self, identity: str | None, *, path: str | None = None, env: Mapping[str, str] | None = None,
    ) -> ExternalAgents:
        resolved_path = _effective_path(path, env)

        def transform(current: ExternalAgents) -> ExternalAgents:
            if identity is not None:
                target = next((agent for agent in current.agents if agent.id == identity), None)
                if target is None or not target.enabled:
                    raise ExternalAgentNotFound(f"外部助手未启用或未登记：{identity}")
                if not is_installed(target, resolved_path):
                    raise ExternalAgentUnavailable(
                        f"外部助手「{target.name}」在本机未安装（找不到可执行文件：{target.command[0]}），无法设为默认。"
                    )
            return ExternalAgents(agents=current.agents, default=identity)

        return self._mutate(transform, path=resolved_path, env=env)

    def add_discovered(
        self, identity: str, *, path: str | None = None, env: Mapping[str, str] | None = None,
    ) -> ExternalAgents:
        resolved_path = _effective_path(path, env)
        discovered = {agent.id: agent for agent in discover_builtin_agents(resolved_path, env=env)}
        candidate = discovered.get(identity)
        if candidate is None:
            raise ExternalAgentNotFound(f"本机未检测到可加入的外部助手：{identity}")

        def transform(current: ExternalAgents) -> ExternalAgents:
            if any(agent.id == identity for agent in current.agents):
                return current
            return ExternalAgents(agents=[*current.agents, candidate], default=current.default)

        return self._mutate(transform, path=resolved_path, env=env)

    def web_view(self, path: str | None = None, *, env: Mapping[str, str] | None = None) -> dict:
        resolved_path = _effective_path(path, env)
        managed_by_file = self.path.exists()
        try:
            settings = self.read(resolved_path, env=env)
        except (ValueError, json.JSONDecodeError) as error:
            return {
                "config_path": str(self.path),
                "managed_by_file": managed_by_file,
                "default": None,
                "agents": [],
                "discovered": [],
                "config_error": f"外部助手配置文件无法读取：{error}",
            }
        existing_ids = {agent.id for agent in settings.agents}
        agents = []
        for agent in settings.agents:
            installed = is_installed(agent, resolved_path)
            agents.append({
                "id": agent.id,
                "name": agent.name,
                "command": agent.command,
                "mode": agent.mode,
                "options": agent.options,
                "enabled": agent.enabled,
                "installed": installed,
                "is_default": settings.default == agent.id and agent.enabled and installed,
                "missing_reason": None if installed else f"找不到可执行文件：{agent.command[0]}",
            })
        discovered = (
            [
                {"id": agent.id, "name": agent.name, "mode": agent.mode, "command": agent.command}
                for agent in discover_builtin_agents(resolved_path, env=env)
                if agent.id not in existing_ids
            ]
            if managed_by_file
            else []
        )
        return {
            "config_path": str(self.path),
            "managed_by_file": managed_by_file,
            "default": settings.default,
            "agents": agents,
            "discovered": discovered,
            "config_error": None,
        }
