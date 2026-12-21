from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.compact.core import window_preamble
from konden.assistant.context.memory import (
    MemoryContext,
    memory_message,
    memory_observations,
)
from konden.assistant.memory import MemoryStore, UpdateMemory
from konden.automation.routines import DELETED, PAUSED_BY_USER, RoutineStore
from konden.runtime import AgentRuntime
from tests.fixtures.memory_journal import MemoryJournal


class SessionDocumentsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    async def test_import_once_private_agenda_on_demand_and_role_after_compaction(self):
        store = MemoryStore(self.root / "memory.sqlite")
        folder = self.root / "proactive"
        folder.mkdir()
        (folder / "role.md").write_text("旧职责", encoding="utf8")
        store.import_records("main", self.root)
        for doc, text in (("ROLE", "新职责"), ("AGENDA", "未完事项")):
            change = UpdateMemory(document=doc, version=store.read(doc, "main").version, content=text)
            store.update(change, author="main", source="main", operation_id=doc)
            self.assertEqual(store.read(doc, "main/child").content, "")
        store.import_records("main", self.root)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("main")
        await MemoryContext(store).observe(runtime, "main")
        observations = memory_observations(await runtime.snapshot("main"))
        preamble = str(window_preamble("交接", 1, None, None, observations, []))
        self.assertIn("新职责", preamble)
        self.assertNotIn("未完事项", preamble)
        self.assertIn("AGENDA", preamble)
        agenda = memory_message("agent.agenda", observations["agent.agenda"])["content"]
        self.assertIn("read_personal_memory", agenda)
        self.assertNotIn('"version"', agenda)
        self.assertNotIn('"ref"', agenda)
        self.assertIn("version", observations["agent.agenda"])
        self.assertEqual(store.read("AGENDA", "main").content, "未完事项")

    async def test_default_review_preserves_user_pause_rename_and_deletion_on_restart(self):
        path = self.root / "routines.sqlite"
        store = RoutineStore(path)
        arguments = {"name": "每日工作回顾", "intent": "回顾", "schedule": "15 8 * * *"}
        store.ensure_default("default", "bot", **arguments)
        store.save("rename", "bot", routine_id="default", name="我的回顾", intent="我的要求", schedule="0 10 * * *")
        store.set_state_by_user("default", PAUSED_BY_USER)
        RoutineStore(path).ensure_default("default", "bot", **arguments)
        routine, = store.list("bot")
        self.assertEqual((routine.name, routine.schedule, routine.state), ("我的回顾", "0 10 * * *", PAUSED_BY_USER))
        store.set_state_by_user("default", DELETED)
        RoutineStore(path).ensure_default("default", "bot", **arguments)
        self.assertEqual(store.list("bot"), ())
        store.save("existing", "old", routine_id=None, **arguments)
        store.set_state_by_user("existing", DELETED)
        adopted = store.ensure_default("old-default", "old", **arguments)
        self.assertEqual(adopted["routine_id"], "existing")
        self.assertEqual(store.list("old"), ())
