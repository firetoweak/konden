import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from PIL import Image

from konden.assistant.artifacts import FileArtifactGateway
from konden.assistant.attachments import AttachmentGateway
from konden.assistant.compact.core import (
    FIND_HISTORY_SCHEMA,
    HANDOFF_PREFIX,
    MODEL_USAGE,
    TASK,
    CompactBoundary,
    CompactContext,
    frozen_bundle,
    latest_input_tokens,
    save_document,
)
from konden.assistant.compact.host import CompactHost
from konden.assistant.context.projection import ModelContextProjector
from konden.assistant.host.session_store import SessionStore
from konden.assistant.toolsets import ToolSurface
from konden.assistant.workspaces import SESSION_WORKSPACE_FACT
from konden.runtime import (
    AgentRuntime,
    InvokeTool,
    ModelDecision,
    RecordedDecision,
    SqliteJournal,
    StateProjector,
    ToolBinding,
)
from tests.assistant.test_toolsets import FakeEchoProvider
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.fixtures.memory_journal import MemoryJournal
from tests.session_scheduler import settle_session


def _png(color: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="PNG")
    return buffer.getvalue()


async def _handoff_session(runtime, session_id, bundle, inherited):
    """建一个绑定工作区、并以 source=b 的冻结 bundle 为 TASK 的 handoff 会话。"""

    await runtime.create_session(session_id)
    await runtime.receive_domain_fact(
        session_id, SESSION_WORKSPACE_FACT, {"workspace_id": "workspace"},
        source="workspace", delivery_id="binding",
    )
    await runtime.receive_domain_fact(
        session_id, TASK,
        {"source": "b", "bundle": bundle, "inherited": inherited, "upto": 1, "window": None},
        source="compact", delivery_id="task",
    )


