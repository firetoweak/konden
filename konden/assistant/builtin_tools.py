from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from konden.assistant.tool_results import runtime_tool_result
from konden.execution.api import CommandControl
from konden.execution.local.provider import create_local_command_environment
from konden.filesystem import FileAccess, FileWorkspace
from konden.tools.builtin import (
    CommandInterrupts,
    command_result,
    create_command_specs,
    create_workspace_tool_specs,
    current_command_id,
)
from konden.tools.builtin import command_identity_scope as command_identity_scope
from konden.tools.executor import ToolsExecutor
from konden.tools.registry import BUILTIN_TOOL_REGISTRY


@dataclass(frozen=True, slots=True)
class BuiltinToolRunner:
    schemas: tuple[dict[str, object], ...]
    command_interrupts: CommandInterrupts
    files: FileAccess
    _executor: ToolsExecutor

    async def execute(self, name: str, arguments: Mapping[str, object]) -> object:
        return runtime_tool_result(
            await self._executor.execute_parsed(name, arguments)
        )

    def names(self) -> tuple[str, ...]:
        names: list[str] = []
        for schema in self.schemas:
            if set(schema) != {"type", "function"} or schema["type"] != "function":
                raise ValueError("builtin tool schema envelope 无效")
            function = schema["function"]
            if not isinstance(function, dict):
                raise ValueError("builtin tool schema function 必须是 object")
            name = function.get("name")
            if type(name) is not str or not name:
                raise ValueError("builtin tool schema name 必须是非空 string")
            names.append(name)
        if len(names) != len(set(names)):
            raise ValueError("builtin tool schemas 包含重复 name")
        return tuple(names)


def bind_files(
    workspace: FileWorkspace,
    *,
    materials_root: Path | None = None,
) -> FileAccess:
    read_only_roots: tuple[Path, ...] = ()
    if materials_root is not None:
        materials_root.mkdir(parents=True, exist_ok=True)
        read_only_roots = (materials_root,)
    return FileAccess(
        cwd=workspace.task_root,
        read_only_roots=read_only_roots,
    )


async def build_builtin_tools(
    workspace: FileWorkspace,
    *,
    materials_root: Path | None = None,
    command_environment: Mapping[str, str] | None = None,
    commands: CommandControl | None = None,
) -> BuiltinToolRunner:
    binding = bind_files(workspace, materials_root=materials_root)
    environment = None
    if commands is not None:
        environment = replace(await asyncio.to_thread(create_local_command_environment, command_environment),
                              command_executor=commands, background_supported=True)
    interrupts = CommandInterrupts()
    registry = BUILTIN_TOOL_REGISTRY.clone()
    for spec in create_workspace_tool_specs(binding, environment, interrupts):
        registry.register(spec)
    if commands is not None:
        for spec in create_command_specs(commands):
            registry.register(spec)
    return BuiltinToolRunner(
        schemas=tuple(registry.get_tools()),
        command_interrupts=interrupts,
        files=binding,
        _executor=ToolsExecutor(registry),
    )


__all__ = ["BuiltinToolRunner", "build_builtin_tools", "command_result", "current_command_id"]
