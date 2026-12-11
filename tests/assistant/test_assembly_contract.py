from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from konden.assistant.agents import AgentCreated, fact_arguments
from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.subtasks import (
    CLOSED_FACT,
    RETURN_FACT,
    DelegateIntent,
    child_session_id,
    task_fact_arguments,
)
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
from konden.paths import KondenHome
from konden.runtime import AgentRuntime
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.workspaces import workspace_record


class CapturingLlm:
    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []

    async def chat(self, messages, model, *, tools=None):
        self.requests.append(
            {
                "projector": "model-context/v1",
                "model": model,
                "messages": deepcopy(messages),
                "tools": deepcopy(tools),
            }
        )
        return LLMCallResult(
            LLMResponse(content="done", calls=()),
            LLMUsage(input_tokens=1, output_tokens=1),
        )


class AssemblyWiringTest(unittest.IsolatedAsyncioTestCase):
    async def test_main_does_not_offer_or_execute_update_plan(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            from konden.assistant.host.session_store import SessionStore
            store = SessionStore(root / "sessions")
            await store.create("main", directory=root, initial_fact=fact_arguments(
                AgentCreated(name="Main", directory=str(root)), delivery_id="created"))
            journal = store.journal("main")
            assembly = await build_assistant_assembly(
                AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=CapturingLlm()),
                lambda *_: None, journal, session_id="main",
                workspace=workspace_record(root), home=KondenHome(root / "home"),
            )
            try:
                self.assertNotIn("update_plan", assembly.bindings)
                self.assertNotIn("update_plan", {schema["function"]["name"] for schema in assembly.surface.base_schemas()})
            finally:
                await assembly.scheduler.close()

    async def test_session_without_bot_identity_is_rejected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with self.assertRaisesRegex(ValueError, "Session 必须属于 Bot"):
                await build_assistant_assembly(
                    AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=CapturingLlm()),
                    lambda *_: None, MemoryJournal(), session_id="bare",
                    workspace=workspace_record(root), home=KondenHome(root / "home"),
                )

    async def test_child_failure_records_return_and_only_reports_parent_failure(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            workspace = root / "workspace"
            workspace.mkdir()
            journal = MemoryJournal()
            failed = []
            child = child_session_id("parent", "start_subtask-1")
            from konden.assistant.host.session_store import SessionStore
            await SessionStore(root / "runtime").create("parent", directory=workspace, initial_fact=fact_arguments(
                AgentCreated(name="Parent", directory=str(workspace)), delivery_id="created"))
            await AgentRuntime(journal, None, {}).receive_domain_fact(child, **task_fact_arguments(
                DelegateIntent("start_subtask-1", "parent", child, "核对结果"),
            ))

            async def transport(operation, session_id, arguments):
                self.assertEqual(operation, "fact")
                await assembly.runtime.receive_domain_fact(session_id, **arguments)

            with (
                patch("konden.assistant.assembly.KondenHome.default",
                      return_value=KondenHome(root / ".konden")),
                patch("konden.assistant.assembly.runtime_data_root",
                      return_value=root / "runtime"),
            ):
                assembly = await build_assistant_assembly(
                    AssistantConfig(model_name="test-model", compact_threshold_tokens=200_000,
                                    llm=CapturingLlm()),
                    lambda *_values: None,
                    journal,
                    session_id=child,
                    workspace=workspace_record(workspace),
                    session_failed_sink=lambda session_id, message: failed.append((session_id, message)),
                    session_transport=transport,
                )
                try:
                    self.assertIn("update_plan", assembly.bindings)
                    self.assertIn("update_plan", {schema["function"]["name"] for schema in assembly.surface.base_schemas()})
                    # Use the scheduler's two failure notifications, as a failed
                    # model advance does: the child must return to its parent.
                    await assembly.scheduler._emit_session_failed(child, "运行失败：上游 500")
                    await assembly.scheduler._failed(child, "上游 500")
                    await assembly.scheduler._emit_session_failed("parent", "运行失败：父自己的错误")
                    returned = [event.payload.data for event in await journal.snapshot(child)
                                if getattr(event.payload, "fact_type", None) == RETURN_FACT]
                    closed = [event.payload.data for event in await journal.snapshot("parent")
                              if getattr(event.payload, "fact_type", None) == CLOSED_FACT]
                    self.assertEqual(returned, [{
                        "child_session_id": child, "failure": "上游 500", "reason": None,
                    }])
                    self.assertEqual(closed, returned)
                    self.assertEqual(failed, [("parent", "运行失败：父自己的错误")])
                finally:
                    await assembly.scheduler.close()