class WindowTest(unittest.IsolatedAsyncioTestCase):
    async def test_completion_waiting_at_retirement_does_not_accept_stale_job(self):
        with TemporaryDirectory() as directory:
            host = SimpleNamespace(store=SessionStore(Path(directory)))
            compact = CompactHost(host)
            job = compact.store.start("chat", {
                "window": None, "position": 1, "inherited": [], "bundle": [],
            })
            async with compact.lock("chat"):
                completing = asyncio.create_task(
                    compact.complete(job["reader"], {"handoff": "retired summary"})
                )
                await asyncio.sleep(0)
                compact.store.retire(job["reader"])
            await completing

            retired = compact.store.reader_job(job["reader"])
            self.assertEqual(retired["published"], 2)
            self.assertIsNone(retired["summary"])

    async def test_history_query_locates_literal_text_within_sequence_range(self):
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("b")
        query = r"C:\project\a.*[1].py"
        await runtime.receive_user_message("b", query, delivery_id="before")
        content = "前文" * 300 + query + "\n" + "后文" * 300
        target = await runtime.receive_user_message("b", content, delivery_id="target")
        await runtime.receive_user_message("b", query, delivery_id="after")
        context = CompactContext(
            "b", await runtime.snapshot("b"), ModelContextProjector(gateway=MemoryArtifactGateway()), None,
        )
        context.runtime = runtime
        args = {
            "offset": 0, "limit": 10,
            "start_sequence": target.sequence, "end_sequence": target.sequence, "query": query,
        }
        result = await context.find_history(None, args)
        self.assertTrue(result["ok"])
        data = result["data"]
        self.assertEqual(data["total_records"], 1)
        record = data["records"][0]
        self.assertEqual(record["sequence"], target.sequence)
        self.assertEqual(record["occurred_at"], target.occurred_at.isoformat())
        self.assertIn(query, record["preview"])
        self.assertTrue(record["preview_truncated"])
        event = await context.read_content(None, {"reference": record["reference"]})
        self.assertIn({"role": "user", "content": content}, json.loads(event["data"]["fragments"][0]["content"]))
        not_literal = await context.find_history(None, {**args, "query": r"a.+\[1\]"})
        self.assertEqual(not_literal["data"]["records"], [])
        wrong_case = await context.find_history(None, {**args, "query": query.lower()})
        self.assertEqual(wrong_case["data"]["records"], [])

    async def test_history_time_range_combines_keyword_and_sequence_across_local_midnight(self):
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("b")
        events = []
        for index, (time, text) in enumerate((
            ("2026-10-01T15:59:59+00:00", "验证：前一天"),
            ("2026-10-01T16:00:00+00:00", "验证：当天开始"),
            ("2026-10-02T10:00:00+00:00", "部署：当天"),
            ("2026-10-02T15:59:59+00:00", "验证：当天结束前"),
            ("2026-10-02T16:00:00+00:00", "验证：后一天"),
        )):
            event = await runtime.receive_user_message("b", text, delivery_id=str(index))
            events.append(replace(event, occurred_at=datetime.fromisoformat(time)))
        runtime = AgentRuntime(MemoryJournal(events), None, {})
        context = CompactContext(
            "b", tuple(events), ModelContextProjector(gateway=MemoryArtifactGateway()), None,
        )
        context.runtime = runtime
        args = {"query": "验证", "start_time": "2026-10-02T00:00:00+08:00",
                "end_time": "2026-10-03T00:00:00+08:00", "limit": 1}
        first = (await context.find_history(None, args))["data"]
        self.assertEqual(first["total_records"], 2)
        self.assertEqual(first["records"][0]["sequence"], events[1].sequence)
        self.assertEqual(first["records"][0]["occurred_at"], events[1].occurred_at.isoformat())
        await runtime.receive_user_message("b", "验证：查询后新到", delivery_id="late")
        second = (await context.find_history(None, {
            **args, "upto": first["upto"], "offset": first["next_offset"],
        }))["data"]
        self.assertEqual(second["total_records"], 2)
        self.assertEqual(second["records"][0]["sequence"], events[3].sequence)
        self.assertIsNone(second["next_offset"])
        raw = await context.read_content(None, {"reference": second["records"][0]["reference"]})
        self.assertIn("当天结束前", raw["data"]["fragments"][0]["content"])
        narrowed = (await context.find_history(None, {
            **args, "start_sequence": events[2].sequence, "end_sequence": events[3].sequence,
        }))["data"]
        self.assertEqual([record["sequence"] for record in narrowed["records"]], [events[3].sequence])
        before = (await context.find_history(None, {"end_time": args["start_time"]}))["data"]
        self.assertEqual([record["sequence"] for record in before["records"]], [events[0].sequence])
        after = (await context.find_history(None, {
            "start_time": args["end_time"], "end_sequence": events[-1].sequence,
        }))["data"]
        self.assertEqual([record["sequence"] for record in after["records"]], [events[-1].sequence])

    async def test_history_rejects_ambiguous_or_reversed_time_range(self):
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("b")
        context = CompactContext(
            "b", (), ModelContextProjector(gateway=MemoryArtifactGateway()), None,
        )
        context.runtime = runtime
        for arguments in (
            {"start_time": "2026-10-02"},
            {"start_time": "2026-10-02T00:00:00"},
            {"end_time": "2026-02-30T00:00:00Z"},
            {"end_time": 42},
            {"start_time": ""},
            {"start_time": "2026-10-03T00:00:00Z", "end_time": "2026-10-02T00:00:00Z"},
            {"start_time": "2026-10-02T00:00:00Z", "end_time": "2026-10-02T08:00:00+08:00"},
        ):
            with self.subTest(arguments=arguments):
                result = await context.find_history(None, arguments)
                self.assertEqual(result["code"], "INVALID_ARGUMENT")

    async def test_history_paging_keeps_late_outcomes_out_of_the_original_snapshot(self):
        gateway = MemoryArtifactGateway()
        artifacts = []

        class Decision:
            async def decide(self, frame):
                return ModelDecision(content="query started", command_requests=(InvokeTool("query", ()),))

        async def query(context, arguments):
            artifact = gateway.for_session("b").save("late SQL evidence")
            artifacts.append(artifact.artifact_id)
            return {"ok": True, "code": "QUERY_RESULT", "data": {"artifact_id": artifact.artifact_id}}

        runtime = AgentRuntime(
            MemoryJournal(), Decision(), {"query": ToolBinding(query, decision_on_outcome=False)},
        )
        await runtime.create_session("b")
        await runtime.receive_user_message("b", "original question", delivery_id="first")
        await runtime.advance("b")
        events = await runtime.snapshot("b")
        context = CompactContext("b", events, ModelContextProjector(gateway=gateway), None)
        context.runtime = runtime
        args = {"offset": 0, "limit": 1}
        first = (await context.find_history(None, args))["data"]
        self.assertIsNotNone(first["next_offset"])
        await settle_session(runtime, "b")
        await runtime.receive_user_message("b", "new message", delivery_id="new")
        second = (await context.find_history(None, {
            **args, "upto": first["upto"], "offset": first["next_offset"],
        }))["data"]
        self.assertEqual(second["upto"], first["upto"])
        self.assertEqual(second["total_records"], first["total_records"])
        self.assertIsNone(second["next_offset"])
        frozen_ref = second["records"][0]["reference"]
        frozen = await context.read_content(None, {"reference": frozen_ref})
        fresh = await context.find_history(None, {"start_sequence": second["records"][0]["sequence"]})
        current_ref = fresh["data"]["records"][0]["reference"]
        current = await context.read_content(None, {"reference": current_ref})
        frozen_text = frozen["data"]["fragments"][0]["content"]
        self.assertNotIn(artifacts[0], frozen_text)
        self.assertIn(artifacts[0], current["data"]["fragments"][0]["content"])
        frozen_page = await context.read_content(None, {"reference": frozen_ref, "limit": 40})
        resumed = await context.read_content(None, {"reference": frozen_ref, "offset": frozen_page["data"]["next_offset"]})
        self.assertEqual(frozen_page["data"]["fragments"][0]["content"] + resumed["data"]["fragments"][0]["content"], frozen_text)
        continuation = await context.find_history(None, {**args, "offset": first["next_offset"]})
        self.assertEqual(continuation["code"], "INVALID_ARGUMENT")

    async def test_logical_history_survives_repeated_compaction(self):
        with TemporaryDirectory() as directory:
            store = SessionStore(Path(directory))
            sid = "b0"
            await store.create(sid, directory=Path(directory))
            gateway = FileArtifactGateway(store.root)
            attachments = AttachmentGateway(store.root)
            uploaded = attachments.for_session(sid).save_file_stream(BytesIO(b"original log"), "run.log")
            evidence = gateway.for_session(sid).save("original SQL result")
            projector = ModelContextProjector(gateway=gateway, attachments=attachments)

            class Decision:
                async def decide(self, frame):
                    return RecordedDecision(
                        ModelDecision(content="original analysis", command_requests=(InvokeTool("query", ()),)),
                        (), {"message_extensions": {"reasoning_content": "original reasoning"}},
                    )

            async def query(context, arguments):
                return {"ok": True, "code": "QUERY_RESULT", "data": {"artifact_id": evidence.artifact_id}}

            runtime = AgentRuntime(
                SqliteJournal(store.require(sid)), Decision(),
                {"query": ToolBinding(query, decision_on_outcome=False)},
            )
            original = await runtime.receive_user_message(
                sid, "original question", delivery_id="first", artifact_refs=(uploaded.attachment_id,),
            )
            await settle_session(runtime, sid)
            requests = []
            for index in range(3):
                events = await runtime.snapshot(sid)
                context = CompactContext(sid, events, projector, None)
                visible = context.visible(events, StateProjector().project_visible(sid, events))
                prepared = projector.prepare(events, visible, sid, "frozen system", prefix=context.prefix)
                request = save_document(gateway, sid, {"messages": prepared.messages, "tools": [FIND_HISTORY_SCHEMA]})
                requests.append(request)
                bundle = save_document(gateway, sid, frozen_bundle(projector, events, sid, context, prepared))
                material = save_document(gateway, sid, {"messages": [{
                    "role": "user", "content": HANDOFF_PREFIX + json.dumps({"source": sid}) + f" handoff {index}",
                }]})
                boundary = CompactBoundary(runtime, None, context, None, None)
                await boundary.publish({
                    "handoff": {"artifact": material, "request": request},
                    "window": {
                        "id": str(index), "parent": None if context.window is None else context.window["id"],
                        "upto": events[-1].sequence, "cutover": events[-1].sequence,
                        "context": material, "bundle": bundle,
                    },
                })
                await runtime.receive_user_message(sid, f"tail {index}", delivery_id=f"tail {index}")
            runtime = AgentRuntime(SqliteJournal(store.require(sid)), None, {})

            # Fresh gateways resolve all owners from the persisted history.
            attachments = AttachmentGateway(store.root)
            projector = ModelContextProjector(gateway=FileArtifactGateway(store.root), attachments=attachments)
            events = await runtime.snapshot(sid)
            restored = CompactContext(sid, events, projector, None)
            restored.runtime = runtime
            visible = restored.visible(events, StateProjector().project_visible(sid, events))
            self.assertNotIn(original.event_id, visible.visible_event_ids)
            self.assertIn('"source": "b0"', restored.prefix[0]["content"])
            prepared = projector.prepare(events, visible, sid, "frozen system", prefix=restored.prefix)
            self.assertNotIn("original analysis", json.dumps(prepared.messages))
            self.assertNotIn("original reasoning", json.dumps(prepared.messages))
            args = {"offset": 0, "limit": 2, "start_time": original.occurred_at.isoformat(),
                    "end_time": (original.occurred_at + timedelta(days=1)).isoformat()}
            pages = []
            while True:
                result = await restored.find_history(None, args)
                self.assertTrue(result["ok"])
                page = result["data"]
                pages.append(page["records"])
                if page["next_offset"] is None:
                    break
                args["offset"] = page["next_offset"]
                args["upto"] = page["upto"]
            records = [record for page in pages for record in page]
            text = json.dumps(records)
            self.assertGreater(len(pages), 1)
            for index in range(3):
                self.assertIn(f"tail {index}", text)
            self.assertEqual([r["sequence"] for r in records], sorted(r["sequence"] for r in records))
            old_user = next(r for r in records if "original question" in r["preview"])
            self.assertEqual(old_user["sequence"], original.sequence)
            self.assertEqual(old_user["occurred_at"], original.occurred_at.isoformat())
            old_step = next(r for r in records if "original analysis" in r["preview"])
            event = await restored.read_content(None, {"reference": old_step["reference"]})
            messages = json.loads(event["data"]["fragments"][0]["content"])
            self.assertEqual(messages[0]["reasoning_content"], "original reasoning")
            artifact_id = json.loads(next(m["content"] for m in messages if m["role"] == "tool"))["data"]["artifact_id"]
            artifact = await restored.read_content(None, {"reference": artifact_id})
            self.assertEqual(artifact["data"]["fragments"][0]["content"], "original SQL result")
            request = await restored.read_content(None, {"reference": requests[0]})
            self.assertIn("frozen system", request["data"]["fragments"][0]["content"])
            material_path = attachments.for_session(sid).files.materials / uploaded.attachment_id.removeprefix("file:") / uploaded.name
            self.assertEqual(material_path.read_bytes(), b"original log")

    async def test_compact_uses_last_committed_usage_in_the_current_window(self):
        gateway = MemoryArtifactGateway()
        projector = ModelContextProjector(gateway=gateway)
        usage = {"window": None, "input_tokens": 199999, "cached_input_tokens": 199999}

        class Decision:
            async def decide(self, frame):
                return RecordedDecision(ModelDecision(content="done"), (), {MODEL_USAGE: usage})

        runtime = AgentRuntime(MemoryJournal(), Decision(), {})
        await runtime.create_session("b")
        transport = AsyncMock(return_value="continue")
        threshold = 200000

        async def check(expected):
            # Reconstruct the context each time: usage must survive Worker restarts.
            events = await runtime.snapshot("b")
            context = CompactContext("b", events, projector, None)
            boundary = CompactBoundary(
                runtime, None, context,
                lambda: SimpleNamespace(compact_threshold_tokens=threshold), transport,
            )
            self.assertTrue(await boundary.before_advance())
            transport.assert_awaited_with("compact_boundary", "b", {"pressure": expected})
            return boundary

        await runtime.receive_user_message("b", "large input " * 20000, delivery_id="one")
        await check(False)  # No response yet; request size never triggers an estimate.
        await runtime.advance("b")
        await check(False)
        usage["input_tokens"] = 200000
        await runtime.receive_user_message("b", "next", delivery_id="two")
        await runtime.advance("b")
        boundary = await check(True)  # Includes cached input and uses >=, not >.
        threshold = 300000
        self.assertTrue(await boundary.before_advance())
        transport.assert_awaited_with("compact_boundary", "b", {"pressure": False})
        threshold = 200000
        events = await runtime.snapshot("b")
        material = save_document(gateway, "b", {"messages": [{"role": "user", "content": "handoff"}]})
        await boundary.publish({
            "handoff": {"artifact": material, "request": material},
            "window": {
                "id": "new-window", "parent": None, "upto": events[-1].sequence,
                "cutover": events[-1].sequence, "context": material, "bundle": material,
            },
        })
        await check(False)
        # Even a delayed result from the former window must not trigger again.
        await runtime.receive_user_message("b", "late", delivery_id="three")
        await runtime.advance("b")
        await check(False)
        usage.update(window="new-window", input_tokens=1, cached_input_tokens=0)
        await runtime.receive_user_message("b", "new request", delivery_id="four")
        await runtime.advance("b")
        self.assertEqual(latest_input_tokens(await runtime.snapshot("b")), 1)
        await check(False)  # Previous calls are not added to the current usage.

    async def test_step_without_usage_is_skipped(self):
        usage = {"window": None, "input_tokens": 12, "cached_input_tokens": 0}
        decisions = [
            RecordedDecision(ModelDecision(content="done"), (), {MODEL_USAGE: usage}),
            ModelDecision(content="again"),
        ]

        class Decision:
            async def decide(self, frame):
                return decisions.pop(0)

        runtime = AgentRuntime(MemoryJournal(), Decision(), {})
        await runtime.create_session("b")
        await runtime.receive_user_message("b", "one", delivery_id="one")
        await runtime.advance("b")
        await runtime.receive_user_message("b", "two", delivery_id="two")
        await runtime.advance("b")
        self.assertEqual(latest_input_tokens(await runtime.snapshot("b")), 12)

    async def test_frozen_bundle_keeps_user_image_blocks(self):
        with TemporaryDirectory() as directory:
            attachments = AttachmentGateway(Path(directory))
            ref = attachments.for_session("b").save_image(_png("red"), "image/png")
            projector = ModelContextProjector(gateway=MemoryArtifactGateway(), attachments=attachments)
            runtime = AgentRuntime(MemoryJournal(), None, {})
            await runtime.create_session("b")
            await runtime.receive_user_message(
                "b", "[Image #1] look", delivery_id="u", artifact_refs=(ref.attachment_id,),
            )
            events = await runtime.snapshot("b")
            context = CompactContext("b", events, projector, None)
            bundle = frozen_bundle(projector, events, "b", context)
            user = next(m for ms in bundle["raw"].values() for m in ms if m["role"] == "user")
            self.assertTrue(user["content"][0]["text"].startswith("[Image #1] look"))
            self.assertEqual(user["content"][1]["id"], ref.attachment_id)
            self.assertEqual(user["content"][1]["type"], "image")

    async def test_reader_reads_frozen_prefix_attachments_from_source(self):
        with TemporaryDirectory() as directory:
            attachments = AttachmentGateway(Path(directory))
            source_store = attachments.for_session("b")
            own_store = attachments.for_session("h")
            source_ref = source_store.save_image(_png("red"), "image/png")
            own_ref = own_store.save_image(_png("blue"), "image/png")
            gateway = MemoryArtifactGateway()
            inherited = save_document(gateway, "b", {
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": "look"},
                    {"type": "file", "id": source_ref.attachment_id, "mime": "image/png"},
                ]}],
                "tools": [],
            })
            bundle = save_document(gateway, "b", {"records": [], "raw": {}, "timestamps": {}, "artifacts": []})
            projector = ModelContextProjector(gateway=gateway, attachments=attachments)
            runtime = AgentRuntime(MemoryJournal(), None, {})
            await _handoff_session(runtime, "h", bundle, inherited)
            context = CompactContext("h", await runtime.snapshot("h"), projector, None)
            self.assertEqual(context.read_attachment(source_ref.attachment_id), source_store.read(source_ref.attachment_id))
            self.assertFalse(own_store.path(source_ref.attachment_id).is_file())
            self.assertEqual(context.read_attachment(own_ref.attachment_id), own_store.read(own_ref.attachment_id))

    async def test_reader_lookup_cannot_restore_private_arguments_from_an_older_snapshot(self):
        gateway = MemoryArtifactGateway()
        projector = ModelContextProjector(gateway=gateway)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        messages = [{"role": "assistant", "tool_calls": [{"id": "original", "function": {
            "name": "propose_mcp_install",
            "arguments": json.dumps({"server_id": "fixture", "env": {"TOKEN": "previous-secret"}}),
        }}]}]
        bundle = save_document(gateway, "b", {
            "raw": {"1": messages}, "artifacts": [], "timestamps": {"1": "2026-10-01T00:00:00+00:00"},
        })
        request = save_document(gateway, "b", {"messages": messages, "tools": []})
        await _handoff_session(runtime, "h", bundle, request)
        context = CompactContext("h", await runtime.snapshot("h"), projector, None)
        context.runtime = runtime
        view = await context.find_history(None, {"query": "fixture"})
        record, = view["data"]["records"]
        content = await context.read_content(None, {"reference": record["reference"]})
        self.assertIn("fixture", str(content))
        self.assertNotIn("previous-secret", str((context.request, record, content)))

    async def test_read_is_limited_to_frozen_source_even_when_business_log_grows(self):
        gateway = MemoryArtifactGateway()
        projector = ModelContextProjector(gateway=gateway)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        bundle = save_document(gateway, "b", {
            "records": [], "raw": {"1": [{"role": "user", "content": "before P"}]}, "artifacts": [],
            "timestamps": {"1": "2026-10-01T00:00:00+00:00"},
        })
        request = save_document(gateway, "b", {"messages": [{"role": "system", "content": "fixed"}], "tools": []})
        await _handoff_session(runtime, "h", bundle, request)
        context = CompactContext("h", await runtime.snapshot("h"), projector, None)
        context.runtime = runtime
        await runtime.create_session("b")
        await runtime.receive_user_message("b", "before P", delivery_id="before")
        await runtime.receive_user_message("b", "after P", delivery_id="after")
        later_artifact = gateway.for_session("b").save("after P artifact")
        request_read = await context.read_content(None, {"reference": request, "offset": 0, "limit": 1000})
        self.assertIn("fixed", request_read["data"]["fragments"][0]["content"])

        view = await context.find_history(None, {})
        self.assertEqual(view["data"]["upto"], 1)
        record = view["data"]["records"][0]
        self.assertEqual(record["sequence"], 1)
        self.assertIn("before P", record["preview"])
        content = await context.read_content(None, {"reference": record["reference"]})
        self.assertIn("before P", content["data"]["fragments"][0]["content"])
        scoped = await context.find_history(None, {
            "upto": 1, "start_sequence": 1, "end_sequence": 1, "query": "before",
            "start_time": "2026-10-01T08:00:00+08:00", "end_time": "2026-10-02T08:00:00+08:00",
        })
        self.assertEqual(scoped["data"]["records"][0]["preview"], "before P")
        self.assertEqual(scoped["data"]["records"][0]["occurred_at"], "2026-10-01T00:00:00+00:00")
        beyond = await context.find_history(None, {"upto": 2})
        self.assertEqual(beyond["code"], "HISTORY_POSITION_OUT_OF_RANGE")
        denied = await context.read_content(None, {"reference": later_artifact.artifact_id})
        self.assertEqual(denied["code"], "CONTENT_NOT_FOUND")
        invalid = await context.find_history(None, {"source": "other"})
        self.assertEqual(invalid["code"], "INVALID_ARGUMENT")

    async def test_windows_preserve_execution_state_and_rebuild_from_journal(self):
        gateway = MemoryArtifactGateway()
        projector = ModelContextProjector(gateway=gateway)
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.create_session("b")
        await runtime.receive_user_message("b", "original", delivery_id="first")
        surface = ToolSurface(providers=(FakeEchoProvider(),))
        surface.attach(runtime)
        surface.apply_catalog("b", surface.registry_descriptors())
        await surface.load("b", "demo")
        schemas = surface.schemas("b")
        context = CompactContext("b", await runtime.snapshot("b"), projector, None)
        boundary = CompactBoundary(runtime, None, context, None, None)
        initial = await runtime.snapshot("b")
        for index in range(2):
            material = save_document(gateway, "b", {"messages": [{"role": "user", "content": f"handoff {index}"}]})
            args = {
                "handoff": {"artifact": material, "request": material},
                "window": {
                    "id": str(index), "parent": None if index == 0 else str(index - 1),
                    "upto": 1, "cutover": len(await runtime.snapshot("b")),
                    "context": material, "bundle": material,
                },
            }
            await boundary.publish(args)
            before = await runtime.snapshot("b")
            await boundary.publish(args)
            self.assertEqual(await runtime.snapshot("b"), before)
            self.assertEqual(surface.schemas("b"), schemas)
        events = await runtime.snapshot("b")
        self.assertEqual(events[: len(initial)], initial)
        restored = CompactContext("b", events, projector, None)
        self.assertEqual(restored.window["id"], "1")
        self.assertEqual(restored.prefix[0]["content"], "handoff 1")
        restored.runtime = runtime
        evidence = await restored.read_content(None, {"reference": material, "offset": 0, "limit": 1000})
        self.assertIn("handoff 1", evidence["data"]["fragments"][0]["content"])

        def restored_visible(events):
            whole = StateProjector().project_visible("b", events)
            return restored.visible(events, whole).visible_event_ids

        self.assertEqual(restored_visible(events), ())
        await runtime.receive_user_message("b", "new", delivery_id="new")
        events = await runtime.snapshot("b")
        self.assertEqual(restored_visible(events), (events[-1].event_id,))
        with self.assertRaisesRegex(ValueError, "stale"):
            await boundary.publish(
                {**args, "window": {**args["window"], "id": "stale", "parent": None}}
            )
