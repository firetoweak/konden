"""装配后的文件工具遵守给定目录与权限，并向模型提供相应能力。"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.assembly import build_assistant_assembly
from konden.config import AssistantConfig
from konden.filesystem import FileWorkspace
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime.dispatcher import AttemptContext
from konden.skills.application import SkillApplicationService
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.rest import finish
from tests.fixtures.sessions import session_journal
from tests.session_scheduler import SettlingScheduler


def load_toolsets(*groups):
    calls = tuple(ToolCall(f"load-{group}", "load_toolset", json.dumps({
        "toolset_id": f"builtin:{group}",
    })) for group in groups)
    return LLMCallResult(LLMResponse(calls=calls), LLMUsage(input_tokens=10, output_tokens=5))


async def no_host_settings(operation, *args):
    return "continue" if operation == "compact_boundary" else None


class CapturingLlm:
    initial = None

    async def chat(self, messages, model, *, tools=None, **_options):
        if self.initial is None:
            self.initial = tools
            return load_toolsets("edit", "commands")
        self.messages = messages
        self.tools = tools
        return LLMCallResult(finish(tools), LLMUsage(input_tokens=1, output_tokens=1))


class DirectWorkspaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_session_writes_its_directory_and_sees_its_tools(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace = root / "workspace"
            workspace.mkdir()
            home = KondenHome(root / "home")
            skills = SkillApplicationService(home)
            source = Path("konden/skills/bundled/web-research").resolve()
            skill = await skills.install_local(source)
            llm = CapturingLlm()
            assembly = await build_assistant_assembly(
                AssistantConfig(model_name="test", compact_threshold_tokens=200_000, llm=llm),
                lambda *_: None, await session_journal(MemoryJournal(), "agent", workspace / ".." / workspace.name), session_id="agent",
                personal_directory=workspace, workspace=FileWorkspace(workspace), home=home,
                scheduler_factory=SettlingScheduler, command_transport=no_host_settings,
            )
            try:
                context = AttemptContext("agent", "write", "attempt-write", 1)
                write = assembly.bindings["write_file"]
                result = await write.handler(context, {"path": "note.txt", "content": "direct"})
                self.assertTrue(result["ok"])
                self.assertEqual(result["data"]["path"], "note.txt")
                self.assertEqual((workspace / "note.txt").read_text(), "direct")
                result = await assembly.bindings["read_file"].handler(context, {"path": "note.txt"})
                self.assertTrue(result["ok"])
                outside = root / "outside.txt"
                result = await write.handler(context, {"path": str(outside), "content": "outside"})
                self.assertTrue(result["ok"])
                self.assertEqual(result["data"]["path"], str(outside.resolve()))
                self.assertEqual(outside.read_text(), "outside")
                read_outside = await assembly.bindings["read_file"].handler(
                    context, {"path": result["data"]["path"]},
                )
                self.assertTrue(read_outside["ok"])
                self.assertEqual(read_outside["data"]["content"], "outside")
                await assembly.sessions.receive_user_message("agent", "hello", delivery_id="input")
                await assembly.scheduler.join()
                initial = {tool["function"]["name"] for tool in llm.initial}
                names = {tool["function"]["name"] for tool in llm.tools}
                self.assertIn("read_file", initial)
                self.assertEqual(names - initial, {
                    "write_file", "apply_patch", "replace_all",
                    "execute_command", "list_commands", "read_command", "stop_command",
                })
                command = next(tool["function"] for tool in llm.tools if tool["function"]["name"] == "execute_command")
                self.assertNotIn("file_access", command["parameters"]["properties"])
                environment = next(message["content"] for message in llm.messages if "<environment>" in str(message["content"]))
                self.assertIn("文件没有回退。", environment)
                self.assertIn(skill.name, str(llm.messages))
                self.assertNotIn(skills.tool_catalog.package_reader.read(source).main_instructions, str(llm.messages))
            finally:
                await assembly.scheduler.close()
