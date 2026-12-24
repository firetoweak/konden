from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.context.memory import (
    PERSONAL_MEMORY,
    SOUL,
    MemoryContext,
    memory_observations,
)
from konden.assistant.context.projection import ModelContextProjector
from konden.assistant.experience import DIRECTORY, READ
from konden.assistant.host.session_store import SessionStore
from konden.assistant.memory import LIMIT, MemoryStore, UpdateMemory, token_count
from konden.assistant.personal_memory import (
    PERSONAL_MEMORY_SCHEMAS,
    READ_PERSONAL_MEMORY,
    SELF_MEMORY_SCHEMAS,
    UPDATE_PERSONAL_MEMORY,
    UPDATE_SOUL,
    delegated_memory_schemas,
    personal_memory_bindings,
    personal_memory_store,
)
from konden.assistant.rest import REST
from konden.assistant.workspaces import directory_binding
from konden.config import AssistantConfig
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.paths import KondenHome
from konden.runtime import AgentRuntime, DomainFactCommitted, StateProjector
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.workspaces import workspace_record
from tests.session_scheduler import SettlingScheduler


class PersonalMemoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "personal_memory.sqlite"
        self.store = MemoryStore(self.path)
        self.tools = personal_memory_bindings(self.store, "main", None)

    async def update(self, content, version=0, command="write"):
        context = SimpleNamespace(session_id="main", command_id=command)
        return await self.tools[UPDATE_PERSONAL_MEMORY].handler(context, {"version": version, "content": content})

    async def test_length_limit_rejects_instead_of_truncating_and_empty_clears(self):
        content = " a" * LIMIT
        saved = await self.update(content)
        self.assertTrue(saved["ok"])
        self.assertEqual(token_count(saved["data"]["content"]), LIMIT)
        rejected = await self.update(content + " a", version=1, command="too-long")
        self.assertEqual(rejected["data"]["over"], 1)
        self.assertEqual(self.store.read().model_dump(), saved["data"])
        cleared = await self.update("", version=1, command="clear")
        self.assertEqual(cleared["data"]["content"], "")
        self.assertEqual(cleared["data"]["version"], 2)
        self.assertEqual(MemoryStore(self.path).read().content, "")

    async def test_concurrent_sessions_cannot_overwrite_a_change_they_have_not_read(self):
        other = MemoryStore(self.path)
        with ThreadPoolExecutor(2) as workers:
            jobs = [workers.submit(
                store.update, UpdateMemory(version=0, content=name),
                author=name, source=f"bot:{name}", operation_id="first",
            ) for store, name in ((self.store, "main"), (other, "self"))]
            results = [job.result() for job in jobs]
        winner, = [result for result in results if result["ok"]]
        loser, = [result for result in results if not result["ok"]]
        self.assertEqual(loser["code"], "PERSONAL_MEMORY_CHANGED")
        self.assertEqual(loser["data"], winner["data"])
        self.assertEqual(other.read().model_dump(), winner["data"])

    async def test_repeating_a_committed_update_keeps_its_result_and_provenance(self):
        saved = await self.update("服务归属不明时先找同事确认。")
        await self.update("共享资源先协调。", version=1, command="second")
        self.assertEqual(await self.update("服务归属不明时先找同事确认。"), saved)
        read = await personal_memory_bindings(MemoryStore(self.path), "main", None)[READ_PERSONAL_MEMORY].handler(None, {})
        self.assertEqual(read["data"], {
            "document": "MEMORY", "ref": "D2", "version": 2, "content": "共享资源先协调。", "updated_by": "main",
        })

    async def test_soul_is_shared_but_only_self_can_edit_or_request_it(self):
        observer = MemoryContext(self.store)
        runtimes = {}
        for identity, schemas in (("main", PERSONAL_MEMORY_SCHEMAS), ("self", SELF_MEMORY_SCHEMAS),
                                  ("main/a", delegated_memory_schemas())):
            tools = personal_memory_bindings(self.store, identity, None)
            self.assertEqual(set(tools), {schema["function"]["name"] for schema in schemas})
            if identity != "self":
                self.assertNotIn(UPDATE_SOUL, tools)
                rejected = await tools[READ_PERSONAL_MEMORY].handler(None, {"document": "SOUL"})
                self.assertEqual(rejected["code"], "INVALID_ARGUMENT")
                denied = self.store.update(UpdateMemory(version=0, content="替换"), author=identity,
                                           source=identity, operation_id="replace", document="SOUL")
                self.assertEqual(denied["code"], "READ_ONLY")
            runtime = runtimes[identity] = AgentRuntime(MemoryJournal(), None, {})
            await runtime.create_session(identity)
            await observer.observe(runtime, identity)
        tools = personal_memory_bindings(self.store, "self", None)
        context = SimpleNamespace(command_id="replace")
        change = {"version": 0, "content": "我喜欢植物。"}
        saved = await tools[UPDATE_SOUL].handler(context, change)
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["data"]["document"], "SOUL")
        memory = await self.update("用户在读一本书。")
        self.assertTrue(memory["ok"])
        self.assertNotEqual(saved["data"]["ref"], memory["data"]["ref"])
        self.assertEqual(await tools[UPDATE_SOUL].handler(context, change), saved)
        self.assertEqual(MemoryStore(self.path).committed("self", "replace").model_dump(), saved["data"])
        self.assertEqual((await tools[READ_PERSONAL_MEMORY].handler(None, {"document": "SOUL"}))["data"], saved["data"])
        stale = await tools[UPDATE_SOUL].handler(SimpleNamespace(command_id="late"), change)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["data"], saved["data"])
        for identity, runtime in runtimes.items():
            await observer.observe(runtime, identity)
            events = await runtime.snapshot(identity)
            observed = memory_observations(events)
            self.assertEqual(observed[SOUL], saved["data"])
            if identity == "main/a":
                self.assertFalse(any(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == PERSONAL_MEMORY
                                     for e in events))
            else:
                self.assertEqual(observed[PERSONAL_MEMORY], memory["data"])

    async def test_delegates_can_lookup_other_sessions_but_only_self_gets_new_directory(self):
        sessions = SessionStore(self.path.parent / "sessions")
        await sessions.create("main")
        await sessions.create("self")
        runtime = AgentRuntime(sessions.journal("main"), None, {})
        await runtime.receive_user_message("main", "兰花", delivery_id="flower")
        await MemoryContext(self.store).observe(runtime, "main")
        for identity in ("main", "main/a"):
            lookup = personal_memory_bindings(self.store, identity, sessions)[READ].handler
            self.assertEqual((await lookup(None, {}))["code"], "INVALID_ARGUMENT")
            result = await lookup(None, {"session": "main"})
            self.assertEqual([item["text"] for item in result["data"]["records"]], ["兰花"])
        lookup = personal_memory_bindings(self.store, "self", sessions)[READ].handler
        self.assertEqual((await lookup(None, {}))["code"], DIRECTORY)
        user = self.store.update(UpdateMemory(version=0, content="用户编辑"), author="user",
                                 source="user", operation_id="user-edit")
        self.assertEqual((await lookup(None, {"ref": user["data"]["ref"]}))["code"], "NO_SESSION")

    async def test_observations_are_passive_append_only_and_never_own_current_memory(self):
        observer = MemoryContext(self.store)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("main")
        await observer.observe(runtime, "main")
        initial = await runtime.snapshot("main")
        self.assertEqual(set(memory_observations(initial)), {SOUL, PERSONAL_MEMORY})
        self.assertTrue(all(not e.payload.requests_decision for e in initial
                            if isinstance(e.payload, DomainFactCommitted)))
        await observer.observe(runtime, "main")
        self.assertEqual(await runtime.snapshot("main"), initial)
        saved = await self.update("先确认共享资源的使用者。")
        self.assertEqual(await runtime.snapshot("main"), initial)
        self.assertIn("我是 Konden", memory_observations(initial)[SOUL]["content"])
        self.assertEqual(memory_observations(initial)[PERSONAL_MEMORY]["content"], "")
        # Historical projection has no access to the current memory stores.
        projector = ModelContextProjector(MemoryArtifactGateway())
        def project(events):
            return projector.prepare(events, StateProjector().project_visible("main", events), "main").messages
        before = project(initial)
        await observer.observe(runtime, "main")
        observed = await runtime.snapshot("main")
        self.assertEqual(observed[:len(initial)], initial)
        self.assertEqual(project(observed)[:len(before)], before)
        self.assertEqual(project(initial), before)
        self.assertEqual(self.store.read().model_dump(), saved["data"])
        self.assertEqual(memory_observations(observed)[PERSONAL_MEMORY], saved["data"])

    async def test_markdown_is_exact_and_revision_source_is_separate(self):
        body = "# 示例\n\n    a\n    a\n"
        saved = await self.update(body)
        self.assertEqual(saved["data"]["content"], body)
        self.assertEqual(self.store.origin(saved["data"]["ref"]), ("main", "write"))
        fork = personal_memory_bindings(self.store, "main/child", None)
        read = await fork[READ_PERSONAL_MEMORY].handler(None, {})
        self.assertEqual(read["data"], saved["data"])
        self.assertNotIn(UPDATE_PERSONAL_MEMORY, fork)
        denied = self.store.update(UpdateMemory(version=1, content="shared"), author="main/child",
                                   source="main/child", operation_id="write")
        self.assertEqual(denied["code"], "READ_ONLY")
        self.assertEqual(self.store.read().content, body)

    async def test_consecutive_decisions_keep_prefix_through_memory_updates_and_clear(self):
        home = KondenHome(Path(self.directory.name))
        directory = home.root / "personal" / "main"
        directory.mkdir(parents=True)
        own = personal_memory_store(home)
        own.update(UpdateMemory(version=0, content="Explain before concluding."),
                   author="main", source="main", operation_id="own")
        requests = []
        journal = MemoryJournal()

        class Llm:
            async def chat(self, messages, model, **kwargs):
                if not any(tool["function"]["name"] == REST for tool in kwargs["tools"]):
                    return LLMCallResult(LLMResponse(), LLMUsage(input_tokens=1, output_tokens=1))
                # Each presented body must already have an exact committed observation.
                events = await journal.snapshot("main")
                for message in messages:
                    if str(message["content"]).startswith("<working_memory>"):
                        data = json.loads(message["content"].split("\n")[1])
                        observations = [dict(e.payload.data) for e in events if isinstance(e.payload, DomainFactCommitted)
                                        and e.payload.fact_type == data["fact"]]
                        assert data["data"] in observations
                requests.append(messages)
                return LLMCallResult(LLMResponse(calls=(ToolCall(f"rest-{len(requests)}", REST, "{}"),)),
                                     LLMUsage(input_tokens=1, output_tokens=1))

        runtime = AgentRuntime(journal, None, {})
        await runtime.create_session("main")
        binding = directory_binding(directory)
        await runtime.receive_domain_fact("main", binding.fact_type, dict(binding.data), source="workspace", delivery_id="directory")
        assembly = await build_assistant_assembly(
            AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=Llm()),
            lambda *_args: None, journal, session_id="main", personal_directory=directory, workspace=workspace_record(directory),
            home=home, scheduler_factory=SettlingScheduler,
        )
        decide = assembly.runtime.step_runner._decision_maker.decide
        frames = []

        async def remember_frame(frame):
            frames.append(frame)
            return await decide(frame)

        assembly.runtime.step_runner._decision_maker.decide = remember_frame

        async def turn(text):
            await assembly.runtime.receive_user_message("main", text, delivery_id=text)
            await assembly.scheduler.wake("main")
            await assembly.scheduler.join()
            return requests[-1]

        def memories(messages):
            return [m for m in messages if str(m["content"]).startswith("<working_memory>")]

        def assert_prefix(later, earlier):
            self.assertEqual(later[:len(earlier)], earlier)

        try:
            now = datetime(2026, 12, 23, 9, 2, 38, tzinfo=UTC)
            with patch("konden.assistant.decision.local_now", return_value=now) as clock:
                first = await turn("first")
                clock.return_value = now + timedelta(minutes=2)
                second = await turn("second")
            self.assertEqual(first[-1]["content"], "<current_time>2026-12-23T09:02:38+00:00</current_time>")
            self.assertEqual(second[-1]["content"], "<current_time>2026-12-23T09:04:38+00:00</current_time>")
            third = await turn("third")
            assert_prefix(second, first)
            assert_prefix(third, second)
            self.assertEqual(len(memories(third)), 1)
            before_update = await journal.snapshot("main")
            own.update(UpdateMemory(version=1, content="Conclude before explaining."),
                          author="main", source="main", operation_id="second")
            self.assertEqual(await journal.snapshot("main"), before_update)
            # Reusing the same frozen decision must not read newer product data.
            await decide(frames[-1])
            self.assertEqual(requests[-1][:-1], third[:-1])  # Only the new decision's clock can change.
            changed = await turn("changed")
            assert_prefix(changed, third)
            self.assertEqual(len(memories(changed)), 2)
            self.assertIn("Conclude before explaining.", memories(changed)[-1]["content"])
            self.assertIn("Explain before concluding.", str(changed))
            own.update(UpdateMemory(version=2, content=""),
                       author="main", source="main", operation_id="clear")
            cleared = await turn("cleared")
            assert_prefix(cleared, changed)
            self.assertEqual(len(memories(cleared)), 3)
            self.assertIn('"content": ""', memories(cleared)[-1]["content"])
            unchanged = await turn("unchanged")
            assert_prefix(unchanged, cleared)
            self.assertEqual(memories(unchanged), memories(cleared))
            observed = memory_observations(await journal.snapshot("main"))
            self.assertEqual(observed[PERSONAL_MEMORY], own.read().model_dump())
        finally:
            await assembly.scheduler.close()
