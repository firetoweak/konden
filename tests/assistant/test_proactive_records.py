from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.compact.core import window_preamble
from konden.assistant.proactive_records import (
    ProactiveRecords,
    RecordUpdate,
    latest_observation,
    records_message,
)
from konden.assistant.proactive_tools import TOOLSET, ProactiveToolsetProvider
from konden.automation.routines import DELETED, PAUSED_BY_USER, RoutineStore
from konden.runtime import AgentRuntime, ModelDecision
from tests.fixtures.memory_journal import MemoryJournal


class IdleModel:
    async def decide(self, frame):
        return ModelDecision(content="")


class ProactiveRecordsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.records = ProactiveRecords(self.root)
        self.records.initialize()

    async def test_file_is_authority_and_unread_changes_cannot_be_overwritten(self):
        first = self.records.read("role")
        peer = ProactiveRecords(self.root)
        updated = peer.update(RecordUpdate(record="role", version=first["version"], content="用户纠正"))
        peer.initialize()
        self.assertEqual(self.records.read("role")["content"], "用户纠正")
        conflict = self.records.update(RecordUpdate(record="role", version=first["version"], content="旧摘要"))
        self.assertFalse(conflict["ok"])
        self.assertEqual(conflict["data"], updated["data"])
        self.assertEqual(self.records.read("agenda")["content"], "")
        self.assertTrue((self.root / "proactive" / "notes").is_dir())
        Path(first["path"]).write_text("文件编辑", encoding="utf-8")
        self.assertEqual(self.records.read("role")["content"], "文件编辑")

    async def test_main_and_child_observe_changes_once_without_copying_body_or_restoring_old_content(self):
        runtime = AgentRuntime(MemoryJournal(), IdleModel(), {})
        for sid in ("main", "child"):
            await runtime.create_session(sid)
            await self.records.observe(runtime, sid)
            before = await runtime.snapshot(sid)
            await self.records.observe(runtime, sid)
            self.assertEqual(await runtime.snapshot(sid), before)
        old = latest_observation(await runtime.snapshot("main"))
        self.records.update(RecordUpdate(record="role", version=self.records.read("role")["version"], content="新职责"))
        for sid in ("main", "child"):
            await self.records.observe(runtime, sid)
            current = latest_observation(await runtime.snapshot(sid))
            self.assertNotEqual(current, old)
            rendered = records_message(current)["content"]
            self.assertNotIn("新职责", rendered)
            self.assertNotIn("version", rendered)
            self.assertIn("builtin:proactive", rendered)
        preamble = window_preamble("旧交接", 1, None, None, {}, [], old)
        self.assertIn(str(self.records.root).replace("\\", "\\\\"), preamble[-1]["content"])
        self.assertEqual(self.records.read("role")["content"], "新职责")

    async def test_on_demand_tools_share_files_and_reject_invalid_record_names(self):
        provider = ProactiveToolsetProvider(self.records)
        read, update = await provider.load(TOOLSET, "1")
        data = (await read.execute({}))["data"]
        result = await update.execute({"record": "role", "version": data["role"]["version"], "content": "负责跟进"})
        self.assertTrue(result["ok"])
        self.assertEqual(self.records.read("role")["content"], "负责跟进")
        self.assertFalse((await update.execute({"record": "../other", "version": "x", "content": ""}))["ok"])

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
