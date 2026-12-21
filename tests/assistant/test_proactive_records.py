from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.compact.core import window_preamble
from konden.assistant.context.memory import (
    MemoryContext,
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

    async def test_upgrade_keeps_latest_main_notes_without_publishing_private_fork_notes(self):
        path = self.root / "memory.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version=1")
            db.execute("""CREATE TABLE documents(version INTEGER PRIMARY KEY, owner, name, content,
                        updated_by, source, operation_id, based_on, UNIQUE(source,operation_id))""")
            db.executemany("INSERT INTO documents VALUES (NULL,?,?,?,'main','main',?,0)", [
                ("", "SOUL", "我的兴趣", "soul"), ("", "MEMORY", "旧经验", "old"),
                ("", "MEMORY", "新经验", "new"), ("", "USER", "旧称呼", "user"),
                ("", "USER", "", "clear"), ("main", "ROLE", "职责", "role"),
                ("main", "AGENDA", "等平面图", "agenda"), ("main/a", "ROLE", "私有", "fork"),
            ])
        store = MemoryStore(path)
        expected = "我的兴趣\n\n职责\n\n新经验\n\n等平面图"
        self.assertEqual(store.read().content, expected)
        self.assertIsNone(store.read().ref)
        self.assertEqual(store.origin("D3"), ("main", "new"))
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("main")
        await MemoryContext(store).observe(runtime, "main")
        observations = memory_observations(await runtime.snapshot("main"))
        preamble = window_preamble("交接", 1, None, None, observations, [])
        self.assertIn("等平面图", preamble[-1]["content"])
        self.assertNotIn("私有", preamble[-1]["content"])
        store.update(UpdateMemory(version=store.read().version, content="已处理"),
                     author="self", source="self", operation_id="done")
        self.assertEqual(MemoryStore(path).read().content, "已处理")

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
