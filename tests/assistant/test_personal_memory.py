from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from konden.assistant.assembly import build_assistant_assembly
from konden.assistant.context.memory import (
    PERSONAL_MEMORY,
    MemoryContext,
    memory_observations,
)
from konden.assistant.context.projection import ModelContextProjector
from konden.assistant.personal_memory import (
    READ_PERSONAL_MEMORY,
    UPDATE_PERSONAL_MEMORY,
    PersonalMemoryStore,
    UpdatePersonalMemory,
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
from tests.fixtures.projection import without_tool_bodies
from tests.fixtures.workspaces import workspace_record
from tests.session_scheduler import SettlingScheduler


class PersonalMemoryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "personal_memory.sqlite"
        self.store = PersonalMemoryStore(self.path)
        self.tools = personal_memory_bindings(self.store, "Ada")

    async def update(self, content, version=0, command="write"):
        context = SimpleNamespace(session_id="ada", command_id=command)
        return await self.tools[UPDATE_PERSONAL_MEMORY].handler(context, {"version": version, "content": content})

    async def test_length_limit_rejects_instead_of_truncating_and_empty_clears(self):
        # Chinese, Latin, punctuation, whitespace and line breaks all count.
        content = "约a。 \n" * 40
        saved = await self.update(content)
        self.assertTrue(saved["ok"])
        for too_long in (content + "字", " " * 201):
            result = await self.update(too_long, version=1, command="too-long")
            self.assertEqual(result["code"], "PERSONAL_MEMORY_TOO_LONG")
            self.assertEqual(PersonalMemoryStore(self.path).read().content, content)
        cleared = await self.update("", version=1, command="clear")
        self.assertEqual(cleared["data"]["content"], "")
        self.assertEqual(cleared["data"]["version"], 2)

    async def test_concurrent_sessions_cannot_overwrite_a_change_they_have_not_read(self):
        other = PersonalMemoryStore(self.path)
        with ThreadPoolExecutor(2) as workers:
            jobs = [workers.submit(
                store.update, UpdatePersonalMemory(version=0, content=name),
                author=name, source=f"bot:{name}", operation_id="first",
            ) for store, name in ((self.store, "Ada"), (other, "Lin"))]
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
        read = await personal_memory_bindings(PersonalMemoryStore(self.path), "Lin")[READ_PERSONAL_MEMORY].handler(None, {})
        self.assertEqual(read["data"], {
            "version": 2, "content": "共享资源先协调。", "updated_by": "Ada",
        })

    async def test_observations_are_passive_append_only_and_never_own_current_memory(self):
        observer = MemoryContext(self.store)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("ada")
        await observer.observe(runtime, "ada")
        initial = await runtime.snapshot("ada")
        self.assertEqual(set(memory_observations(initial)), {PERSONAL_MEMORY, PERSONAL_MEMORY})
        self.assertTrue(all(not e.payload.requests_decision for e in initial
                            if isinstance(e.payload, DomainFactCommitted)))
        await observer.observe(runtime, "ada")
        self.assertEqual(await runtime.snapshot("ada"), initial)
        saved = await self.update("先确认共享资源的使用者。")
        self.assertEqual(await runtime.snapshot("ada"), initial)
        self.assertEqual(memory_observations(initial)[PERSONAL_MEMORY]["content"], "")
        # Historical projection has no access to the current memory stores.
        projector = ModelContextProjector(MemoryArtifactGateway())
        def project(events):
            return projector.prepare(events, StateProjector().project_visible("ada", events), "ada").messages
        before = project(initial)
        await observer.observe(runtime, "ada")
        observed = await runtime.snapshot("ada")
        self.assertEqual(observed[:len(initial)], initial)
        self.assertEqual(project(observed)[:len(before)], before)
        self.assertEqual(project(initial), before)
        self.assertEqual(self.store.read().model_dump(), saved["data"])
        self.assertEqual(memory_observations(observed)[PERSONAL_MEMORY], saved["data"])

    async def test_personal_memory_is_scoped_to_directory(self):
        home = KondenHome(Path(self.directory.name))
        ada = home.root / "personal" / "ada"
        lin = home.root / "personal" / "lin"
        personal = personal_memory_store(home, ada)
        tools = personal_memory_bindings(personal, ada.name)
        context = SimpleNamespace(session_id="ada", command_id="personal")
        saved = await tools[UPDATE_PERSONAL_MEMORY].handler(context, {"version": 0, "content": "🐼" * 200})
        self.assertEqual(saved["code"], "PERSONAL_MEMORY_UPDATED")
        self.assertEqual(personal_memory_store(home, ada).read().model_dump(), saved["data"])
        self.assertEqual(personal_memory_store(home, lin).read().content, "")
        self.assertEqual(self.store.read().content, "")
        too_long = await tools[UPDATE_PERSONAL_MEMORY].handler(context, {"version": 1, "content": "字" * 201})
        self.assertEqual(too_long["code"], "PERSONAL_MEMORY_TOO_LONG")
        self.assertEqual(personal.read().model_dump(), saved["data"])
        for name in (READ_PERSONAL_MEMORY, UPDATE_PERSONAL_MEMORY):
            result = await tools[name].handler(context, {"bot": "Lin", "version": 1, "content": "改别人的约束"})
            self.assertEqual(result["code"], "INVALID_ARGUMENT")

    async def test_consecutive_decisions_keep_prefix_through_memory_updates_and_clear(self):
        home = KondenHome(Path(self.directory.name))
        directory = home.root / "personal" / "ada"
        directory.mkdir(parents=True)
        own = personal_memory_store(home, directory)
        own.update(UpdatePersonalMemory(version=0, content="Explain before concluding."),
                   author="user", source="user", operation_id="own")
        requests = []
        journal = MemoryJournal()

        class Llm:
            async def chat(self, messages, model, **kwargs):
                if not any(tool["function"]["name"] == REST for tool in kwargs["tools"]):
                    return LLMCallResult(LLMResponse(), LLMUsage(input_tokens=1, output_tokens=1))
                # Each presented body must already have an exact committed observation.
                events = await journal.snapshot("ada")
                for message in messages:
                    if str(message["content"]).startswith("<working_memory>"):
                        data = json.loads(message["content"].split("\n")[1])
                        assert any(isinstance(e.payload, DomainFactCommitted)
                                   and e.payload.fact_type == data["fact"]
                                   and dict(e.payload.data) == data["data"] for e in events)
                requests.append(messages)
                return LLMCallResult(LLMResponse(calls=(ToolCall(f"rest-{len(requests)}", REST, "{}"),)),
                                     LLMUsage(input_tokens=1, output_tokens=1))

        runtime = AgentRuntime(journal, None, {})
        await runtime.create_session("ada")
        binding = directory_binding(directory)
        await runtime.receive_domain_fact("ada", binding.fact_type, dict(binding.data), source="workspace", delivery_id="directory")
        assembly = await build_assistant_assembly(
            AssistantConfig(model_name="test", compact_threshold_tokens=200000, llm=Llm()),
            lambda *_args: None, journal, session_id="ada", personal_directory=directory, workspace=workspace_record(directory),
            home=home, scheduler_factory=SettlingScheduler,
        )
        decide = assembly.runtime.step_runner._decision_maker.decide
        frames = []

        async def remember_frame(frame):
            frames.append(frame)
            return await decide(frame)

        assembly.runtime.step_runner._decision_maker.decide = remember_frame

        async def turn(text):
            await assembly.runtime.receive_user_message("ada", text, delivery_id=text)
            await assembly.scheduler.wake("ada")
            await assembly.scheduler.join()
            return requests[-1]

        def memories(messages):
            return [m for m in messages if str(m["content"]).startswith("<working_memory>")]

        def assert_prefix(later, earlier):
            self.assertEqual(without_tool_bodies(later[:len(earlier)]), without_tool_bodies(earlier))

        try:
            first = await turn("first")
            second = await turn("second")
            third = await turn("third")
            assert_prefix(second, first)
            assert_prefix(third, second)
            self.assertEqual(len(memories(third)), 1)
            before_update = await journal.snapshot("ada")
            own.update(UpdatePersonalMemory(version=1, content="Conclude before explaining."),
                          author="user", source="user", operation_id="second")
            self.assertEqual(await journal.snapshot("ada"), before_update)
            # Reusing the same frozen decision must not read newer product data.
            await decide(frames[-1])
            self.assertEqual(requests[-1], third)
            changed = await turn("changed")
            assert_prefix(changed, third)
            self.assertEqual(len(memories(changed)), 2)
            self.assertIn("Conclude before explaining.", memories(changed)[-1]["content"])
            self.assertIn("Explain before concluding.", str(changed))
            own.update(UpdatePersonalMemory(version=2, content=""),
                       author="user", source="user", operation_id="clear")
            cleared = await turn("cleared")
            assert_prefix(cleared, changed)
            self.assertEqual(len(memories(cleared)), 3)
            self.assertIn('"content": ""', memories(cleared)[-1]["content"])
            unchanged = await turn("unchanged")
            assert_prefix(unchanged, cleared)
            self.assertEqual(memories(unchanged), memories(cleared))
            observed = memory_observations(await journal.snapshot("ada"))
            self.assertEqual(observed[PERSONAL_MEMORY], own.read().model_dump())
        finally:
            await assembly.scheduler.close()
