import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from konden.assistant.catalog import (
    CATALOG,
    CapabilityCatalog,
    project_catalog,
)
from konden.assistant.toolsets import ToolsetDescriptor
from konden.runtime import (
    AgentRuntime,
    DomainFactCommitted,
    StateProjector,
)
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.projection import project_chat_messages


class CatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_line_tools_stay_stable_and_load_only_for_the_requesting_line(self):
        from unittest.mock import AsyncMock

        from konden.assistant.assembly import build_assistant_assembly
        from konden.config import AssistantConfig
        from tests.assistant.test_subtask_messages import CHILD, create_lines, response
        from tests.fixtures.session_worker import load_toolsets
        from tests.fixtures.workspaces import workspace_record
        from tests.session_scheduler import SettlingScheduler

        common = {
            "rest", "send_message", "find_history", "read_content", "read_image", "read_file",
            "load_toolset", "load_skill", "read_skill_resource", "load_cli", "delegate_external",
        }
        main = common | {
            "ask_user", "send_file", "read_proactive_records", "update_proactive_record",
            "start_subtask", "instruct_subtask", "list_subtasks", "stop_subtask", "load_management_tools",
        }
        subtask = common | {
            "glob", "grep", "update_plan", "finish_subtask",
            "instruct_external", "stop_external", "decide_external_request",
        }
        with TemporaryDirectory() as directory:
            home, workspace, store = await create_lines(Path(directory).resolve())

            async def ask(sid, replies, *, wake=False):
                llm = AsyncMock()
                llm.chat.side_effect = replies
                assembly = await build_assistant_assembly(
                    AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=llm),
                    lambda *_: None, store.journal(sid), session_id=sid,
                    workspace=workspace_record(workspace), home=home,
                    session_transport=AsyncMock(return_value="continue"), scheduler_factory=SettlingScheduler,
                )
                try:
                    await assembly.sessions.resume(sid)
                    if wake:
                        await assembly.sessions.receive_user_message(sid, "继续", delivery_id="again")
                    await assembly.scheduler.join()
                    return [call.kwargs["tools"] for call in llm.chat.await_args_list]
                finally:
                    await assembly.scheduler.close()

            def names(tools):
                return [tool["function"]["name"] for tool in tools]

            rest = response(("rest", {}))
            first, second, loaded = await ask("parent", [
                response(("read_proactive_records", {})), load_toolsets("search", "edit"), rest,
            ])
            self.assertCountEqual(names(first), main)
            self.assertEqual(second, first)
            self.assertCountEqual(names(loaded), main | {"glob", "grep", "write_file", "apply_patch", "replace_all"})
            restored, = await ask("parent", [rest], wake=True)
            self.assertEqual(restored, loaded)

            first, loaded = await ask(CHILD, [load_toolsets("proactive", "projects"), rest])
            self.assertCountEqual(names(first), subtask)
            self.assertCountEqual(names(loaded), subtask | {"read_proactive_records", "update_proactive_record"})
            catalog = project_catalog(await store.journal(CHILD).snapshot(CHILD))
            groups = {item.id for item in catalog.toolsets}
            self.assertTrue({"builtin:edit", "builtin:commands", "builtin:proactive"} <= groups)
            self.assertFalse(groups & {"builtin:projects", "builtin:routines", "builtin:search"})

    async def test_child_can_discover_and_load_registered_cli_without_management(self):
        from konden.cli.registry import CliRegistry
        from konden.paths import KondenHome
        from tests.assistant.test_subtask_messages import CHILD, child, response
        from tests.cli.test_runtime import make_record

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            record = make_record("demo-cli")
            await CliRegistry(KondenHome(root / "home").clis_root).add(record)
            _, llm, assembly, *_ = await child(root, [
                response(("load_cli", {"cli_id": "demo-cli"})),
                response(("rest", {})),
            ])
            try:
                await assembly.sessions.resume(CHILD)
                await assembly.scheduler.join()
                first, second = llm.chat.await_args_list
                names = {tool["function"]["name"] for tool in first.kwargs["tools"]}
                self.assertIn("load_cli", names)
                self.assertNotIn("load_management_tools", names)
                self.assertTrue(any(record.name in m["content"] for m in first.args[0] if m["role"] == "user"))
                result = next(json.loads(m["content"]) for m in second.args[0] if m["role"] == "tool")
                self.assertEqual(result["code"], "CLI_LOADED")
                self.assertEqual(result["data"]["resolved_path"], record.resolved_path)
            finally:
                await assembly.scheduler.close()

    async def test_catalog_updates_are_append_only_and_restore_without_repetition(self):
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("s")
        records = [
            SimpleNamespace(name="demo", description="first", revision=1, enabled=True)
        ]
        descriptors = [ToolsetDescriptor("mcp:z", "Z"), ToolsetDescriptor("mcp:a", "A")]
        surface = SimpleNamespace(
            registry_descriptors=lambda: tuple(descriptors),
            apply_catalog=lambda session_id, value: setattr(
                surface, "applied", (session_id, value)
            ),
        )
        skills = SimpleNamespace(
            registry_catalog=lambda: [
                {"id": r.name, "description": r.description, "revision": r.revision}
                for r in records
            ],
            apply_catalog=lambda session_id, value: setattr(
                skills, "applied", (session_id, value)
            ),
        )
        clis = SimpleNamespace(
            registry_catalog=lambda: [],
            apply_catalog=lambda session_id, value: setattr(
                clis, "applied", (session_id, value)
            ),
        )
        management = SimpleNamespace(catalog_instruction=lambda sid: "mcp / skill")
        catalog = CapabilityCatalog(surface, skills, clis, management)
        await catalog.sync(runtime, "s")
        initial = await runtime.snapshot("s")
        initial_revision = project_catalog(initial).revision
        descriptors.reverse()
        await catalog.sync(runtime, "s")
        self.assertEqual(await runtime.snapshot("s"), initial)
        records[0].description = "updated"
        records[0].revision = 2
        await catalog.sync(runtime, "s")
        updated = await runtime.snapshot("s")
        self.assertEqual(updated[: len(initial)], initial)
        self.assertEqual(len(updated), 2)
        self.assertTrue(
            all(
                isinstance(e.payload, DomainFactCommitted)
                and e.payload.fact_type == CATALOG
                for e in updated
            )
        )
        projector = StateProjector()
        before = project_chat_messages(initial, projector.project_visible("s", initial))
        after = project_chat_messages(updated, projector.project_visible("s", updated))
        self.assertEqual(after[: len(before)], before)
        self.assertIn("<capability_catalog>", after[-1]["content"])
        self.assertNotEqual(project_catalog(updated).revision, initial_revision)
        await catalog.sync(runtime, "s")
        self.assertEqual(await runtime.snapshot("s"), updated)

        records[0].description = "first"
        records[0].revision = 1
        await catalog.sync(runtime, "s")
        restored_value = await runtime.snapshot("s")
        self.assertEqual(len(restored_value), 3)
        self.assertEqual(project_catalog(restored_value).revision, initial_revision)
        self.assertEqual(
            len({event.delivery.delivery_id for event in restored_value}),
            3,
        )

        restored_surface = SimpleNamespace(
            apply_catalog=lambda session_id, value: setattr(
                restored_surface, "applied", (session_id, value)
            )
        )
        restored_skills = SimpleNamespace(
            apply_catalog=lambda session_id, value: setattr(
                restored_skills, "applied", (session_id, value)
            )
        )
        restored_clis = SimpleNamespace(
            apply_catalog=lambda session_id, value: setattr(
                restored_clis, "applied", (session_id, value)
            )
        )
        restored = CapabilityCatalog(
            restored_surface,
            restored_skills,
            restored_clis,
            management,
        )
        restored.rehydrate("s", restored_value)
        self.assertEqual(restored_surface.applied[1][0].id, "mcp:a")
        self.assertEqual(restored_skills.applied[1][0].revision, 1)
