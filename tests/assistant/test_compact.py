from __future__ import annotations

import asyncio
from contextlib import closing
from functools import partial
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
import pytest

from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.attachments import AttachmentGateway
from konden.assistant.compact.core import (
    WINDOW,
)
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.personal_memory import UpdatePersonalMemory, personal_memory_store
from konden.assistant.shared_memory import SharedMemoryStore, UpdateSharedMemory
from konden.assistant.subtasks import DelegateIntent, task_fact_arguments
from konden.filesystem.registry import WorkspaceRegistry
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted, SqliteJournal, StepCommitted
from tests.fixtures.bots import bot_journal
from tests.fixtures.compact_worker import (
    HANDOFF,
    CompactLlm,
    child_config_for,
    config_for,
)
from tests.fixtures.projection import without_tool_bodies

pytestmark = pytest.mark.process


async def until(predicate, timeout=45):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


class CompactTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.root = (Path(self.temp.name) / "project").resolve()
        self.root.mkdir()
        self.home = KondenHome(Path(self.temp.name) / "home")
        self.store = SessionStore(self.home.runtime_sessions_root)
        self.workspace = WorkspaceRegistry.load(
            self.home.workspaces_path
        ).register_path(self.root)
        self.outputs = []
        self.host = self.new_host()

    def new_host(self):
        return HostSupervisor(
            self.store,
            partial(config_for, self.root),
            self.home,
            lambda sid, _output_id, text: self.outputs.append((sid, text)),
            llm=CompactLlm(self.root),
        )

    async def asyncTearDown(self):
        await self.host.close()
        self.temp.cleanup()

    async def start(self):
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host.receive_user_message(
            "chat", " history" * 31000, delivery_id="first"
        )
        await until(
            lambda: (self.root / "compact_started").exists() and len(self.outputs) == 1
        )

    async def test_memory_observations_keep_order_and_prefix_after_rollover(self):
        def request_for(user_text):
            lines = (self.root / "requests.jsonl").read_text(encoding="utf-8").splitlines()
            return next(messages for messages in map(json.loads, reversed(lines))
                        if any(m["role"] == "user" and m["content"] == user_text for m in messages))

        memory = SharedMemoryStore(self.home.state_root / "shared_memory.sqlite")
        memory.update(UpdateSharedMemory(version=0, content="旧的团队约定"),
                      author="Lin", source="bot:lin", operation_id="before")
        ada = await self.host.create_agent(name="Ada")
        await self.host.wait_quiescent(ada.session_id)
        # The next turn checks the context usage recorded by the silent first turn.
        await self.host.receive_user_message(ada.session_id, "核对团队约定。", delivery_id="before-rollover")
        await until(lambda: (self.root / "compact_started").exists())
        personal_memory_store(self.home, ada).update(
            UpdatePersonalMemory(version=0, content="先给判断，再解释取舍。"),
            author="用户", source="user", operation_id="personal-during",
        )
        memory.update(UpdateSharedMemory(version=1, content="最新团队约定：共享资源先协调。"),
                      author="Lin", source="bot:lin", operation_id="during")
        await self.host.receive_user_message(ada.session_id, "TAIL_KEEP", delivery_id="tail")
        await self.host.wait_quiescent(ada.session_id)
        (self.root / "release_compact").touch()
        await until(lambda: self.host.conversation_status(ada.session_id).compact_count == 1)
        await self.host.receive_user_message(ada.session_id, "压缩后继续。", delivery_id="after")
        await self.host.wait_quiescent(ada.session_id)
        first_after = request_for("压缩后继续。")
        shown = json.dumps(first_after, ensure_ascii=False)
        self.assertIn("最新团队约定：共享资源先协调。", shown)
        self.assertIn("<working_memory>", shown)
        self.assertIn("先给判断，再解释取舍。", shown)
        self.assertEqual(shown.count("旧的团队约定"), 1)
        # P's baseline precedes (P,Q] updates; each full body occurs once.
        self.assertLess(shown.index("旧的团队约定"), shown.index("最新团队约定：共享资源先协调。"))
        self.assertEqual(shown.count("最新团队约定：共享资源先协调。"), 1)
        self.assertEqual(shown.count("先给判断，再解释取舍。"), 1)
        await self.host.receive_user_message(ada.session_id, "换窗后第二轮。", delivery_id="after-second")
        await self.host.wait_quiescent(ada.session_id)
        second_after = request_for("换窗后第二轮。")
        self.assertEqual(without_tool_bodies(second_after[:len(first_after)]), without_tool_bodies(first_after))
        personal_memory_store(self.home, ada).update(
            UpdatePersonalMemory(version=1, content=""),
            author="用户", source="user", operation_id="clear-after",
        )
        await self.host.receive_user_message(ada.session_id, "清空后继续。", delivery_id="after-clear")
        await self.host.wait_quiescent(ada.session_id)
        after_clear = request_for("清空后继续。")
        self.assertEqual(without_tool_bodies(after_clear[:len(second_after)]), without_tool_bodies(second_after))
        latest = after_clear[-1]["content"]
        self.assertIn('"content": ""', latest)
        snapshot = await self.host.request("compact_snapshot", ada.session_id, {})
        inherited = FileArtifactGateway(self.store.root).for_session(ada.session_id).read(snapshot["inherited"], 0, 1000000).content
        self.assertIn("<working_memory>", inherited)
        self.assertIn("最新团队约定：共享资源先协调。", inherited)
        frozen = json.loads((self.root / "handoff_request.json").read_text(encoding="utf-8"))["messages"]
        self.assertIn("旧的团队约定", str(frozen))
        self.assertNotIn("最新团队约定：共享资源先协调。", str(frozen))
        self.assertNotIn("先给判断，再解释取舍。", str(frozen))
        self.assertTrue(self.host.failures.empty())

    async def test_background_rollover_preserves_session_tail_and_delivery_identity(
        self,
    ):
        self.host.config_factory = partial(config_for, self.root, reasoning_effort="high")
        await self.start()
        job = self.host.compact.store.job("chat")
        material = json.loads(job["bundle"])
        frozen = json.loads(
            FileArtifactGateway(self.store.root)
            .for_session("chat")
            .read(material["inherited"], 0, 1000000)
            .content
        )
        request = json.loads(
            (self.root / "handoff_request.json").read_text(encoding="utf-8")
        )
        self.assertEqual(request["tools"], frozen["tools"])
        self.assertEqual(frozen["reasoning_effort"], "high")
        self.assertEqual(request["reasoning_effort"], frozen["reasoning_effort"])
        self.assertEqual(
            request["messages"][: len(frozen["messages"])], frozen["messages"]
        )
        self.assertNotIn("submit_handoff", str(request["tools"]))
        await self.host.receive_user_message("chat", "TAIL_KEEP", delivery_id="tail")
        await until(lambda: len(self.outputs) == 2)
        (self.root / "release_compact").touch()
        await until(lambda: self.host.conversation_status("chat").compact_count == 1)
        await until(lambda: not self.host.workers and not self.host.watchers)
        self.assertTrue(self.host.failures.empty())
        self.assertEqual(len(self.outputs), 2)
        self.assertEqual(self.host.conversation_status("chat").session_id, "chat")
        events = await SqliteJournal(self.store.require("chat")).snapshot("chat")
        windows = [
            e
            for e in events
            if isinstance(e.payload, DomainFactCommitted)
            and e.payload.fact_type == WINDOW
        ]
        self.assertEqual(len(windows), 1)
        await self.host.receive_user_message("chat", "TAIL_KEEP", delivery_id="tail")
        await self.host.close()
        self.host = self.new_host()
        await self.host.receive_user_message("chat", "继续", delivery_id="next")
        await until(lambda: len(self.outputs) == 3)
        requests = [
            json.loads(line)
            for line in (self.root / "requests.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        last = json.dumps(requests[-1], ensure_ascii=False)
        self.assertIn("TAIL_KEEP", last)
        self.assertTrue(any(HANDOFF in str(message["content"]) for message in requests[-1]))
        self.assertNotIn(" history" * 100, last)
        after = await SqliteJournal(self.store.require("chat")).snapshot("chat")
        self.assertEqual(after[: len(events)], events)

    async def test_failure_keeps_old_window_and_does_not_restart(self):
        (self.root / "fail_compact").touch()
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host.receive_user_message(
            "chat", " history" * 31000, delivery_id="first"
        )
        await until(
            lambda: self.host.conversation_status("chat").compact_phase == "failed"
        )
        await self.host.receive_user_message("chat", "继续", delivery_id="next")
        await until(lambda: len(self.outputs) == 2)
        self.assertEqual(self.host.conversation_status("chat").compact_count, 0)

    async def test_prepared_publication_is_recovered_without_new_session(self):
        await self.start()
        job = self.host.compact.store.job("chat")
        self.host.compact.store.finish(job["reader"], HANDOFF)
        snap = await self.host.request("compact_snapshot", "chat", {})
        self.host.compact.prepare_window(self.host.compact.store.job("chat"), snap)
        await self.host.close()
        self.host = self.new_host()
        await self.host.receive_user_message("chat", "恢复", delivery_id="recovered")
        await until(lambda: len(self.outputs) == 2)
        self.assertEqual(self.host.conversation_status("chat").compact_count, 1)
        self.assertEqual(self.host.conversation_status("chat").session_id, "chat")

    async def test_multiturn_reading_finishes_without_changing_tools(self):
        (self.root / "read_compact").touch()
        (self.root / "release_compact").touch()
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host.receive_user_message(
            "chat", " history" * 31000, delivery_id="first"
        )
        await until(lambda: self.host.conversation_status("chat").compact_count == 1)
        with closing(self.host.compact.store.connect()) as db:
            job = dict(db.execute("SELECT * FROM compactions").fetchone())
        events = await SqliteJournal(self.store.require(job["reader"])).snapshot(
            job["reader"]
        )
        self.assertEqual(sum(isinstance(e.payload, StepCommitted) for e in events), 3)
        self.assertTrue(self.host.failures.empty())

    async def test_repeated_reads_are_reminded_and_can_complete(self):
        (self.root / "repeat_reads").touch()
        (self.root / "release_compact").touch()
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host.receive_user_message(
            "chat", " history" * 31000, delivery_id="first"
        )
        await until(lambda: self.host.conversation_status("chat").compact_count == 1)
        with closing(self.host.compact.store.connect()) as db:
            job = dict(db.execute("SELECT * FROM compactions").fetchone())
        events = await SqliteJournal(self.store.require(job["reader"])).snapshot(job["reader"])
        steps = [e.payload for e in events if isinstance(e.payload, StepCommitted)]
        self.assertEqual(len(steps), 11)
        notices = [s.decision_metadata["loop_guard_notice"] for s in steps if "loop_guard_notice" in s.decision_metadata]
        self.assertEqual(len(notices), 3)
        self.assertTrue(all(n["evidence"][0]["new_count"] == 3 for n in notices))
        self.assertTrue(self.host.failures.empty())

    async def test_handoff_reads_frozen_prefix_attachments_from_source(self):
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        buffer = BytesIO()
        Image.new("RGB", (8, 8), "red").save(buffer, format="PNG")
        ref = (
            AttachmentGateway(self.store.root)
            .for_session("chat")
            .save_image(buffer.getvalue(), "image/png")
        )
        await self.host.receive_user_message(
            "chat",
            " history" * 31000,
            delivery_id="first",
            artifact_refs=(ref.attachment_id,),
        )
        await until(lambda: (self.root / "compact_started").exists())
        (self.root / "release_compact").touch()
        await until(lambda: self.host.conversation_status("chat").compact_count == 1)
        self.assertTrue(self.host.failures.empty())

    async def test_visible_write_schema_does_not_authorize_handoff_execution(self):
        (self.root / "write_compact").touch()
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host.receive_user_message(
            "chat", " history" * 31000, delivery_id="first"
        )
        await until(
            lambda: self.host.conversation_status("chat").compact_phase == "failed"
        )
        self.assertFalse((self.root / "forbidden.txt").exists())
        self.assertEqual(self.host.conversation_status("chat").compact_count, 0)

    async def start_child(self, task):
        child = "chat/sub-child"
        (self.root / "input.txt").write_text("evidence", encoding="utf-8")
        self.host.config_factory = partial(child_config_for, self.root)
        self.host.llm = child_config_for(self.root).llm
        await self.host.store.create("chat", directory=self.root)
        await bot_journal(self.store.journal("chat"), "chat", self.root)
        await self.host._route(
            "create_child", child,
            task_fact_arguments(DelegateIntent("child", "chat", child, task)),
        )
        await self.host.resume(child)
        return child

    async def test_child_rollover_keeps_conversation_open_and_delivers_reply(self):
        (self.root / "hold_child").touch()
        child = await self.start_child(" history" * 2800)
        await until(lambda: (self.root / "compact_started").exists())
        (self.root / "release_compact").touch()
        await until(lambda: self.host.conversation_status(child).compact_phase == "ready")
        (self.root / "release_child").touch()
        await until(lambda: self.host.conversation_status(child).compact_count == 1)
        await until(lambda: child not in self.host.workers)
        child_events = await SqliteJournal(self.store.require(child)).snapshot(child)
        parent_events = await SqliteJournal(self.store.require("chat")).snapshot("chat")
        self.assertEqual(sum(
            isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == WINDOW
            for e in child_events
        ), 1)
        self.assertEqual(sum(
            isinstance(e.payload, DomainFactCommitted)
            and e.payload.fact_type == "subtask.reply"
            and e.payload.data["text"] == "已完成子任务"
            for e in parent_events
        ), 1)
        self.assertTrue(all(sid != child for sid, _ in self.outputs))

    async def test_child_return_retires_unpublished_handoff(self):
        (self.root / "hold_child").touch()
        child = await self.start_child(" history" * 2800)
        await until(lambda: (self.root / "compact_started").exists())
        job = self.host.compact.store.job(child)
        await self.host._route("reclaim_child", child, {"parent_session_id": "chat", "reason": "测试结束协作"})
        await until(lambda: self.host.compact.store.reader_job(job["reader"])["published"] == 2)
        (self.root / "release_compact").touch()
        await until(lambda: job["reader"] not in self.host.workers)
        # Simulate a restart after subtask.return was committed but before job retirement.
        with closing(self.host.compact.store.connect()) as db, db:
            db.execute("UPDATE compactions SET published=0 WHERE reader=?", (job["reader"],))
        await self.host.compact.application("view", child, {})
        child_events = await SqliteJournal(self.store.require(child)).snapshot(child)
        self.assertFalse(any(
            isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == WINDOW
            for e in child_events
        ))
        self.assertEqual(self.host.conversation_status(child).compact_count, 0)
        self.assertEqual(self.host.compact.store.reader_job(job["reader"])["published"], 2)

    async def test_child_large_context_can_reply_without_local_budget_failure(self):
        (self.root / "release_compact").touch()
        await self.start_child(" history" * 4000)
        async with asyncio.timeout(45):
            while True:
                parent_events = await SqliteJournal(self.store.require("chat")).snapshot("chat")
                failures = [
                    e.payload.data["text"]
                    for e in parent_events
                    if isinstance(e.payload, DomainFactCommitted)
                    and e.payload.fact_type == "subtask.reply"
                ]
                if failures:
                    break
                await asyncio.sleep(0.05)
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0], "已完成子任务")
