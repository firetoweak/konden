"""工具集按已提交的加载结果展示。内置工具保留原绑定，外部工具加载时绑定。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from konden.assistant.artifacts import ArtifactGateway
from konden.assistant.builtin_tools import command_identity_scope
from konden.assistant.context.projection import (
    ModelContextSettings,
    externalize_tool_result,
)
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    Event,
    InvokeTool,
    OutcomeStatus,
    StepCommitted,
    ToolBinding,
)
from konden.runtime.dispatcher import AttemptContext
from konden.runtime.json_values import thaw_value
from konden.runtime.model import DecisionState

LOAD_TOOLSET = "load_toolset"

LOAD_TOOLSET_DESCRIPTION = (
    "按目录 ID 加载一组工具。可同批加载多组，已加载的工具无需再次加载。"
    "其中的工具从下一次决策开始可用。"
)

LOAD_TOOLSET_SCHEMA: dict[str, object] = {
    "type": "function",
    "function": {
        "name": LOAD_TOOLSET,
        "description": LOAD_TOOLSET_DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "toolset_id": {
                    "type": "string",
                    "description": "能力目录中的工具组 ID",
                },
            },
            "required": ["toolset_id"],
        },
    },
}


class ToolsetLoadError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        data: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.data = dict({} if data is None else data)


@dataclass(frozen=True, slots=True)
class ToolsetDescriptor:
    id: str
    description: str
    revision: int = 1

    def __post_init__(self) -> None:
        if type(self.id) is not str or not self.id:
            raise ValueError("toolset id must be a non-empty str")
        if type(self.description) is not str or not self.description:
            raise ValueError("toolset description must be a non-empty str")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("toolset revision must be a positive int")


@dataclass(frozen=True, slots=True)
class LoadedTool:
    name: str
    description: str
    parameters: dict[str, object]
    execute: Callable[[Mapping[str, object]], Awaitable[object]]
    provider_data: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if type(self.name) is not str or not self.name:
            raise ValueError("loaded tool name must be a non-empty str")
        if type(self.description) is not str or not self.description:
            raise ValueError("loaded tool description must be a non-empty str")
        if type(self.parameters) is not dict:
            raise TypeError("loaded tool parameters must be dict")
        if not callable(self.execute):
            raise TypeError("loaded tool execute must be callable")
        if not isinstance(self.provider_data, Mapping):
            raise TypeError("loaded tool provider_data must be a mapping")

    def schema(self) -> dict[str, object]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True, slots=True)
class LoadedToolset:
    tools: tuple[LoadedTool, ...]
    instructions: str | None = None
    catalog_description: str | None = None


class ToolsetProvider(Protocol):
    def descriptors(self) -> tuple[ToolsetDescriptor, ...]:
        ...

    def handles(self, toolset_id: str) -> bool:
        ...

    async def load(
        self,
        toolset_id: str,
        revision: int,
    ) -> LoadedToolset:
        ...

    def restore(
        self,
        toolset_id: str,
        revision: int,
        tools: tuple[LoadedToolSnapshot, ...],
    ) -> tuple[LoadedTool, ...]:
        ...


@dataclass(frozen=True, slots=True)
class LoadedToolSnapshot:
    """写入 Journal 的完整工具契约；不包含进程内 callable。

    Journal 事实值在 Runtime 内被递归冻结，这里保存已还原的普通 JSON 容器。
    """

    name: str
    description: str
    parameters: Mapping[str, object]
    provider_data: Mapping[str, object]

    def __post_init__(self) -> None:
        if type(self.name) is not str or not self.name:
            raise ValueError("tool snapshot name must be a non-empty str")
        if type(self.description) is not str or not self.description:
            raise ValueError("tool snapshot description must be a non-empty str")
        if not isinstance(self.parameters, Mapping):
            raise TypeError("tool snapshot parameters must be a mapping")
        if not isinstance(self.provider_data, Mapping):
            raise TypeError("tool snapshot provider_data must be a mapping")


@dataclass(frozen=True, slots=True)
class BoundToolset:
    """已由会话绑定的工具。按工作线决定常驻或按需展示，加载不改变执行方式。"""

    descriptor: ToolsetDescriptor
    schemas: Sequence[dict[str, object]]
    resident: bool = False


@dataclass
class _LoadedSet:
    revision: int
    contents: LoadedToolset
    activation_command_ids: set[str | None]


@dataclass(frozen=True, slots=True)
class ToolsetActivation:
    """由 Journal 中已提交的加载结果投影出的连续交互事实。"""

    toolset_id: str
    revision: int
    command_id: str
    tools: tuple[LoadedToolSnapshot, ...]
    instructions: str | None = None

    def __post_init__(self) -> None:
        if type(self.toolset_id) is not str or not self.toolset_id:
            raise ValueError("activation toolset_id must be a non-empty str")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("activation revision must be a positive int")
        if type(self.command_id) is not str or not self.command_id:
            raise ValueError("activation command_id must be a non-empty str")
        if type(self.tools) is not tuple:
            raise TypeError("activation tools must be tuple")


def project_toolset_activations(
    events: Sequence[Event],
) -> tuple[ToolsetActivation, ...]:
    """从成功的 load_toolset Command Outcome 重建当前激活集合。"""

    load_commands: set[str] = set()
    for event in events:
        payload = event.payload
        if not isinstance(payload, StepCommitted):
            continue
        for command in payload.step.commands:
            effect = command.effect
            if isinstance(effect, InvokeTool) and effect.name == LOAD_TOOLSET:
                load_commands.add(command.command_id)

    activations: dict[str, ToolsetActivation] = {}
    for event in events:
        payload = event.payload
        if (
            not isinstance(payload, CommandOutcomeReceived)
            or payload.command_id not in load_commands
            or payload.outcome.status is not OutcomeStatus.SUCCEEDED
        ):
            continue
        value = payload.outcome.value
        if value["ok"] is False:
            continue
        if value["code"] != "TOOLSET_LOADED":
            raise ValueError("load_toolset outcome code 无效")
        data = value["data"]
        toolset_id = data["toolset_id"]
        revision = data["revision"]
        if (
            type(toolset_id) is not str
            or not toolset_id
            or type(revision) is not int
            or revision < 1
        ):
            raise ValueError("load_toolset outcome identity 无效")
        snapshots: list[LoadedToolSnapshot] = [
            LoadedToolSnapshot(**thaw_value(tool))
            for tool in (() if "names" in data else data["tools"])
        ]
        activations[toolset_id] = ToolsetActivation(
            toolset_id,
            revision,
            payload.command_id,
            tuple(snapshots),
            data.get("instructions"),
        )
    return tuple(activations.values())


class ToolSurface:
    """每个 Session 独立记住已加载 Toolset；模型可见 Schema 按 Session 投影。"""

    def __init__(
        self,
        *,
        providers: Sequence[ToolsetProvider] = (),
        base_schemas: Sequence[dict[str, object]] = (),
        bound_toolsets: Sequence[BoundToolset] = (),
        reserved_names: Sequence[str] = (),
        toolset_owners: Mapping[str, str] | None = None,
        gateway: ArtifactGateway | None = None,
        settings: ModelContextSettings | None = None,
        decorate_bindings: Callable[[dict[str, ToolBinding]], dict[str, ToolBinding]] | None = None,
    ) -> None:
        self._providers = tuple(providers)
        self._base_schemas = list(base_schemas)
        self._reserved = set(reserved_names) | {LOAD_TOOLSET}
        self._bound = {group.descriptor.id: group for group in bound_toolsets}
        if len(self._bound) != len(bound_toolsets):
            raise ValueError("duplicate bound toolset id")
        for group in bound_toolsets:
            self._reserved.update(schema["function"]["name"] for schema in group.schemas)
            if group.resident:
                self._base_schemas.extend(group.schemas)
        self._gateway = gateway
        self._decorate_bindings = decorate_bindings
        self._settings = (
            ModelContextSettings() if settings is None else settings
        )
        self._runtime: AgentRuntime | None = None
        self._catalogs: dict[str, tuple[ToolsetDescriptor, ...]] = {}
        self._loaded: dict[str, dict[str, _LoadedSet]] = {}
        self._tool_owners: dict[str, str] = dict(toolset_owners or {})

    def attach(self, runtime: AgentRuntime) -> None:
        self._runtime = runtime

    def registry_descriptors(self) -> tuple[ToolsetDescriptor, ...]:
        # A known group may have no permitted operations in this session.
        items = [g.descriptor for g in self._bound.values() if g.schemas and not g.resident]
        seen = set(self._bound)
        for provider in self._providers:
            for descriptor in provider.descriptors():
                if descriptor.id in seen:
                    raise ValueError(f"duplicate toolset id: {descriptor.id}")
                seen.add(descriptor.id)
                items.append(descriptor)
        return tuple(items)

    def apply_catalog(
        self,
        session_id: str,
        descriptors: Sequence[ToolsetDescriptor],
    ) -> None:
        self._catalogs[session_id] = tuple(descriptors)

    def schemas(
        self,
        session_id: str,
        decision_state: DecisionState | None = None,
    ) -> list[dict[str, object]]:
        return [*self.base_schemas(), *self.toolset_schemas(session_id, decision_state)]

    def base_schemas(self) -> list[dict[str, object]]:
        return list(self._base_schemas)

    def loader_schemas(self, session_id: str) -> list[dict[str, object]]:
        if self._catalogs.get(session_id, ()):
            return [LOAD_TOOLSET_SCHEMA]
        return []

    def loaded_toolset_groups(
        self, session_id: str, decision_state: DecisionState | None = None,
    ) -> list[tuple[str, list[dict[str, object]]]]:
        groups: list[tuple[str, list[dict[str, object]]]] = []
        for key, loaded in self._visible_loaded(session_id, decision_state).items():
            if key in self._bound:
                groups.append((key, list(self._bound[key].schemas)))
            else:
                groups.append((key, [tool.schema() for tool in loaded.contents.tools]))
        return groups

    def toolset_schemas(
        self, session_id: str, decision_state: DecisionState | None = None,
    ) -> list[dict[str, object]]:
        schemas = self.loader_schemas(session_id)
        for _key, group_schemas in self.loaded_toolset_groups(session_id, decision_state):
            schemas.extend(group_schemas)
        return schemas

    async def ensure_current(self, session_id: str, toolset_id: str, *, activate: bool) -> None:
        """Refresh a previously loaded contract. Only an explicit activation loads a new one."""
        loaded = self._loaded.get(session_id, {}).get(toolset_id)
        if not loaded and not activate:
            return
        current = next((item for item in self._catalogs.get(session_id, ()) if item.id == toolset_id), None)
        if current is None:
            self._loaded.get(session_id, {}).pop(toolset_id, None)
        elif not loaded or loaded.revision != current.revision:
            result = await self.load(session_id, toolset_id)
            if not result["ok"]:
                self._loaded.get(session_id, {}).pop(toolset_id, None)

    async def load(
        self,
        session_id: str,
        toolset_id: str,
        *,
        activation_command_id: str | None = None,
    ) -> dict[str, object]:
        if type(toolset_id) is not str or not toolset_id:
            return {
                "ok": False,
                "code": "INVALID_ARGUMENT",
                "data": {"toolset_id": toolset_id},
                "error": "toolset_id 必须是非空字符串",
            }
        available = {item.id: item for item in self._catalogs.get(session_id, ())}
        if toolset_id not in available:
            return {
                "ok": False,
                "code": "TOOLSET_NOT_FOUND",
                "data": {"toolset_id": toolset_id},
                "error": f"能力目录中没有 Toolset {toolset_id}",
                "hint": "请从可选 Toolset 目录中选择有效 ID。",
            }
        current = available[toolset_id]
        if toolset_id in self._bound:
            group = self._bound[toolset_id]
            loaded = self._loaded.setdefault(session_id, {}).setdefault(
                toolset_id, _LoadedSet(current.revision, LoadedToolset(()), set())
            )
            loaded.activation_command_ids.add(activation_command_id)
            return {
                "ok": True,
                "code": "TOOLSET_LOADED",
                "data": {
                    "toolset_id": toolset_id,
                    "revision": current.revision,
                    "names": [schema["function"]["name"] for schema in group.schemas],
                },
            }
        # 配置版本不代表服务端内容版本。显式加载由提供方决定是否复用发现结果。
        provider = self._provider_for(toolset_id)
        try:
            contents = await provider.load(toolset_id, current.revision)
        except ToolsetLoadError as exc:
            return {
                "ok": False,
                "code": exc.code,
                "data": {"toolset_id": toolset_id, **exc.data},
                "error": exc.message,
                "hint": exc.hint,
            }
        conflict = self._conflicting_names(toolset_id, contents.tools)
        if conflict:
            return {
                "ok": False,
                "code": "TOOL_NAME_CONFLICT",
                "data": {"toolset_id": toolset_id, "names": conflict},
                "error": "Toolset 工具名与已有工具冲突",
                "hint": "告诉用户该 Toolset 的工具名与已有工具冲突（见 data.names），需要在 MCP 配置中调整。",
            }
        self._bind_loaded(
            session_id,
            toolset_id,
            current.revision,
            contents,
            activation_command_id,
        )
        return _loaded_payload(toolset_id, current.revision, contents)

    async def rehydrate(
        self,
        session_id: str,
        events: Sequence[Event],
    ) -> tuple[ToolsetActivation, ...]:
        """用 Journal 投影恢复可丢弃缓存，不向 Runtime 写入领域状态。"""

        activations = project_toolset_activations(events)
        restored: dict[str, _LoadedSet] = {}
        for activation in activations:
            key = activation.toolset_id
            command_id = activation.command_id
            if key in self._bound:
                if not self._bound[key].resident:
                    restored[key] = _LoadedSet(activation.revision, LoadedToolset(()), {command_id})
                continue
            tools = self._provider_for(activation.toolset_id).restore(
                activation.toolset_id,
                activation.revision,
                activation.tools,
            )
            conflict = self._conflicting_names(activation.toolset_id, tools)
            if conflict:
                raise ToolsetLoadError(
                    "TOOL_NAME_CONFLICT",
                    "Toolset 工具名与已有工具冲突",
                    data={
                        "toolset_id": activation.toolset_id,
                        "names": conflict,
                    },
                )
            self._bind_tools(activation.toolset_id, tools)
            restored[activation.toolset_id] = _LoadedSet(
                activation.revision,
                LoadedToolset(tools, activation.instructions),
                {command_id},
            )
        if restored:
            self._loaded[session_id] = restored
        else:
            self._loaded.pop(session_id, None)
        return activations

    def _conflicting_names(
        self,
        toolset_id: str,
        tools: tuple[LoadedTool, ...],
    ) -> list[str]:
        names = [tool.name for tool in tools]
        duplicates = {
            name for name in names if names.count(name) > 1
        }
        conflicts = {
            name
            for name in names
            if name in self._reserved
            or (
                name in self._tool_owners
                and self._tool_owners[name] != toolset_id
            )
        }
        return sorted(duplicates | conflicts)

    def _bind_tools(
        self,
        toolset_id: str,
        tools: tuple[LoadedTool, ...],
    ) -> None:
        runtime = self._runtime
        if runtime is None:
            raise RuntimeError("ToolSurface 尚未绑定 Runtime")
        bindings = {tool.name: ToolBinding(loaded_handler(tool, self._gateway, self._settings)) for tool in tools}
        if self._decorate_bindings is not None:
            bindings = self._decorate_bindings(bindings)
        for name, binding in bindings.items():
            runtime.bind_tool(name, binding)
            self._tool_owners[name] = toolset_id

    def _bind_loaded(
        self,
        session_id: str,
        toolset_id: str,
        revision: int,
        contents: LoadedToolset,
        activation_command_id: str | None,
    ) -> None:
        self._bind_tools(toolset_id, contents.tools)
        self._loaded.setdefault(session_id, {})[toolset_id] = _LoadedSet(
            revision,
            contents,
            {activation_command_id},
        )

    def _provider_for(self, toolset_id: str) -> ToolsetProvider:
        for provider in self._providers:
            if provider.handles(toolset_id):
                return provider
        raise ToolsetLoadError(
            "TOOLSET_NOT_FOUND",
            f"能力目录中没有 Toolset {toolset_id}",
            data={"toolset_id": toolset_id},
        )

    def _visible_loaded(
        self,
        session_id: str,
        decision_state: DecisionState | None,
    ) -> dict[str, _LoadedSet]:
        loaded = self._loaded.get(session_id, {})
        if decision_state is None:
            return loaded
        visible: dict[str, _LoadedSet] = {}
        for toolset_id, item in loaded.items():
            for command_id in item.activation_command_ids:
                if command_id is None:
                    visible[toolset_id] = item
                    break
                outcome = decision_state.command(command_id).outcome
                if outcome is not None and outcome.status is OutcomeStatus.SUCCEEDED and outcome.value["ok"]:
                    visible[toolset_id] = item
                    break
        return visible


def load_toolset_binding(surface: ToolSurface) -> dict[str, ToolBinding]:
    async def handler(
        context: AttemptContext,
        arguments: Mapping[str, object],
    ) -> object:
        return await surface.load(
            context.session_id,
            arguments.get("toolset_id"),
            activation_command_id=context.command_id,
        )

    return {LOAD_TOOLSET: ToolBinding(handler)}


def _loaded_payload(
    toolset_id: str,
    revision: int,
    contents: LoadedToolset,
) -> dict[str, object]:
    return {
        "ok": True,
        "code": "TOOLSET_LOADED",
        "data": {
            "toolset_id": toolset_id,
            "revision": revision,
            **({"instructions": contents.instructions} if contents.instructions else {}),
            **({"catalog_description": contents.catalog_description} if contents.catalog_description else {}),
            "tools": [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    "provider_data": dict(tool.provider_data),
                }
                for tool in contents.tools
            ],
        },
    }


def loaded_handler(
    tool: LoadedTool,
    gateway: ArtifactGateway | None,
    settings: ModelContextSettings,
):
    async def handler(
        context: AttemptContext,
        arguments: Mapping[str, object],
    ) -> object:
        with command_identity_scope(context.command_id):
            result = await tool.execute(arguments)
        if gateway is None:
            return result
        return externalize_tool_result(
            result,
            context.session_id,
            gateway,
            settings,
        )

    return handler
