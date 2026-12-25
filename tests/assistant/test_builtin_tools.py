from __future__ import annotations

from pathlib import Path
import unittest

from pydantic import BaseModel

from konden.assistant.builtin_tools import BuiltinToolRunner, bind_files
from konden.filesystem.workspace import FileWorkspace
from konden.runtime import InvokeTool
from konden.tools.builtin import CommandInterrupts
from konden.tools.executor import ToolsExecutor
from konden.tools.registry import ToolRegistry
from konden.tools.spec import pydantic_tool_spec


class _NestedItem(BaseModel):
    value: int


class _NestedInput(BaseModel):
    items: list[_NestedItem]


def test_bind_files_marks_only_materials_read_only_and_displays_external_paths_absolutely(tmp_path):
    work = tmp_path / "work"
    personal = tmp_path / "personal"
    materials = tmp_path / "materials"
    work.mkdir()
    personal.mkdir()

    binding = bind_files(FileWorkspace(work), materials_root=materials)

    assert binding.cwd == work.resolve()
    assert binding.read_only_roots == (materials.resolve(),)
    note = binding.resolver.resolve(str(personal / "notes.md"), access="write")
    assert note.display_path == str((personal / "notes.md").resolve())


class BuiltinToolRunnerTest(unittest.IsolatedAsyncioTestCase):
    async def test_executes_frozen_nested_arguments_without_json_round_trip(self):
        async def handler(value: _NestedInput):
            return {"ok": True, "code": "OK", "data": value.model_dump()}

        registry = ToolRegistry()
        registry.register(
            pydantic_tool_spec(
                name="nested",
                description="nested arguments",
                input_model=_NestedInput,
                handler=handler,
            )
        )
        runner = BuiltinToolRunner(
            tuple(registry.get_tools()),
            CommandInterrupts(),
            bind_files(FileWorkspace(Path.cwd())),
            ToolsExecutor(registry),
        )
        arguments = InvokeTool(
            "nested",
            (("items", [{"value": 1}, {"value": 2}]),),
        ).argument_dict()

        result = await runner.execute("nested", arguments)

        self.assertEqual(
            result,
            {
                "ok": True,
                "code": "OK",
                "data": {"items": [{"value": 1}, {"value": 2}]},
                "error": None,
                "hint": None,
            },
        )
