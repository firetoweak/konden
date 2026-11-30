from __future__ import annotations

from konden.execution.api import CommandEnvironment
from konden.filesystem import FileAccess
from konden.tools.builtin.background_commands import create_command_specs
from konden.tools.builtin.command_execution import (
    command_result,
    create_command_execution_spec,
)
from konden.tools.builtin.command_interrupts import (
    CommandInterrupts,
    LiveCommand,
    command_identity_scope,
    current_command_id,
    run_interruptible,
)
from konden.tools.builtin.file_manage import create_file_manage_specs
from konden.tools.builtin.file_read import create_file_read_specs
from konden.tools.builtin.file_write import create_file_write_specs
from konden.tools.spec import ToolSpec

__all__ = [
    "CommandInterrupts",
    "LiveCommand",
    "command_identity_scope",
    "command_result",
    "create_command_specs",
    "create_workspace_tool_specs",
    "current_command_id",
    "run_interruptible",
]

def create_workspace_tool_specs(
    binding: FileAccess,
    commands: CommandEnvironment | None,
    interrupts: CommandInterrupts | None = None,
) -> list[ToolSpec]:
    return [
        *create_file_read_specs(binding),
        *create_file_write_specs(binding),
        *create_file_manage_specs(binding),
        *([create_command_execution_spec(
            binding, commands,
            interrupt_source=interrupts.current if interrupts is not None else lambda: None,
        )] if commands is not None else []),
    ]
