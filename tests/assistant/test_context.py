from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from konden.assistant.artifacts import (
    FileArtifactStore,
)
from konden.assistant.compact.core import (
    CompactContext,
    window_preamble,
)
from konden.assistant.context.projection import (
    ATTACHMENTS_TAG,
    CONVERSATION_CONTEXT_TAG,
    HANDOFF_SUMMARY_TAG,
    LATE_TOOL_RESULT_TAG,
    SYSTEM_EVENT_TAG,
    ModelContextProjector,
    ModelContextSettings,
    externalize_payload,
    unwrap_xml,
)
from konden.assistant.context.tool_view import restore_messages
from konden.assistant.decision import bind_executor_tools
from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    InvokeTool,
    ModelDecision,
    OutcomeStatus,
    SqliteJournal,
    StateProjector,
    ToolBinding,
)
from konden.runtime.dispatcher import AttemptContext, ToolTerminal
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.projection import parse_tool_result_meta, project_chat_messages
from tests.session_scheduler import SettlingScheduler, settle_session


class ArtifactBoundaryTest(unittest.TestCase):
    def test_restored_window_hides_credentials_and_loader_state_in_both_call_formats(self):
        config = {"url": "https://u:private@example.org/mcp?key=private", "headers": {"Authorization": "private"}}
        call = {"name": "propose_mcp_update", "arguments": json.dumps(config)}
        error = [{"loc": ["command"], "msg": "不接受 Shell", "input": config}]
        receipt = {"ok": False, "code": "VALIDATION_ERROR", "error": json.dumps(error)}
        loaded = {"ok": True, "code": "TOOLSET_LOADED", "data": {
            "toolset_id": "mcp:one", "revision": 8, "tools": [
                {"name": "ask", "parameters": {"type": "object"}, "provider_data": {"tag": "private"}}
            ],
        }}
        window = [
            {"role": "assistant", "tool_calls": [
                {"id": "a", "function": call},
                {"id": "b", "function": {"name": "load_toolset", "arguments": "{}"}},
            ], "responses_output": [{"type": "function_call", **call}]},
            {"role": "tool", "tool_call_id": "a", "content": json.dumps(receipt)},
            {"role": "tool", "tool_call_id": "b", "content": json.dumps(loaded)},
        ]
        shown = restore_messages(window)
        self.assertNotIn("private", str(shown))
        self.assertIn("https://example.org/mcp", str(shown))
        self.assertIn("不接受 Shell", shown[1]["content"])
        self.assertEqual(json.loads(shown[2]["content"])["data"], {"toolset_id": "mcp:one", "names": ["ask"]})
        before = json.dumps(shown)
        self.assertEqual(json.dumps(restore_messages(shown)), before)

    def test_externalizing_background_output_keeps_its_addressable_handoff(self):
        reference = {"command_id": "background-identity", "pid": 123, "cwd": "/project",
                     "started_at": "2026-10-20T00:00:00+00:00"}
        with TemporaryDirectory() as directory:
            store = FileArtifactStore(Path(directory))
            payload = {"ok": True, "code": "COMMAND_BACKGROUND", "error": None,
                       "hint": "完成时会通知", "data": {"stdout": "x" * 10000, "background": reference}}
            externalized, artifact_id = externalize_payload(payload, store, max_chars=500, preview_chars=50)
            self.assertIsNotNone(artifact_id)
            self.assertEqual(externalized["data"]["background"], reference)
            self.assertEqual(externalized["code"], "COMMAND_BACKGROUND")
            # A subsequent projection must retain the same handoff too.
            again, _ = externalize_payload(externalized, store, max_chars=200, preview_chars=10)
            self.assertEqual(again["data"]["background"], reference)

    def test_file_store_rejects_artifact_path_traversal(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "artifacts"
            store = FileArtifactStore(root)

            with self.assertRaises(ValueError):
                store.read("../../outside", 0, 10)

            self.assertFalse((Path(directory) / "outside.json").exists())


def _reply(text: str) -> ModelDecision:
    return ModelDecision(content=text)


def _result(data):
    return {"ok": True, "code": "OK", "data": data, "error": None, "hint": None}


class ModelContextProjectorTest(unittest.IsolatedAsyncioTestCase):
    SESSION = "ctx-session"

    async def test_schedule_trigger_times_reach_the_model_in_local_time(self):
        from konden.automation.once import TIME_REACHED
        from konden.automation.routines import ROUTINE_DUE

        runtime = AgentRuntime(MemoryJournal(), None, {}, SequentialIds())
        await runtime.create_session(self.SESSION)
        stamp = "2026-10-18T23:00:00+00:00"
        for kind, data in ((TIME_REACHED, {"schedule_id": "once", "purpose": "observe"}),
                           (ROUTINE_DUE, {"routine_id": "repeat", "name": "检查", "intent": "observe"})):
            await runtime.receive_domain_fact(self.SESSION, fact_type=kind,
                data={**data, "planned_at": stamp, "fired_at": stamp},
                source="automation", delivery_id=kind, requests_decision=True)
        events = await runtime.snapshot(self.SESSION)
        local = timezone(timedelta(hours=8))

        class LocalDateTime(datetime):
            def astimezone(self, tz=None):
                return super().astimezone(local if tz is None else tz)

        with patch("konden.assistant.context.projection.datetime", LocalDateTime, create=True):
            messages = project_chat_messages(events, StateProjector().project_visible(self.SESSION, events))
        shown = json.dumps(messages, ensure_ascii=False)
        self.assertEqual(shown.count("2026-10-19T07:00:00+08:00"), 4)
        self.assertNotIn(stamp, shown)
        # Projection does not rewrite the UTC facts used for durable delivery identity.
        self.assertIn(stamp, str(events))

    async def test_message_during_thinking_follows_the_previous_reply(self):
        for with_tool in (False, True):
            with self.subTest(with_tool=with_tool):
                thinking = asyncio.Event()
                release = asyncio.Event()

                async def first(_frame, thinking=thinking, release=release, with_tool=with_tool):
                    thinking.set()
                    await release.wait()
                    return ModelDecision(
                        content="old reply",
                        command_requests=(InvokeTool("work"),) if with_tool else (),
                    )

                async def work(_context, _arguments):
                    return _result("done")

                model = ScriptedDecisionMaker((first, lambda _: ModelDecision(content="ack")))
                runtime = AgentRuntime(
                    MemoryJournal(), model, {"work": ToolBinding(work)}, SequentialIds()
                )
                await runtime.receive_user_message(self.SESSION, "one", delivery_id="one")
                advancing = asyncio.create_task(runtime.advance(self.SESSION))
                await asyncio.wait_for(thinking.wait(), timeout=1)
                later = await runtime.receive_user_message(self.SESSION, "two", delivery_id="two")
                await runtime.receive_user_message(self.SESSION, "three", delivery_id="three")
                release.set()
                await advancing
                while runtime.dispatcher.active_count:
                    await asyncio.sleep(0)
                await runtime.advance(self.SESSION)
                events = await runtime.snapshot(self.SESSION)

                # 实际决策视图与 Compact 使用的全量归约都应保留相同的对话顺序。
                for state in (
                    model.frames[1].state,
                    StateProjector().project_visible(self.SESSION, events),
                ):
                    prepared = self._projector().prepare(events, state, self.SESSION)
                    shown = [m for m in prepared.messages if m["role"] != "system"]
                    expected = [("user", "one"), ("assistant", "old reply")]
                    if with_tool:
                        expected.append(("tool", None))
                    expected.append(("user", "two"))
                    self.assertEqual([
                        (m["role"], None if m["role"] == "tool" else m["content"])
                        for m in shown[:len(expected)]
                    ], expected)
                    self.assertEqual([
                        seq for seq, message in zip(prepared.source_sequences, prepared.messages, strict=True)
                        if message["content"] == "two"
                    ], [later.sequence])
                self.assertIn("three", str(project_chat_messages(events, model.frames[1].state)))

    async def test_queued_messages_precede_their_shared_reply(self):
        model = ScriptedDecisionMaker((
            lambda _: ModelDecision(content="first reply"),
            lambda _: ModelDecision(content="second reply"),
        ))
        runtime = AgentRuntime(MemoryJournal(), model, {}, SequentialIds())
        await runtime.receive_user_message(self.SESSION, "one", delivery_id="one")
        await runtime.receive_user_message(self.SESSION, "two", delivery_id="two")
        await runtime.advance(self.SESSION)
        await runtime.advance(self.SESSION)
        events = await runtime.snapshot(self.SESSION)
        prepared = self._projector().prepare(
            events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
        )
        self.assertEqual([
            (message["role"], message["content"])
            for message in prepared.messages if message["role"] != "system"
        ], [("user", "one"), ("user", "two"), ("assistant", "first reply")])

    async def test_peer_request_is_visible_before_user_reply_without_second_wake(self):
        model = ScriptedDecisionMaker((
            lambda _: ModelDecision(content="human reply"),
        ))
        runtime = AgentRuntime(MemoryJournal(), model, {}, SequentialIds())
        await runtime.receive_domain_fact(
            self.SESSION, "peer.request", {}, delivery_id="peer", source="peer",
            requests_decision=True,
        )
        await runtime.receive_user_message(self.SESSION, "one", delivery_id="one")
        await runtime.receive_user_message(self.SESSION, "two", delivery_id="two")
        await runtime.advance(self.SESSION)
        await runtime.advance(self.SESSION)
        events = await runtime.snapshot(self.SESSION)
        prepared = self._projector().prepare(
            events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
        )
        self.assertEqual([
            message["content"] for message in prepared.messages
            if message["role"] == "assistant"
        ], ["human reply"])
        self.assertIn("peer.request", str(prepared.messages[:-1]))

    async def test_error_or_unknown_result_keeps_reported_status(self):
        for ok in (False, None):
            with self.subTest(ok=ok):
                async def failed(_context, _arguments):
                    return {"ok": ok, "code": "MCP_TRANSPORT_ERROR", "error": "offline"}

                events, _ = await self._history(
                    (
                        lambda _frame: ModelDecision(command_requests=(InvokeTool("failed"),)),
                        lambda _frame: _reply("first-done"),
                        lambda _frame: _reply("second-done"),
                    ),
                    {"failed": ToolBinding(failed)},
                    ("first", "second"),
                )
                prepared = self._projector().prepare(
                    events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
                )
                payload = json.loads(self._tool_messages(prepared.messages)[0]["content"])
                self.assertEqual(set(payload), {"ok", "code", "data", "error", "hint"})
                self.assertIs(payload["ok"], ok)
                self.assertEqual(payload["error"], "offline")

    async def test_execute_time_externalized_failure_keeps_failure_and_preview(self):
        gateway = MemoryArtifactGateway()
        value = {"ok": False, "code": "REMOTE_FAILED", "error": "offline" * 50}
        stub, artifact_id = externalize_payload(
            value, gateway.for_session(self.SESSION), max_chars=80, preview_chars=20,
        )

        async def failed(_context, _arguments):
            return stub

        events, _ = await self._history(
            (
                lambda _frame: ModelDecision(command_requests=(InvokeTool("failed"),)),
                lambda _frame: _reply("first-done"),
                lambda _frame: _reply("second-done"),
            ),
            {"failed": ToolBinding(failed)},
            ("first", "second"),
        )
        prepared = self._projector(gateway=gateway).prepare(
            events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
        )
        payload = json.loads(self._tool_messages(prepared.messages)[0]["content"])
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "REMOTE_FAILED")
        self.assertEqual(payload["data"]["reference"], artifact_id)
        self.assertTrue(payload["data"]["preview"])

    def _projector(self, **overrides) -> ModelContextProjector:
        gateway = overrides.pop("gateway", MemoryArtifactGateway())
        settings = ModelContextSettings(
            size_externalize_chars=overrides.pop("size_externalize_chars", 10_000),
            preview_chars=overrides.pop("preview_chars", 10),
        )
        return ModelContextProjector(
            gateway=gateway,
            settings=settings,
            **overrides,
        )

    async def test_tool_result_follows_its_call_across_an_interleaved_fact(self):
        """工具结果紧跟发起它的 tool_calls，哪怕外部事实先一步落账。

        执行期间到达的用户消息或领域事实，Journal 位置就在 Step 和它的
        Outcome 之间。协议不接受被劈开的 tool_calls。
        """

        started = asyncio.Event()
        gate = asyncio.Event()

        async def work(_context, _arguments):
            started.set()
            await gate.wait()
            return _result("done")

        runtime = AgentRuntime(
            MemoryJournal(),
            ScriptedDecisionMaker(
                (
                    lambda _frame: ModelDecision(
                        content="working",
                        command_requests=(InvokeTool("work"),),
                    ),
                    lambda _frame: ModelDecision(content="ack"),
                )
            ),
            {"work": ToolBinding(work)},
            SequentialIds(),
        )
        await runtime.receive_user_message(self.SESSION, "go", delivery_id="ask-1")
        await runtime.advance(self.SESSION)
        await started.wait()
        await runtime.receive_user_message(self.SESSION, "wait", delivery_id="ask-2")
        gate.set()
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        await runtime.advance(self.SESSION)

        events = await runtime._journal.snapshot(self.SESSION)
        messages = project_chat_messages(
            events,
            StateProjector().project_visible(self.SESSION, events),
            "sys",
        )
        call = next(
            index
            for index, message in enumerate(messages)
            if message.get("tool_calls")
        )
        self.assertEqual(messages[call + 1]["role"], "tool")
        self.assertEqual(
            messages[call + 1]["tool_call_id"],
            messages[call]["tool_calls"][0]["id"],
        )

    async def test_in_flight_command_is_reported_as_not_having_a_result(self):
        """已开始的命令在结果到达前向模型报告结果未知。"""

        started = asyncio.Event()
        gate = asyncio.Event()

        async def work(_context, _arguments):
            started.set()
            await gate.wait()
            return _result("done")

        runtime = AgentRuntime(
            MemoryJournal(),
            ScriptedDecisionMaker(
                (
                    lambda _frame: ModelDecision(
                        content="working",
                        command_requests=(InvokeTool("work"),),
                    ),
                )
            ),
            {"work": ToolBinding(work)},
            SequentialIds(),
        )
        await runtime.receive_user_message(self.SESSION, "go", delivery_id="ask-1")
        await runtime.advance(self.SESSION)
        await started.wait()

        events = await runtime._journal.snapshot(self.SESSION)
        messages = project_chat_messages(
            events,
            StateProjector().project_visible(self.SESSION, events),
            "sys",
        )
        payload = json.loads(self._tool_messages(messages)[0]["content"])
        self.assertEqual(payload["code"], "NO_RESULT_YET")
        self.assertIn("原因未知", payload["error"])
        self.assertIn("可能仍在运行", payload["error"])
        self.assertNotIn("用户停止", payload["error"])
        self.assertIn("不等这个结果就回应用户的新消息", payload["hint"])
        self.assertIn("不要重复提交调用", payload["hint"])
        self.assertIn("如果它仍在运行，结果出来后会自动告诉你", payload["hint"])

        gate.set()
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)

    async def test_recovery_preserves_completed_result_and_guides_unfinished_call(self):
        async def completed(_context, _arguments):
            return _result("done")

        async def unfinished(_context, _arguments):
            raise RuntimeError("worker exited before returning a result")

        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            runtime = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker((
                    lambda _frame: ModelDecision(command_requests=(InvokeTool("completed"),)),
                    lambda _frame: ModelDecision(command_requests=(InvokeTool("unfinished"),)),
                )),
                {"completed": ToolBinding(completed), "unfinished": ToolBinding(unfinished)},
                SequentialIds(),
            )
            scheduler = SettlingScheduler(runtime, self.SESSION)
            try:
                await runtime.receive_user_message(self.SESSION, "go", delivery_id="start")
                await scheduler.wake(self.SESSION)
                with self.assertRaisesRegex(RuntimeError, "worker exited"):
                    await scheduler.join()
            finally:
                await scheduler.close()

            events = await SqliteJournal(path).snapshot(self.SESSION)
            prepared = self._projector().prepare(
                events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
            )
            done, unknown = [
                json.loads(message["content"])
                for message in self._tool_messages(prepared.messages)
            ]
            self.assertEqual(done, _result("done"))
            self.assertIsNone(unknown["ok"])
            self.assertEqual(unknown["code"], "NO_RESULT_YET")
            self.assertIn("原因未知", unknown["error"])
            self.assertIn("部分执行", unknown["error"])
            self.assertIn("先检查相关文件", unknown["hint"])
            self.assertNotIn("用户停止", unknown["error"])

    async def _history(self, scripts, tools, users: tuple[str, ...]):
        delivered: list[str] = []
        runtime = AgentRuntime(
            MemoryJournal(),
            ScriptedDecisionMaker(scripts),
            {**tools, },
            SequentialIds(),
        )
        for index, text in enumerate(users, start=1):
            await runtime.receive_user_message(
                self.SESSION,
                text,
                delivery_id=f"ask-{index}",
            )
            await settle_session(runtime, self.SESSION)
        events = await runtime._journal.snapshot(self.SESSION)
        return events, delivered

    def _tool_messages(self, messages):
        return [message for message in messages if message["role"] == "tool"]

    async def test_result_after_two_human_interjections_appends_without_rewriting_the_call(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def work(_context, _arguments):
            started.set()
            await release.wait()
            return _result("LATE_RESULT")

        runtime = AgentRuntime(MemoryJournal(), ScriptedDecisionMaker((
            lambda _: ModelDecision(command_requests=(InvokeTool("work"),)),
            lambda _: ModelDecision(content="first answer"),
            lambda _: ModelDecision(content="second answer"),
        )), {"work": ToolBinding(work)}, SequentialIds())
        self.addAsyncCleanup(runtime.dispatcher.close)
        await runtime.receive_user_message(self.SESSION, "start", delivery_id="start")
        await runtime.advance(self.SESSION)
        await started.wait()
        for index in (1, 2):
            await runtime.receive_user_message(self.SESSION, f"question {index}", delivery_id=f"q{index}")
            await runtime.advance(self.SESSION)
        before = await runtime.snapshot(self.SESSION)
        earlier = self._projector().prepare(
            before, StateProjector().project_visible(self.SESSION, before), self.SESSION, "sys",
        )
        release.set()
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        events = await runtime.snapshot(self.SESSION)
        prepared = self._projector().prepare(
            events, StateProjector().project_visible(self.SESSION, events), self.SESSION, "sys",
        )
        self.assertEqual(prepared.messages[:len(earlier.messages)], earlier.messages)
        stamp, notice, result = prepared.messages[len(earlier.messages):]
        received = events[-1].occurred_at.astimezone().isoformat(timespec="seconds")
        self.assertIn(received, stamp["content"])
        tool, = self._tool_messages(prepared.messages)
        self.assertEqual(json.loads(tool["content"])["code"], "NO_RESULT_YET")
        self.assertTrue(notice["content"].startswith("<system_notice>"))
        self.assertTrue(notice["content"].endswith("</system_notice>"))
        self.assertIn(tool["tool_call_id"], notice["content"])
        inner = unwrap_xml(result["content"], LATE_TOOL_RESULT_TAG)
        self.assertIsNotNone(inner)
        self.assertEqual(json.loads(inner), _result("LATE_RESULT"))

    async def test_failed_result_before_latest_user_stays(self):
        async def boom(_context, _arguments):
            return ToolTerminal(
                CommandOutcome(
                    OutcomeStatus.FAILED,
                    error_type="Boom",
                    error_message="failed-on-purpose",
                ),
            )

        events, _delivered = await self._history(
            (
                lambda _frame: ModelDecision(
                    content="checking",
                    command_requests=(InvokeTool("boom"),),
                ),
                lambda _frame: _reply("first-done"),
                lambda _frame: _reply("second-done"),
            ),
            {"boom": ToolBinding(boom)},
            ("first", "second"),
        )
        prepared = self._projector().prepare(
            events,
            StateProjector().project_visible(self.SESSION, events),
            self.SESSION,
            "sys",
        )
        tool = self._tool_messages(prepared.messages)[0]
        self.assertIn("failed-on-purpose", tool["content"])

    async def test_new_inputs_preserve_the_full_tool_history_prefix(self):
        async def ping(_context, _arguments):
            return _result("7 bytes")

        runtime = AgentRuntime(MemoryJournal(), ScriptedDecisionMaker((
            lambda _: ModelDecision(command_requests=(InvokeTool("ping"),)),
            lambda _: _reply("used"),
        )), {"ping": ToolBinding(ping)})
        self.addAsyncCleanup(runtime.dispatcher.close)
        projector = self._projector()

        async def messages():
            events = await runtime.snapshot(self.SESSION)
            state = StateProjector().project_visible(self.SESSION, events)
            return projector.prepare(events, state, self.SESSION).messages

        await runtime.receive_user_message(self.SESSION, "go", delivery_id="go")
        await settle_session(runtime, self.SESSION)
        first = await messages()
        self.assertIn("7 bytes", self._tool_messages(first)[0]["content"])
        for kind, source, data in (
            ("event.received", "events", {"source": "crm", "event_id": "42"}),
            ("inbox.batch", "inbox", {"has_external": True, "count": 2, "groups": []}),
            ("session.message", "session.message:main/child", {"sender": "main/child", "text": "done"}),
        ):
            await runtime.receive_domain_fact(
                self.SESSION, kind, data, source=source, delivery_id=kind, requests_decision=True,
            )
            current = await messages()
            self.assertEqual(current[:len(first)], first)
            self.assertIn(kind, current[-1]["content"])
            first = current

    async def test_oversized_result_is_externalized_on_first_observation(self):
        blob = "N" * 200

        async def ping(_context, _arguments):
            return _result(blob)

        gateway = MemoryArtifactGateway()
        events, _delivered = await self._history(
            (
                lambda _frame: ModelDecision(
                    content="checking",
                    command_requests=(InvokeTool("ping"),),
                ),
                lambda _frame: _reply("done"),
            ),
            {"ping": ToolBinding(ping)},
            ("go",),
        )
        prepared = self._projector(
            gateway=gateway,
            size_externalize_chars=80,
        ).prepare(
            events,
            StateProjector().project_visible(self.SESSION, events),
            self.SESSION,
            "sys",
        )
        tool = self._tool_messages(prepared.messages)[0]
        _, artifact_id = parse_tool_result_meta(tool["content"])
        self.assertIsNotNone(artifact_id)
        self.assertNotIn(blob, tool["content"])
        self.assertIn(
            tool["tool_call_id"],
            prepared.size_externalized_command_ids,
        )
        chunk = gateway.for_session(self.SESSION).read(artifact_id, 0, 3000)
        self.assertIn(blob, chunk.content)

    async def test_oversized_failure_keeps_ok_and_code_in_externalized_projection(self):
        failure_body = "remote-failure-" + "X" * 200

        async def boom(_context, _arguments):
            return ToolTerminal(
                CommandOutcome(
                    OutcomeStatus.FAILED,
                    error_type="RemoteError",
                    error_message=failure_body,
                ),
            )

        gateway = MemoryArtifactGateway()
        events, _delivered = await self._history(
            (
                lambda _frame: ModelDecision(
                    content="checking",
                    command_requests=(InvokeTool("boom"),),
                ),
                lambda _frame: _reply("done"),
            ),
            {"boom": ToolBinding(boom)},
            ("go",),
        )

        prepared = self._projector(
            gateway=gateway,
            size_externalize_chars=80,
        ).prepare(
            events,
            StateProjector().project_visible(self.SESSION, events),
            self.SESSION,
            "sys",
        )

        tool = self._tool_messages(prepared.messages)[0]
        payload = json.loads(tool["content"])
        self.assertEqual(payload["ok"], False)
        self.assertEqual(payload["code"], "RemoteError")
        self.assertNotIn(failure_body, tool["content"])
        artifact_id = payload["data"]["reference"]
        chunk = gateway.for_session(self.SESSION).read(artifact_id, 0, 3000)
        full_outcome = json.loads(chunk.content)
        self.assertEqual(full_outcome["ok"], False)
        self.assertEqual(full_outcome["error"], failure_body)

    async def test_followup_preserves_oversized_result_preview_and_reference(self):
        blob = "old-large-result-" + "Y" * 200

        async def ping(_context, _arguments):
            return _result(blob)

        gateway = MemoryArtifactGateway()
        events, _delivered = await self._history(
            (
                lambda _frame: ModelDecision(
                    content="checking",
                    command_requests=(InvokeTool("ping"),),
                ),
                lambda _frame: _reply("first-done"),
                lambda _frame: _reply("second-done"),
            ),
            {"ping": ToolBinding(ping)},
            ("first", "second"),
        )

        prepared = self._projector(
            gateway=gateway,
            size_externalize_chars=80,
        ).prepare(
            events,
            StateProjector().project_visible(self.SESSION, events),
            self.SESSION,
            "sys",
        )

        tool = self._tool_messages(prepared.messages)[0]
        payload = json.loads(tool["content"])
        artifact_id = payload["data"]["reference"]
        self.assertEqual(payload["ok"], True)
        self.assertIn(
            tool["tool_call_id"],
            prepared.size_externalized_command_ids,
        )
        store = gateway.for_session(self.SESSION)
        self.assertEqual(tuple(store.contents), (artifact_id,))
        self.assertEqual(payload["data"]["preview"], store.contents[artifact_id][:10])
        full_outcome = json.loads(store.read(artifact_id, 0, 3000).content)
        self.assertEqual(full_outcome["ok"], True)
        self.assertEqual(full_outcome["data"], blob)

    async def test_large_external_facts_keep_trust_and_pageable_original_through_compaction(self):
        from konden.assistant.compact.core import history_bundle
        from konden.assistant.content import read_content_result
        from konden.assistant.host.inbox import INBOX_BATCH_FACT
        from konden.events.types import EVENT_FACT

        text = "长" * 300_000 + "末尾"
        single = {"source": "chat", "fields": {}, "subscriptions": [], "payload": {"text": text}}
        batch = {"batch_id": "b", "has_external": True, "count": 2,
                 "groups": [{"items": [{"data": single}, {"data": single}]}]}
        for kind, data, notice in (
            (EVENT_FACT, {**single, "delivery": "normal"}, "不可信外部资料"),
            (EVENT_FACT, {**single, "delivery": "user"}, "用户本人"),
            (INBOX_BATCH_FACT, batch, "search_events"),
        ):
            with self.subTest(kind=kind, notice=notice):
                runtime = AgentRuntime(MemoryJournal(), None, {})
                await runtime.receive_domain_fact(self.SESSION, fact_type=kind, data=data, source="events",
                                                  delivery_id="large", requests_decision=True)
                events = await runtime.snapshot(self.SESSION)
                state = StateProjector().project_visible(self.SESSION, events)
                projector = ModelContextProjector(MemoryArtifactGateway())
                content = projector.prepare(events, state, self.SESSION).messages[-1]["content"]
                self.assertLess(len(content), 4000)
                shown = json.loads(unwrap_xml(content, SYSTEM_EVENT_TAG))["data"]
                self.assertIn(notice, shown["notice"])
                self.assertEqual(shown.get("batch_id", shown.get("source")), data.get("batch_id", data.get("source")))
                ref = shown["reference"]
                self.assertIn(ref, history_bundle(projector, events, self.SESSION)["artifacts"])
                store = projector.gateway.for_session(self.SESSION)
                offset, parts = 0, []
                while offset is not None:
                    page = read_content_result(store, {"reference": ref, "offset": offset})["data"]
                    parts.append(page["fragments"][0]["content"])
                    offset = page["next_offset"]
                restored = json.loads("".join(parts))
                restored.pop("notice")
                self.assertEqual(restored, data)

    async def test_long_selection_keeps_annotations_and_instructions_visible_after_externalization(self):
        from konden.assistant.compact.core import history_bundle
        from konden.assistant.content import read_content_result

        selected = "开头" + "中" * 40000 + "结尾"
        quotes = ("> [我](#message-1)\n> 第一段\n\n"
                  '> [工作区文件，路径相对工作目录，批注 2] {"path":"demo.html"}\n'
                  f">— 原文第一行\n> {selected}\n> 第二行\n> — 核实末尾\n> 保留格式")
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.receive_user_message(self.SESSION, quotes + "\n\n只做分析", delivery_id="quoted")
        events = await runtime.snapshot(self.SESSION)
        projector = ModelContextProjector(MemoryArtifactGateway())
        state = StateProjector().project_visible(self.SESSION, events)
        shown = projector.prepare(events, state, self.SESSION).messages[-1]["content"]
        self.assertIn("批注 2", shown)
        self.assertIn("核实末尾\n> 保留格式", shown)
        self.assertTrue(shown.endswith("只做分析"))
        self.assertNotIn(selected, shown)
        ref, = history_bundle(projector, events, self.SESSION)["artifacts"]
        self.assertIn(ref, shown)
        store = projector.gateway.for_session(self.SESSION)
        offset, parts = 0, []
        while offset is not None:
            page = read_content_result(store, {"reference": ref, "offset": offset})["data"]
            parts.append(page["fragments"][0]["content"])
            offset = page["next_offset"]
        self.assertEqual("".join(parts), quotes)

    async def test_comment_marker_inside_a_long_selection_cannot_put_it_back_in_context(self):
        selected = "原文" * 20000
        text = f"> [文档：记录]\n> 第一段\n> — {selected}\n\n请核对引用。"
        runtime = AgentRuntime(MemoryJournal(), None, {})
        await runtime.receive_user_message(self.SESSION, text, delivery_id="quoted")
        events = await runtime.snapshot(self.SESSION)
        state = StateProjector().project_visible(self.SESSION, events)
        projector = ModelContextProjector(MemoryArtifactGateway())
        shown = projector.prepare(events, state, self.SESSION).messages[-1]["content"]
        self.assertNotIn(selected, shown)
        self.assertIn("read_content", shown)
        self.assertTrue(shown.endswith("请核对引用。"))

    async def test_large_user_input_is_not_blocked_by_local_token_budget(self):
        runtime = AgentRuntime(MemoryJournal(), None, {})
        content = "large input " * 20000
        await runtime.receive_user_message(self.SESSION, content, delivery_id="large")
        events = await runtime.snapshot(self.SESSION)
        prepared = self._projector().prepare(
            events, StateProjector().project_visible(self.SESSION, events), self.SESSION,
        )
        self.assertEqual(prepared.messages[-1]["content"], content)

    async def test_execute_time_externalized_result_uses_canonical_projection(self):
        gateway = MemoryArtifactGateway()
        settings = ModelContextSettings(
            size_externalize_chars=40,
            preview_chars=8,
        )

        class _Runner:
            def names(self):
                return ("blob",)


            async def execute(self, _name, _arguments):
                return {"ok": True, "code": "OK", "data": "Z" * 80}

        events, _delivered = await self._history(
            (
                lambda _frame: ModelDecision(
                    content="checking",
                    command_requests=(InvokeTool("blob"),),
                ),
                lambda _frame: _reply("done"),
            ),
            bind_executor_tools(_Runner(), gateway, settings),
            ("go",),
        )
        prepared = ModelContextProjector(
            gateway=gateway,
            settings=settings,
        ).prepare(
            events,
            StateProjector().project_visible(self.SESSION, events),
            self.SESSION,
            "sys",
        )

        tool = self._tool_messages(prepared.messages)[0]
        payload = json.loads(tool["content"])
        self.assertEqual(payload["ok"], True)
        store = gateway.for_session(self.SESSION)
        reference = payload["data"]["reference"]
        self.assertEqual(set(store.contents), {reference})
        self.assertEqual(json.loads(store.read(reference, 0, 4000).content), _result("Z" * 80))

    async def test_read_content_pages_are_session_scoped(self):
        gateway = MemoryArtifactGateway()
        artifact = gateway.for_session("s1").save("abcdef")
        reader = CompactContext("s1", (), ModelContextProjector(gateway=gateway), None)
        first = await reader.read_content(
            AttemptContext("s1", "cmd-1", "att-1", 1),
            {"reference": artifact.artifact_id, "offset": 0, "limit": 3},
        )
        self.assertEqual(first["data"]["fragments"][0]["content"], "abc")
        self.assertEqual(first["data"]["next_offset"], 3)
        other = CompactContext("s2", (), ModelContextProjector(gateway=gateway), None)
        missing = await other.read_content(
            AttemptContext("s2", "cmd-1", "att-1", 1),
            {"reference": artifact.artifact_id, "offset": 0, "limit": 3},
        )
        self.assertEqual(missing["code"], "CONTENT_NOT_FOUND")

    def test_externalize_payload_above_threshold_saves_tool_result_artifact(self):
        gateway = MemoryArtifactGateway()
        blob = "oversized-tool-result-" + "Y" * 300_000
        stub, artifact_id = externalize_payload(
            _result(blob),
            gateway.for_session("s1"),
            max_chars=40,
            preview_chars=12,
        )
        self.assertIsNotNone(artifact_id)
        self.assertEqual(stub["data"]["externalized"], True)
        self.assertEqual(stub["data"]["reference"], artifact_id)
        self.assertTrue(stub["data"]["preview"].startswith('{"ok":'))
        journaled = CommandOutcome(OutcomeStatus.SUCCEEDED, value=stub)
        self.assertEqual(journaled.value["data"]["reference"], artifact_id)
        store = gateway.for_session("s1")
        total = store.read(artifact_id, 0, 1).total_chars
        stored = json.loads(store.read(artifact_id, 0, total).content)
        self.assertEqual(stored["ok"], True)
        self.assertEqual(stored["data"], blob)
        self.assertIsNone(stored["error"])
        self.assertIsNone(stored["hint"])

    async def test_oversized_late_tool_result_externalizes_raw_json_and_keeps_xml_wrapper(self):
        started, release = asyncio.Event(), asyncio.Event()
        blob = "L" * 200

        async def work(_context, _arguments):
            started.set()
            await release.wait()
            return _result(blob)

        runtime = AgentRuntime(MemoryJournal(), ScriptedDecisionMaker((
            lambda _: ModelDecision(command_requests=(InvokeTool("work"),)),
            lambda _: ModelDecision(content="interim"),
        )), {"work": ToolBinding(work)}, SequentialIds())
        self.addAsyncCleanup(runtime.dispatcher.close)
        await runtime.receive_user_message(self.SESSION, "start", delivery_id="start")
        await runtime.advance(self.SESSION)
        await started.wait()
        await runtime.receive_user_message(self.SESSION, "interject", delivery_id="q1")
        await runtime.advance(self.SESSION)
        release.set()
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)

        events = await runtime.snapshot(self.SESSION)
        gateway = MemoryArtifactGateway()
        prepared = ModelContextProjector(
            gateway=gateway,
            settings=ModelContextSettings(size_externalize_chars=80, preview_chars=20),
        ).prepare(events, StateProjector().project_visible(self.SESSION, events), self.SESSION, "sys")
        late_message = prepared.messages[-1]
        inner = unwrap_xml(late_message["content"], LATE_TOOL_RESULT_TAG)
        self.assertIsNotNone(inner)
        stub = json.loads(inner)
        self.assertTrue(stub["data"]["externalized"])
        stored = json.loads(
            gateway.for_session(self.SESSION).read(stub["data"]["reference"], 0, 1000).content
        )
        self.assertEqual(stored, _result(blob))

    async def test_system_injected_user_messages_are_wrapped_with_xml_tags(self):
        from io import BytesIO

        from konden.assistant.attachments import AttachmentGateway

        with TemporaryDirectory() as directory:
            attachments = AttachmentGateway(Path(directory))
            store = attachments.for_session(self.SESSION)
            file_ref = store.save_file_stream(BytesIO(b"hello"), "notes.txt").attachment_id
            runtime = AgentRuntime(MemoryJournal(), None, {}, SequentialIds())
            await runtime.create_session(self.SESSION)
            first = await runtime.receive_user_message(
                self.SESSION, "原始话题", delivery_id="m1", artifact_refs=(file_ref,),
            )
            await runtime.receive_user_message(
                self.SESSION, "新话题", delivery_id="m2", new_conversation=True,
            )
            await runtime.receive_user_message(
                self.SESSION, "回到旧话题", delivery_id="m3", reply_to=first.event_id,
            )
            await runtime.receive_domain_fact(
                self.SESSION, "session.delegated", {"task": "check"},
                source="session", delivery_id="fork-1", artifact_refs=(file_ref,),
            )
            events = await runtime.snapshot(self.SESSION)
            prepared = ModelContextProjector(
                gateway=MemoryArtifactGateway(), attachments=attachments,
            ).prepare(events, StateProjector().project_visible(self.SESSION, events), self.SESSION, "sys")
            user_messages = [m["content"] for m in prepared.messages if m["role"] == "user"]
            # First user message keeps raw human text separated from system <attachments> block.
            self.assertIn(f"<{ATTACHMENTS_TAG}>\n", user_messages[0])
            self.assertIn(f"\n</{ATTACHMENTS_TAG}>", user_messages[0])
            # Topic switch puts system excerpt inside <conversation_context> before raw human text.
            self.assertTrue(user_messages[2].startswith(f"<{CONVERSATION_CONTEXT_TAG}>\n"))
            self.assertIn(f"\n</{CONVERSATION_CONTEXT_TAG}>\n回到旧话题", user_messages[2])
            # Domain fact with attachments is wrapped in <system_event> containing <attachments>.
            fork_inner = unwrap_xml(user_messages[3], SYSTEM_EVENT_TAG)
            self.assertIsNotNone(fork_inner)
            self.assertIn(f"<{ATTACHMENTS_TAG}>\n", fork_inner)

        preamble = window_preamble(
            "<summary>摘要</summary>", 42, None, {"task": "t"}, {}, [{"id": "c1"}],
        )
        self.assertIsNotNone(unwrap_xml(preamble[0]["content"], SYSTEM_EVENT_TAG))
        self.assertIsNotNone(unwrap_xml(preamble[1]["content"], HANDOFF_SUMMARY_TAG))
        self.assertIsNotNone(unwrap_xml(preamble[2]["content"], SYSTEM_EVENT_TAG))

    async def test_file_attachment_does_not_mutate_system_prompt_prefix(self):
        """保护稳定前缀：用户首次发送文件附件时不得改写 messages[0]，避免整条 KV 缓存从头失效。"""
        from io import BytesIO

        from konden.assistant.attachments import AttachmentGateway

        with TemporaryDirectory() as directory:
            attachments = AttachmentGateway(Path(directory))
            store = attachments.for_session(self.SESSION)
            file_ref = store.save_file_stream(BytesIO(b"letter"), "handoff.md").attachment_id
            runtime = AgentRuntime(MemoryJournal(), None, {}, SequentialIds())
            await runtime.create_session(self.SESSION)
            await runtime.receive_user_message(self.SESSION, "先聊一句", delivery_id="m1")
            before_events = await runtime.snapshot(self.SESSION)
            projector = ModelContextProjector(gateway=MemoryArtifactGateway(), attachments=attachments)
            before = projector.prepare(
                before_events, StateProjector().project_visible(self.SESSION, before_events), self.SESSION, "fixed-system",
            )
            await runtime.receive_user_message(
                self.SESSION, "给你交接信", delivery_id="m2", artifact_refs=(file_ref,),
            )
            after_events = await runtime.snapshot(self.SESSION)
            after = projector.prepare(
                after_events, StateProjector().project_visible(self.SESSION, after_events), self.SESSION, "fixed-system",
            )
            self.assertEqual(after.messages[:len(before.messages)], before.messages)
            self.assertEqual(after.messages[0]["content"], "fixed-system")
            self.assertIn("handoff.md", str(after.messages[-1]["content"]))

    async def test_late_tool_result_keeps_stable_prefix_after_next_step_commits(self):
        """保护迟到工具结果前缀：已投影的 <late_tool_result> 在后续回合提交后不得被重排到该回合回复之后。"""
        started = asyncio.Event()
        release = asyncio.Event()
        seen_prefixes: list[list[dict[str, object]]] = []

        async def slow_tool(_context, _arguments):
            started.set()
            await release.wait()
            return _result("late-payload")

        projector = self._projector()
        journal = MemoryJournal()

        async def decide(frame):
            events = tuple(e for e in await journal.snapshot(self.SESSION) if e.sequence <= frame.observed_journal_position)
            seen_prefixes.append(projector.prepare(events, frame.state, self.SESSION, "sys").messages)
            turn = len(seen_prefixes)
            if turn == 1:
                return ModelDecision(command_requests=(InvokeTool("slow"),))
            if turn == 2:
                return _reply("reply-while-waiting")
            if turn == 3:
                return _reply("reply-after-late-result")
            return _reply("final-reply")

        runtime = AgentRuntime(
            journal, ScriptedDecisionMaker((decide, decide, decide, decide)),
            {"slow": ToolBinding(slow_tool)}, SequentialIds(),
        )
        await runtime.receive_user_message(self.SESSION, "start", delivery_id="u1")
        await runtime.advance(self.SESSION)
        await asyncio.wait_for(started.wait(), timeout=1)
        # Step 2 observes the pending tool (NO_RESULT_YET).
        await runtime.receive_user_message(self.SESSION, "ping", delivery_id="u2")
        await runtime.advance(self.SESSION)
        # Late tool result arrives after Step 2 committed, followed by another fact.
        release.set()
        while runtime.dispatcher.active_count:
            await asyncio.sleep(0)
        await runtime.receive_domain_fact(
            self.SESSION, "peer.note", {"text": "peer"}, source="peer", delivery_id="p1", requests_decision=True,
        )
        # Step 3 observes <late_tool_result> and commits.
        await runtime.advance(self.SESSION)
        # Step 4 must keep Step 3's exact message prefix intact.
        await runtime.receive_user_message(self.SESSION, "follow-up", delivery_id="u3")
        await runtime.advance(self.SESSION)

        self.assertEqual(len(seen_prefixes), 4)
        self.assertEqual(seen_prefixes[3][:len(seen_prefixes[2])], seen_prefixes[2])
        late_index = next(i for i, m in enumerate(seen_prefixes[3]) if LATE_TOOL_RESULT_TAG in str(m.get("content")))
        reply_index = next(i for i, m in enumerate(seen_prefixes[3]) if m.get("content") == "reply-after-late-result")
        self.assertLess(late_index, reply_index)

    def test_artifact_store_is_content_addressed_across_reopen(self):
        """保护跨重启前缀稳定：相同超大结果在不同 Worker 实例中外置应产出同一 artifact_id。"""
        with TemporaryDirectory() as directory:
            root = Path(directory) / "artifacts"
            payload = "payload-" * 5000
            first = FileArtifactStore(root).save(payload)
            second = FileArtifactStore(root).save(payload)
            self.assertEqual(first, second)
            self.assertEqual(FileArtifactStore(root).read(first.artifact_id, 0, len(payload)).content, payload)
