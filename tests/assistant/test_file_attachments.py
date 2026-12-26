from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.attachments import (
    MAX_SOURCE_BYTES,
    AttachmentGateway,
    AttachmentRejected,
)
from konden.assistant.builtin_tools import build_builtin_tools
from konden.assistant.host.session_store import SessionStore
from konden.filesystem import FileWorkspace
from konden.runtime import AgentRuntime, StateProjector
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.projection import project_chat_messages


def _save(store, data: bytes, name: str):
    return store.save_file_stream(BytesIO(data), name)


class FileAttachmentsTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_committed_files_enter_materials_and_conversation(self):
        with TemporaryDirectory() as directory:
            store = AttachmentGateway(Path(directory)).for_session("session")
            sent = _save(store, b"original", "中文报告.docx")
            staged = _save(store, b"draft", "中文报告.docx")
            self.assertNotEqual(sent.attachment_id, staged.attachment_id)
            self.assertFalse(store.files.materials.exists())
            runtime = AgentRuntime(MemoryJournal(), ScriptedDecisionMaker(()), {}, SequentialIds())
            await runtime.receive_user_message(
                "session", "分析 [File #1]", delivery_id="user", artifact_refs=(sent.attachment_id,),
            )
            events = await runtime.snapshot("session")
            state = StateProjector().project_visible("session", events)
            messages = project_chat_messages(events, state, "sys", attachments=store)
            self.assertIn(sent.attachment_id, messages[2]["content"])
            self.assertNotIn(staged.attachment_id, json.dumps(messages))
            self.assertEqual(len(tuple(store.files.materials.iterdir())), 1)
            self.assertEqual(store.files.materialize(sent.attachment_id).read_bytes(), b"original")

    async def test_file_tools_read_materials_but_write_only_workspace_copy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "workspace"
            task.mkdir()
            store = AttachmentGateway(root / "sessions").for_session("session")
            ref = _save(store, b"original", "notes.txt")
            material = store.files.materialize(ref.attachment_id)
            runner = await build_builtin_tools(
                FileWorkspace(task),
                materials_root=store.files.materials,
            )
            read = await runner.execute("read_file", {"path": str(material)})
            self.assertTrue(read["ok"])
            self.assertEqual(read["data"]["path"], str(material.resolve()))
            write = await runner.execute("write_file", {"path": str(material), "content": "changed"})
            self.assertEqual(write["code"], "ENVIRONMENT_PERMISSION_DENIED")
            copied = task / ref.name
            copied.write_bytes(material.read_bytes())
            write = await runner.execute("write_file", {"path": str(copied), "content": "changed", "overwrite": True})
            self.assertTrue(write["ok"])
            self.assertEqual(copied.read_text(), "changed")
            self.assertEqual(store.read(ref.attachment_id), b"original")
            self.assertEqual(material.read_bytes(), b"original")

    async def test_path_admit_does_not_copy_and_materializes_via_pointer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            live = root / "growing.log"
            live.write_bytes(b"head\n")
            sessions = SessionStore(root / "sessions")
            await sessions.create("source", directory=root)
            gateway = AttachmentGateway(sessions.root)
            source = gateway.for_session("source")
            ref = source.save_file_path(live)
            self.assertEqual(ref.size, 5)
            copied = (
                source.files.originals
                / ref.attachment_id.removeprefix("file:")
                / live.name
            )
            self.assertFalse(copied.exists())
            self.assertEqual(source.path(ref.attachment_id), live.resolve())
            live.write_bytes(b"head\nmore\n")
            self.assertEqual(source.files.describe(ref.attachment_id).size, live.stat().st_size)
            self.assertEqual(source.files.materialize(ref.attachment_id).read_bytes(), live.read_bytes())

    async def test_short_attachment_names_still_fit_under_a_deep_data_root(self):
        # On Windows a second UUID below the attachment ID used to push staging past MAX_PATH.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = AttachmentGateway(root / ("d" * max(1, 107 - len(str(root))))).for_session("main")
            chunks = iter([b"web", b""])

            async def read(_size):
                return next(chunks)

            for ref, content in [
                (_save(store, b"worker", "proof.txt"), b"worker"),
                (await store.save_file_upload(read, "draft.txt"), b"web"),
            ]:
                self.assertEqual(store.files.materialize(ref.attachment_id).read_bytes(), content)

    async def test_analysis_files_ignore_image_byte_cap(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store = AttachmentGateway(root / "sessions").for_session("session")
            blob = root / "big.bin"
            blob.write_bytes(b"head\n")
            os.truncate(blob, MAX_SOURCE_BYTES + 8)
            with blob.open("rb") as handle:
                streamed = store.save_file_stream(handle, "big.bin")
            mounted = store.save_file_path(blob)
            self.assertGreater(streamed.size, MAX_SOURCE_BYTES)
            self.assertGreater(mounted.size, MAX_SOURCE_BYTES)
            material = store.files.materialize(mounted.attachment_id)
            with material.open("rb") as handle:
                self.assertEqual(handle.read(5), b"head\n")
            original = store.path(streamed.attachment_id)
            linked = store.files.materialize(streamed.attachment_id)
            if original.stat().st_nlink > 1:
                self.assertEqual(original.stat().st_ino, linked.stat().st_ino)

    async def test_bad_external_names_are_rejected_and_missing_originals_propagate(self):
        with TemporaryDirectory() as directory:
            store = AttachmentGateway(Path(directory)).for_session("session")
            for name in ("../outside.txt", "folder/file", "folder\\file", "..", ""):
                with self.subTest(name=name), self.assertRaises(AttachmentRejected):
                    _save(store, b"data", name)
            ref = _save(store, b"", "empty.txt")
            self.assertEqual(ref.size, 0)
            store.path(ref.attachment_id).unlink()
            with self.assertRaisesRegex(ValueError, "只能包含一个文件"):
                store.files.materialize(ref.attachment_id)
            with self.assertRaises(AttachmentRejected):
                store.save_file_path(Path(directory) / "missing.bin")

    async def test_snapshot_output_accepts_relative_and_outside_absolute_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / "workspace"
            outside = root / "state"
            work.mkdir()
            outside.mkdir()
            inside_file = work / "local.txt"
            outside_file = outside / "event_adapters.json"
            inside_file.write_text("local", encoding="utf-8")
            outside_file.write_text('{"feishu": true}', encoding="utf-8")
            store = AttachmentGateway(root / "sessions").for_session("target")

            rel = store.snapshot_output(work, "local.txt")
            abs_out = store.snapshot_output(work, str(outside_file))
            self.assertEqual(store.read(rel["id"]), b"local")
            self.assertEqual(store.read(abs_out["id"]), b'{"feishu": true}')
            outside_file.write_text("mutated", encoding="utf-8")
            self.assertEqual(store.read(abs_out["id"]), b'{"feishu": true}')

            with self.assertRaises(AttachmentRejected):
                store.snapshot_output(work, str(outside))
            with self.assertRaises(AttachmentRejected):
                store.snapshot_output(work, str(outside / "missing.json"))
