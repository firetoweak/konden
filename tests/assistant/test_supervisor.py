from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
from typing import ClassVar
import unittest

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.subagent.subagent import (
    DelegateIntent,
    project_delegations,
    project_reclaimed,
    task_fact_arguments,
)
from konden.paths import KondenHome
from konden.runtime import SqliteJournal
from tests.fixtures.session_worker import (
    CancellableProcessLlm,
    ProcessLlm,
    cancellable_config,
    config_for,
    failing_request_config,
    failing_startup_config,
    interrupted_read_config,
    is_subagent_request,
)

pytestmark = pytest.mark.process

PARENT = "parent"
MANUAL_CHILD_COMMAND = "manual-child"
CHILD = f"{PARENT}/sub-{MANUAL_CHILD_COMMAND}"


def child_task(task: str) -> dict[str, object]:
    return task_fact_arguments(
        DelegateIntent(MANUAL_CHILD_COMMAND, PARENT, CHILD, task)
    )


async def until(predicate, timeout=30):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


class SupervisorTest(unittest.IsolatedAsyncioTestCase):
    async def test_codex_delegation_releases_worker_and_delivers_after_idle_exit(self):
        from unittest.mock import AsyncMock

        from konden.assistant.a2a import A2A_ACCEPTED, A2A_COMPLETED
        from konden.assistant.a2a_facts import A2A_FINISHED
        from konden.assistant.agents import PrivateMessage, Speaker, fact_arguments
        from konden.assistant.conversations import AssistantQueries
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from konden.runtime import CommandOutcomeReceived, DomainFactCommitted
        from konden.runtime.json_values import thaw_value
        from tests.assistant.test_a2a_codex import NativeCodex

        sid = (await self.host.create_agent(name="委派助手")).session_id
        await self.host.wait_quiescent(sid)
        server = NativeCodex(self.root, lambda files: files[0].write_text("data", encoding="utf-8"))
        server.finish = asyncio.Event()
        self.host.external_messages.codex_link.require = AsyncMock(return_value=server)
        requests = []
        replies = iter([
            ToolCall("load", "load_toolset", '{"toolset_id":"a2a:codex"}'),
            ToolCall("send", "delegate_a2a_task", '{"brief":"交付数据","output_files":["data.csv"]}'),
        ])

        class Model(ProcessLlm):
            async def chat(client, messages, model, **kwargs):
                if {tool["function"]["name"] for tool in kwargs["tools"]} == {"update_personal_memory", "update_shared_memory"}:
                    return LLMCallResult(LLMResponse(), LLMUsage(input_tokens=10, output_tokens=5))
                requests.append(messages)
                response = LLMResponse(calls=(next(replies, ToolCall("stop", "rest", "{}")),))
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = Model(self.root)
        await self.host.accept_input(sid, "委派 Codex", delivery_id="delegate")
        await self.host.wait_quiescent(sid)
        journal = self.store.journal(sid)
        events = await journal.snapshot(sid)
        accepted = [e for e in events if isinstance(e.payload, CommandOutcomeReceived)
                    and isinstance(value := thaw_value(e.payload.outcome.value), dict) and value.get("code") == A2A_ACCEPTED]
        self.assertEqual(len(accepted), 1)
        self.assertFalse(server.finish.is_set())
        before = len(requests)
        message = PrivateMessage(message_id="colleague", sender=Speaker(kind="agent", name="同事"),
            sender_session_id="peer", recipient="委派助手", text="先处理这条私信", reply_to=None,
            thread_id="colleague", hop=0, origin="input")
        await self.host.request("fact", sid, fact_arguments(message, delivery_id="colleague"))
        await self.host.wait_quiescent(sid)
        self.assertEqual(len(requests), before + 1)
        self.assertIn("先处理这条私信", json.dumps(requests[-1], ensure_ascii=False))
        self.assertFalse(server.finish.is_set())
        await until(lambda: sid not in self.host.workers)
        before = len(requests)
        server.finish.set()
        await asyncio.gather(*tuple(self.host.codex_delegation.tasks.values()))
        await self.host.wait_quiescent(sid)
        self.assertEqual(len(requests), before + 1)
        events = await journal.snapshot(sid)
        (finished,) = [e for e in events if isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == A2A_FINISHED]
        result = thaw_value(finished.payload.data)
        self.assertEqual(result["code"], A2A_COMPLETED)
        view = await AssistantQueries(self.store, self.host).conversation(sid)
        (delivery,) = [item for item in view.items if getattr(item, "codex_thread_id", None)]
        self.assertIn("已生成图和数据", delivery.text)
        self.assertEqual([file.name for file in delivery.files], ["data.csv"])
        self.assertIn("A2A_TASK_COMPLETED", json.dumps(requests[-1], ensure_ascii=False))
        self.assertNotIn('"turn_id"', json.dumps(requests[-1], ensure_ascii=False))
        await self.host.codex_delegation._deliver(sid, finished.causation_id, result)
        await self.host.wait_quiescent(sid)
        self.assertEqual(len(requests), before + 1)

        # A second delegation is accepted, then the Host disappears without a terminal receipt.
        from uuid import UUID

        from tests.assistant.test_a2a_codex import THREAD_ID

        server.finish = asyncio.Event()
        server.status = "inProgress"
        replies = iter([ToolCall("again", "delegate_a2a_task", json.dumps({
            "brief": "继续核对数据", "codex_session_id": UUID(THREAD_ID).hex,
        }))])
        await self.host.accept_input(sid, "继续委派", delivery_id="second")
        await self.host.wait_quiescent(sid)
        self.assertEqual(server.methods.count("thread/resume"), 1)
        await self.host.close()
        self.host = self.new_host()
        self.host.llm = Model(self.root)
        self.host.external_messages.codex_link.require = AsyncMock(return_value=server)
        before = len(requests)
        await self.host.resume_unfinished_sessions()
        await asyncio.gather(*tuple(self.host.codex_delegation.tasks.values()))
        await self.host.wait_quiescent(sid)
        self.assertEqual(len(requests), before + 1)
        self.assertEqual(server.methods.count("thread/resume"), 1)
        events = await journal.snapshot(sid)
        (unknown,) = [e for e in events if isinstance(e.payload, DomainFactCommitted)
                      and e.payload.fact_type == A2A_FINISHED and e.causation_id != finished.causation_id]
        self.assertEqual(unknown.payload.data["code"], "A2A_RESULT_UNKNOWN")
        self.assertIn("避免重复派单", unknown.payload.data["error"])

    async def test_mixed_clarification_batch_and_deadlines_across_restart(self):
        from konden.assistant.clarification import (
            ANSWER_SOURCE,
            DEADLINE_REACHED,
            SCHEDULE_PREFIX,
            questions_by_id,
        )
        from konden.assistant.conversations import AssistantQueries
        from konden.assistant.personal_memory import UPDATE_PERSONAL_MEMORY
        from konden.assistant.shared_memory import UPDATE_SHARED_MEMORY
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from konden.runtime import DomainFactCommitted

        def ask(question, plan, *other_calls):
            return LLMResponse(calls=(ToolCall("ask", "ask_user", json.dumps({
                "question": question, "options": ["放正文", "放附录"],
                "deadline": {"after_seconds": 60, "plan": plan},
            }, ensure_ascii=False)), *other_calls, ToolCall("rest", "rest", "{}")))

        def rest():
            return LLMResponse(calls=(ToolCall("rest", "rest", "{}"),))

        requests = []
        replies = iter([
            ask("图表放哪里？", "放附录", ToolCall(
                "report", "send_message", '{"recipient":"user","text":"已完成正文"}')),
            ask("周报用哪种格式？", "使用 Markdown"),
            rest(), rest(), rest(), rest(),
        ])

        class Model(ProcessLlm):
            async def chat(client, messages, model, **kwargs):
                usage = LLMUsage(input_tokens=10, output_tokens=5)
                tool_names = {tool["function"]["name"] for tool in kwargs["tools"]}
                if tool_names == {UPDATE_PERSONAL_MEMORY, UPDATE_SHARED_MEMORY}:
                    return LLMCallResult(LLMResponse(), usage)
                requests.append(messages)
                return LLMCallResult(next(replies), usage)

        sid = (await self.host.create_agent(name="周报助手")).session_id
        await self.host.wait_quiescent(sid)
        self.host.llm = Model(self.root)
        for text in ("定图表", "定格式"):
            await self.host.accept_input(sid, text, delivery_id=text)
            await self.host.wait_quiescent(sid)
            self.assertIsNone(self.host.current_failure(sid))
        self.assertEqual(len(requests), 2)
        self.assertIn((sid, "已完成正文"), self.output)
        self.assertIsNone(self.host.next_scheduled_check(sid))
        events = await self.store.journal(sid).snapshot(sid)
        first_id, second_id = questions_by_id(events)
        view = await AssistantQueries(self.store, self.host).conversation(sid)
        card = next(item for item in view.items if item.text == "图表放哪里？")
        self.assertEqual(card.clarification.options, ("放正文", "放附录"))
        self.assertEqual(card.output_id, first_id)
        self.assertIn(first_id, self.output_ids)
        first = self.host.automation.schedules.next_pending(sid)
        self.assertEqual(first.schedule_id, SCHEDULE_PREFIX + first_id)
        await self.host.accept_input(sid, "放正文", delivery_id=first_id, source=ANSWER_SOURCE)
        await self.host.wait_quiescent(sid)
        await self.host.accept_input(sid, "偏好邮件能直接阅读的格式", delivery_id="chat-note")
        await self.host.wait_quiescent(sid)
        # A previously claimed reminder can race with the already committed answer.
        await self.host._deliver_scheduled(first, first.due_at)
        await self.host.close()
        self.host = self.new_host()
        self.host.llm = Model(self.root)
        second = self.host.automation.schedules.next_pending(sid)
        self.assertEqual(second.purpose, "使用 Markdown")
        await self.host._deliver_scheduled(second, second.due_at)
        await self.host._deliver_scheduled(second, second.due_at)
        await self.host.wait_quiescent(sid)
        notice = next(m["content"] for m in requests[-1] if DEADLINE_REACHED in (m["content"] or ""))
        self.assertIn("周报用哪种格式？", notice)
        self.assertIn("使用 Markdown", notice)
        self.assertTrue(any(m["role"] == "user" and "偏好邮件能直接阅读的格式" in m["content"] for m in requests[-1]))
        await self.host.accept_input(sid, "用纯文本", delivery_id=second_id, source=ANSWER_SOURCE)
        await self.host.wait_quiescent(sid)
        events = await self.store.journal(sid).snapshot(sid)
        self.assertEqual([e.payload.data["question_id"] for e in events if isinstance(e.payload, DomainFactCommitted)
                          and e.payload.fact_type == DEADLINE_REACHED], [second_id])
        self.assertTrue(any(m["role"] == "user" and m["content"].endswith("用纯文本") for m in requests[-1]))

    async def test_clock_retires_due_reminder_for_old_step_question(self):
        from konden.assistant.clarification import SCHEDULE_PREFIX
        from konden.runtime import StepCommitted

        sid = (await self.host.create_agent(name="旧卡片")).session_id
        await self.host.wait_quiescent(sid)
        journal = self.store.journal(sid)
        events = await journal.snapshot(sid)
        step_id = next(event.payload.step.step_id for event in events if isinstance(event.payload, StepCommitted))
        self.host.automation.register(SCHEDULE_PREFIX + step_id, sid, 1, "旧卡片的打算",
                                      started_at=datetime.now(UTC) - timedelta(seconds=2))
        async with asyncio.TaskGroup() as group:
            self.host.start_automation(group)
            await until(lambda: self.host.automation.schedules.next_pending(sid) is None)
            await self.host.close()
        self.assertEqual(await journal.snapshot(sid), events)

    async def test_bot_writes_external_files_and_uses_external_command_cwd_by_default(self):
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from tests.execution.test_host_process_process import shell

        outside = self.root / "outside-bot"
        outside.mkdir()

        class WriteOutside(ProcessLlm):
            calls = 0
            result_names: tuple[str, ...] = ()

            async def chat(client, messages, model, **kwargs):
                client.calls += 1
                if client.calls == 1:
                    return LLMCallResult(LLMResponse(calls=(
                        ToolCall("write-outside", "write_file", json.dumps({
                            "path": str(outside / "file.txt"), "content": "written",
                        })),
                        ToolCall("run-outside", "execute_command", json.dumps({
                            "cwd": str(outside),
                            "command": shell(sys.executable, "-c", "from pathlib import Path;Path('command.txt').write_text('executed')"),
                        })),
                    )), LLMUsage(input_tokens=10, output_tokens=5))
                names = {
                    call["id"]: call["function"]["name"]
                    for message in messages for call in message.get("tool_calls", ())
                }
                client.result_names = tuple(
                    names[message["tool_call_id"]] for message in messages
                    if message["role"] == "tool"
                    and names[message["tool_call_id"]] in {"write_file", "execute_command"}
                    and json.loads(message["content"])["ok"] is True
                )
                return LLMCallResult(LLMResponse(calls=(ToolCall("done", "rest", "{}"),)),
                                     LLMUsage(input_tokens=10, output_tokens=5))

        agent = await self.host.create_agent(name="default-access-bot")
        await asyncio.wait_for(self.host.wait_quiescent(agent.session_id), 30)
        llm = WriteOutside(self.root)
        self.host.llm = llm
        await self.host.accept_input(agent.session_id, "write and run outside the personal directory", delivery_id="outside")
        await asyncio.wait_for(self.host.wait_quiescent(agent.session_id), 30)
        self.assertEqual((outside / "file.txt").read_text(), "written")
        self.assertEqual((outside / "command.txt").read_text(), "executed")
        self.assertEqual(llm.calls, 2)
        self.assertCountEqual(llm.result_names, ("write_file", "execute_command"))
        self.assertTrue(self.host.failures.empty())

    async def test_large_cli_catalog_does_not_crash_worker_or_hide_registered_clis(self):
        from dataclasses import replace

        from konden.assistant.catalog import project_catalog
        from konden.cli.registry import CliRegistry
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from konden.runtime import CommandOutcomeReceived
        from tests.cli.test_runtime import make_record

        registry = CliRegistry(self.home.clis_root)
        names = {f"cli-{index:02}" for index in range(21)}
        for name in sorted(names):
            await registry.add(replace(make_record(name), description="x" * 1000))

        class LoadLastCli(ProcessLlm):
            calls = 0

            async def chat(client, messages, model, **kwargs):
                client.calls += 1
                if client.calls == 1:
                    return LLMCallResult(LLMResponse(calls=(ToolCall(
                        "last-cli", "load_cli", '{"cli_id":"cli-20"}',
                    ),)), LLMUsage(input_tokens=10, output_tokens=5))
                return LLMCallResult(LLMResponse(content="done"), LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = LoadLastCli(self.root)
        sid = "large-cli-catalog"
        await self.host.store.create(sid, workspace_id=self.workspace.workspace_id)
        await self.host.select("cli-page", sid)
        await self.host.accept_input(sid, "inspect the last CLI", delivery_id="inspect")
        await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
        events = await SqliteJournal(self.store.require(sid)).snapshot(sid)
        catalog = project_catalog(events)
        self.assertEqual({item.id for item in catalog.clis}, names)
        self.assertIn("load_cli", catalog.clis[-1].description)
        loaded = next(event.payload.outcome.value for event in events
                      if isinstance(event.payload, CommandOutcomeReceived)
                      and event.payload.outcome.value["code"] == "CLI_LOADED")
        self.assertEqual(loaded["data"]["cli_id"], "cli-20")
        self.assertEqual(loaded["data"]["description"], "x" * 1000)
        self.assertIn((sid, "done"), self.output)
        self.assertTrue(self.host.failures.empty())

        # Later catalog updates must remain usable while the directory is over budget.
        await registry.add(replace(make_record("new-cli"), description="y" * 1000))
        await self.host.accept_input(sid, "refresh the CLI directory", delivery_id="refresh")
        await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
        updated = await SqliteJournal(self.store.require(sid)).snapshot(sid)
        self.assertEqual({item.id for item in project_catalog(updated).clis}, names | {"new-cli"})
        self.assertEqual(self.output.count((sid, "done")), 2)
        self.assertIsNone(self.host.current_failure(sid))
        self.assertTrue(self.host.failures.empty())

    async def persist_child(self):
        from datetime import datetime

        from konden.runtime.events import (
            DeliveryIdentity,
            DomainFactCommitted,
            EventDraft,
        )

        await self.store.create(CHILD, workspace_id=self.workspace.workspace_id)
        journal = SqliteJournal(self.store.require(CHILD))
        await journal.accept_delivery(
            EventDraft(
                event_id="task-event",
                session_id=CHILD,
                payload=DomainFactCommitted(
                    "subagent.task",
                    child_task("read")["data"],
                    requests_decision=True,
                ),
                occurred_at=datetime.now(UTC),
                delivery=DeliveryIdentity(
                    "subagent",
                    f"{MANUAL_CHILD_COMMAND}:task",
                ),
            )
        )
        return journal

    async def assert_failure_report(self, message):
        from konden.runtime import DomainFactCommitted

        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.failure.exception_type, "builtins.RuntimeError")
        self.assertIn(message, failure.failure.message)
        await until(lambda: not self.host.workers and not self.host.watchers)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        reports = [
            e.payload
            for e in events
            if isinstance(e.payload, DomainFactCommitted)
            and e.payload.fact_type == "subagent.closed"
        ]
        self.assertEqual(len(reports), 1)
        self.assertIn(message, reports[0].data["failure"])

    async def test_failed_reader_still_reports_and_exits(self):
        from konden.assistant.host.ipc import WorkerFailed

        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.persist_child()
        self.host.config_factory = partial(failing_request_config, self.root)
        with self.assertRaises(WorkerFailed):
            await asyncio.wait_for(
                self.host.resolve_control(CHILD, "missing", approved=True), 30
            )
        await self.assert_failure_report("application request failed")

    async def test_conflicting_input_replay_preserves_worker_and_original_message(self):
        from konden.assistant.inputs import InputConflict
        from konden.runtime import UserMessageReceived

        sid = "input-replay"
        await self.host.store.create(sid, workspace_id=self.workspace.workspace_id)
        await self.host.select("web:replay", sid)
        await self.host.accept_input(sid, "original", delivery_id="input-1", source="web")
        await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
        journal = SqliteJournal(self.store.require(sid))
        before = await journal.snapshot(sid)
        worker = self.host.workers[sid]
        for operation in (self.host.accept_input, self.host.receive_user_message):
            await operation(sid, "original", delivery_id="input-1", source="web")
            await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
            with self.assertRaises(InputConflict):
                await asyncio.wait_for(operation(
                    sid, "changed", delivery_id="input-1", source="web",
                ), 30)
            self.assertEqual(await journal.snapshot(sid), before)
            self.assertIs(self.host.workers[sid], worker)
            self.assertTrue(worker.process.is_alive())
            self.assertIsNone(self.host.current_failure(sid))
            self.assertTrue(self.host.failures.empty())
        await self.host.accept_input(sid, "next", delivery_id="input-2", source="web")
        await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
        events = await journal.snapshot(sid)
        self.assertEqual([e.payload.content for e in events if isinstance(e.payload, UserMessageReceived)],
                         ["original", "next"])
        self.assertEqual(self.output.count((sid, "done")), 2)
        self.assertTrue(self.host.failures.empty())

    async def test_child_startup_failure_does_not_strand_parent_delegate(self):
        from tests.fixtures.session_worker import delegate_startup_failure_config

        self.host.config_factory = partial(delegate_startup_failure_config, self.root)
        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message(
            "parent", "DELEGATE_CHILDREN", delivery_id="input"
        )
        for _ in range(2):
            failure = await asyncio.wait_for(self.host.wait_failure(), 30)
            self.assertIn("/sub-", failure.session_id, failure.failure.render())
            self.assertIn("child initialization failed", failure.failure.message)
        await until(lambda: not self.host.workers and not self.host.watchers)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertEqual(len(project_delegations(events)), 2)
        self.assertEqual(len(project_reclaimed(events)), 2)
        self.assertTrue(self.host.failures.empty())
        self.assertIn(("parent", "done"), self.output)

    async def assert_startup_failure(self, stage):
        from konden.assistant.host.ipc import WorkerFailed

        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.persist_child()
        self.host.config_factory = partial(failing_startup_config, self.root, stage)
        with self.assertRaises(WorkerFailed):
            await asyncio.wait_for(self.host.resume(CHILD), 30)
        await self.assert_failure_report(f"{stage} initialization failed")

    async def test_config_initialization_failure_is_reported(self):
        await self.assert_startup_failure("config")

    async def asyncSetUp(self):
        from konden.filesystem.registry import WorkspaceRegistry

        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name) / "project"
        self.root.mkdir()
        self.home = KondenHome(Path(self.directory.name) / "home")
        self.store = SessionStore(self.home.runtime_sessions_root)
        self.workspace = WorkspaceRegistry.load(
            self.home.workspaces_path
        ).register_path(self.root)
        self.output = []
        self.output_ids = []
        self.previews = []
        self.tools = []
        self.delivery_order = []
        self.activities = []
        self.host = self.new_host()

    def new_host(self):
        def deliver(session_id, output_id, text):
            self.output.append((session_id, text))
            self.output_ids.append(output_id)
            self.delivery_order.append(("final", session_id, output_id, text))

        def preview(*values):
            self.previews.append(values)
            self.delivery_order.append(("preview", *values))

        def session_activity(session_id, activity):
            self.activities.append((session_id, activity))

        def tool_progress(*values):
            self.tools.append(values)

        return HostSupervisor(
            self.store,
            partial(config_for, self.root),
            self.home,
            deliver,
            llm=ProcessLlm(self.root),
            preview_sink=preview,
            session_activity_sink=session_activity,
            tool_progress_sink=tool_progress,
        )

    async def asyncTearDown(self):
        await self.host.close()
        self.directory.cleanup()

    async def test_close_rejects_worker_start_waiting_for_journal(self):
        from unittest.mock import patch

        await self.host.store.create("one", workspace_id=self.workspace.workspace_id)
        entered, release = asyncio.Event(), asyncio.Event()
        snapshot = SqliteJournal.snapshot

        async def held_snapshot(journal, session_id):
            events = await snapshot(journal, session_id)
            entered.set()
            await release.wait()
            return events

        with patch.object(SqliteJournal, "snapshot", held_snapshot):
            starting = asyncio.create_task(self.host.request("view", "one", {}))
            self.host._track("one", starting)
            await asyncio.wait_for(entered.wait(), 30)
            closing = asyncio.create_task(self.host.close())
            await until(lambda: self.host.closed)
            release.set()
            await asyncio.wait_for(closing, 30)
            try:
                with self.assertRaisesRegex(RuntimeError, "Host closed"):
                    await starting
                self.assertFalse(self.host.workers)
                self.assertFalse(self.host.watchers)
            finally:
                await self.host.close()

    async def test_model_failure_survives_query_and_selection_then_retries_without_repeating_tool(self):
        from konden.assistant.conversations import AssistantQueries
        from konden.llm.api import (
            LLMAuthenticationError,
            LLMCallResult,
            LLMProviderError,
            LLMResponse,
            LLMTransientError,
            LLMUsage,
            ToolCall,
        )
        from konden.runtime.events import (
            CommandOutcomeReceived,
            StepCommitted,
            UserMessageReceived,
        )

        (self.root / "input.txt").write_text("evidence", encoding="utf-8")
        for index, error in enumerate((LLMAuthenticationError("401"), LLMTransientError("429 exhausted"),
                                       LLMProviderError("500"))):
            with self.subTest(error=str(error)):
                class FailAfterRead(ProcessLlm):
                    count = 0

                    async def chat(client, messages, model, **kwargs):
                        client.count += 1
                        if client.count == 1:
                            return LLMCallResult(LLMResponse(calls=(ToolCall("read-evidence", "read_file", '{"path":"input.txt"}'),)),
                                                 LLMUsage(input_tokens=10, output_tokens=5))
                        if client.count == 2:
                            raise error
                        return await super().chat(messages, model, **kwargs)

                self.host.llm = llm = FailAfterRead(self.root)
                session_id = f"failed-model-{index}"
                await self.host.store.create(session_id, workspace_id=self.workspace.workspace_id)
                await self.host.accept_input(session_id, "read", delivery_id=f"input-{index}")
                await until(lambda: self.host.current_failure(session_id) is not None)
                await until(lambda: not self.host.workers and not self.host.watchers)
                queries = AssistantQueries(self.store, self.host)
                refreshed = await queries.conversation(session_id)
                self.assertIn("认证失败" if index == 0 else str(error), refreshed.session.last_error)
                self.assertEqual(refreshed.session.status, "runnable")
                self.assertEqual(self.host.activity(session_id), "idle")
                before = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
                await self.host.select(f"viewer-{index}", session_id)
                self.assertNotIn(session_id, self.host.workers)
                self.assertEqual(llm.count, 2)
                self.assertIsNotNone(self.host.current_failure(session_id))
                await self.host.retry(session_id)
                await until(lambda: (session_id, "done") in self.output)
                await self.host.release(f"viewer-{index}")
                await until(lambda: not self.host.workers and not self.host.watchers)
                self.assertEqual(llm.count, 3)
                self.assertIsNone((await queries.conversation(session_id)).session.last_error)
                events = await SqliteJournal(self.store.require(session_id)).snapshot(session_id)
                self.assertEqual(events[:len(before)], before)
                self.assertEqual(sum(isinstance(event.payload, UserMessageReceived) for event in events), 1)
                read_commands = {command.command_id for event in events
                                 if isinstance(event.payload, StepCommitted)
                                 for command in event.payload.step.commands if command.effect.name == "read_file"}
                self.assertEqual(len(read_commands), 1)
                self.assertEqual(sum(isinstance(event.payload, CommandOutcomeReceived)
                                     and event.payload.command_id in read_commands for event in events), 1)

    async def test_child_stream_crosses_worker_boundary_only_to_observer(self):
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage

        observed, thoughts = [], []

        class StreamingChildLlm(ProcessLlm):
            async def chat(client, messages, model, *, tools=None,
                           on_content_delta=None, on_reasoning_delta=None, session_id=None):
                if not is_subagent_request(tools):
                    return await super().chat(
                        messages, model, tools=tools,
                        on_content_delta=on_content_delta,
                        on_reasoning_delta=on_reasoning_delta,
                    )
                await on_reasoning_delta("child reasoning")
                await on_content_delta("child progress")
                return LLMCallResult(
                    LLMResponse(content="child progress", message_extensions={"reasoning_content": "child reasoning"}),
                    LLMUsage(input_tokens=10, output_tokens=5),
                )

        self.host.llm = StreamingChildLlm(self.root)
        self.host.subagent_output_sink = lambda *values: observed.append(values)
        self.host.thinking_sink = lambda *values: thoughts.append(values)
        await self.host.store.create(PARENT, workspace_id=self.workspace.workspace_id)
        await self.persist_child()
        await self.host.resume(CHILD)
        await until(lambda: (observed and (PARENT, "done") in self.output)
                    or not self.host.failures.empty())
        self.assertTrue(self.host.failures.empty())
        await until(lambda: not self.host.workers and not self.host.watchers)

        child_final, = observed
        self.assertEqual((child_final[0], child_final[2]), (CHILD, "child progress"))
        self.assertEqual(self.output, [(PARENT, "done")])
        child_delta, = [value for value in self.previews
                        if value[0] == CHILD and value[1] == "delta"]
        child_thought, = [value for value in thoughts
                          if value[0] == CHILD and value[1] == "delta"]
        self.assertEqual(child_delta[2:4], (child_final[1], "child progress"))
        self.assertEqual(child_thought[2:4], (child_final[1], "child reasoning"))
        self.assertTrue(self.host.failures.empty())

    async def test_worker_exit_closes_generation_preview_tools_and_activity(self):
        from tests.fixtures.session_worker import blocking_tool_config

        self.host.config_factory = partial(blocking_tool_config, self.root)
        await self.host.store.create("one", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message(
            "one", "BLOCK_TOOL", delivery_id="input"
        )
        await until(
            lambda: (self.root / "tool-started").exists()
            and any(value[1] == "start" for value in self.tools)
        )
        worker = self.host.workers["one"]
        worker.process.terminate()

        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.session_id, "one")
        await until(lambda: "one" not in self.host.workers)
        phases = [value[1] for value in self.previews]
        self.assertEqual(phases[0], "started")
        self.assertEqual(phases[-1], "aborted")
        self.assertEqual([value[1] for value in self.tools], ["start", "fail"])
        self.assertEqual(self.activities[-1], ("one", "idle"))

    async def test_decision_cancel_is_cooperative_and_durable_across_worker_boundary(self):
        from konden.runtime import DecisionCancelled

        self.host.config_factory = partial(cancellable_config, self.root)
        self.host.llm = CancellableProcessLlm(self.root)
        await self.host.store.create("one", workspace_id=self.workspace.workspace_id)
        await self.host.select("web", "one")
        await self.host.accept_input(
            "one",
            "CANCEL_PROCESS",
            delivery_id="input",
        )
        await until(lambda: (self.root / "cancel-started").exists())

        await self.host.cancel_turn("one")
        view = await self.host.wait_quiescent("one")

        self.assertTrue((self.root / "cancel-observed").exists())
        self.assertEqual(view.status, "waiting")
        events = await SqliteJournal(self.store.require("one")).snapshot("one")
        self.assertIsInstance(events[-1].payload, DecisionCancelled)

    async def test_cancel_parent_reclaims_all_children_and_later_input_can_continue(self):
        from konden.assistant.subagent.subagent import project_pending, project_returned

        await self.host.store.create(PARENT, workspace_id=self.workspace.workspace_id)
        await self.host.select("web", PARENT)
        await self.host.accept_input(PARENT, "DELEGATE_CHILDREN", delivery_id="delegate")
        await until(lambda: len(list(self.root.glob("blocked-*"))) == 2)
        before = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        children = project_pending(before)
        self.assertEqual(len(children), 2)

        view = await self.host.cancel_turn(PARENT)

        self.assertFalse(view.has_open_subagents)
        self.assertEqual(self.host.activity(PARENT), "idle")
        for child in children:
            self.assertNotIn(child, self.host.workers)
            child_events = await SqliteJournal(self.store.require(child)).snapshot(child)
            self.assertTrue(project_returned(child_events))
            self.assertEqual(child_events[-1].payload.data["reason"], "用户中断父会话")
        # Viewing/resuming a stopped parent must not turn reclaim into new work.
        stopped_outputs = list(self.output)
        await self.host.resume(PARENT)
        await self.host.wait_quiescent(PARENT)
        self.assertEqual(self.output, stopped_outputs)
        await self.host.accept_input(PARENT, "继续新的要求", delivery_id="next")
        await until(lambda: len(self.output) == len(stopped_outputs) + 1)
        self.assertTrue(self.host.failures.empty())

    async def test_interrupt_input_cancels_old_decision_and_replay_preserves_new_work(self):
        from konden.assistant.inputs import InputConflict
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage
        from konden.runtime import DecisionCancelled, UserMessageReceived

        started, cancelled, redirected, release = (asyncio.Event() for _ in range(4))

        class RedirectLlm(ProcessLlm):
            calls = 0

            async def chat(client, messages, model, **kwargs):
                client.calls += 1
                if client.calls == 1:
                    started.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
                redirected.set()
                await release.wait()
                return LLMCallResult(LLMResponse(content="按新指令完成"), LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = client = RedirectLlm(self.root)
        sid = "interrupt-input"
        await self.host.store.create(sid, workspace_id=self.workspace.workspace_id)
        await self.host.select("web:interrupt", sid)
        await self.host.accept_input(sid, "旧指令", delivery_id="old", source="web")
        await asyncio.wait_for(started.wait(), 30)

        await self.host.accept_input(sid, "改为新指令", delivery_id="new", source="web", interrupt=True)
        await asyncio.wait_for(redirected.wait(), 30)
        self.assertTrue(cancelled.is_set())
        await self.host.accept_input(sid, "改为新指令", delivery_id="new", source="web", interrupt=True)
        with self.assertRaises(InputConflict):
            await self.host.accept_input(sid, "不同内容", delivery_id="new", source="web", interrupt=True)
        self.assertEqual(client.calls, 2)
        release.set()
        await asyncio.wait_for(self.host.wait_quiescent(sid), 30)
        self.assertIn((sid, "按新指令完成"), self.output)
        events = await SqliteJournal(self.store.require(sid)).snapshot(sid)
        self.assertEqual([event.payload.content for event in events if isinstance(event.payload, UserMessageReceived)],
                         ["旧指令", "改为新指令"])
        self.assertEqual(sum(isinstance(event.payload, DecisionCancelled) for event in events), 1)
        self.assertTrue(self.host.failures.empty())

    async def test_interrupt_input_preserves_children_for_parent_to_reclaim_selectively(self):
        from konden.assistant.subagent.subagent import project_pending, project_returned
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall

        deciding, release = asyncio.Event(), asyncio.Event()

        class SelectiveLlm(ProcessLlm):
            target = None
            reclaimed = False

            async def chat(client, messages, model, **kwargs):
                if client.target is None or is_subagent_request(kwargs["tools"]):
                    return await super().chat(messages, model, **kwargs)
                deciding.set()
                await release.wait()
                if not client.reclaimed:
                    client.reclaimed = True
                    response = LLMResponse(calls=(ToolCall(
                        "reclaim-selected", "reclaim",
                        json.dumps({"child_session_id": client.target, "reason": "新要求不再需要"}),
                    ),))
                else:
                    response = LLMResponse(content="保留剩余子任务")
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = client = SelectiveLlm(self.root)
        await self.host.store.create(PARENT, workspace_id=self.workspace.workspace_id)
        await self.host.select("web", PARENT)
        await self.host.accept_input(PARENT, "DELEGATE_CHILDREN", delivery_id="delegate")
        await until(lambda: len(list(self.root.glob("blocked-*"))) == 2)
        await until(lambda: self.host.workers[PARENT].idle_revision is not None)
        before = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        children = list(project_pending(before))
        self.assertEqual(len(children), 2)
        client.target, sibling = children

        await asyncio.wait_for(
            self.host.accept_input(PARENT, "只收回第一个子任务", delivery_id="next", interrupt=True),
            30,
        )
        await asyncio.wait_for(deciding.wait(), 30)
        for child in children:
            self.assertIn(child, self.host.workers)
            events = await SqliteJournal(self.store.require(child)).snapshot(child)
            self.assertFalse(project_returned(events))
        release.set()
        await until(
            lambda: client.target not in self.host.workers
            and self.host.workers[PARENT].idle_revision is not None
        )
        returned = await SqliteJournal(self.store.require(client.target)).snapshot(client.target)
        self.assertTrue(project_returned(returned))
        self.assertEqual(returned[-1].payload.data["reason"], "新要求不再需要")
        self.assertIn(sibling, self.host.workers)
        pending = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        self.assertEqual(set(project_pending(pending)), {sibling})

        (self.root / "release").touch()
        await asyncio.wait_for(self.host.wait_quiescent(PARENT), 30)
        returned = await SqliteJournal(self.store.require(sibling)).snapshot(sibling)
        self.assertFalse(project_returned(returned))
        self.assertIn((PARENT, "保留剩余子任务"), self.output)
        self.assertTrue(self.host.failures.empty())

    async def test_parent_instruction_redirects_child_once_even_after_parent_crash(self):
        from konden.assistant.subagent.subagent import (
            INSTRUCT,
            INSTRUCTION_FACT,
            project_pending,
            project_returned,
        )
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from konden.runtime import DomainFactCommitted, UserMessageReceived

        old_started, old_cancelled, redirected, release, accepted = (asyncio.Event() for _ in range(5))
        observed = []
        self.host.subagent_output_sink = lambda sid, _out, text: observed.append((sid, text))

        class InstructionLlm(ProcessLlm):
            target = None
            phase = "redirect"
            sent: ClassVar[set] = set()
            new_calls = 0
            child_messages = None

            async def chat(client, messages, model, **kwargs):
                if is_subagent_request(kwargs["tools"]):
                    if INSTRUCTION_FACT not in json.dumps(messages):
                        old_started.set()
                        try:
                            await asyncio.Event().wait()
                        finally:
                            old_cancelled.set()
                    client.child_messages = messages
                    client.new_calls += 1
                    redirected.set()
                    await release.wait()
                    response = LLMResponse(content="NEW_DIRECTION_DONE")
                elif client.target is None:
                    response = LLMResponse(calls=(ToolCall("delegate-one", "delegate", '{"task":"旧调查方向"}'),))
                elif client.phase not in client.sent:
                    client.sent.add(client.phase)
                    response = LLMResponse(calls=(ToolCall(f"instruct-{client.phase}", INSTRUCT, json.dumps({
                        "child_session_id": client.target, "text": "改为 NEW_DIRECTION，直接报告 NEW_DIRECTION_DONE",
                    })),))
                else:
                    response = LLMResponse(content="指令处理完毕")
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = client = InstructionLlm(self.root)
        await self.host.store.create(PARENT, workspace_id=self.workspace.workspace_id)
        await self.host.select("web", PARENT)
        await self.host.accept_input(PARENT, "开始调查", delivery_id="delegate")
        await asyncio.wait_for(old_started.wait(), 30)
        events = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        (client.target,) = project_pending(events)
        child_journal = SqliteJournal(self.store.require(client.target))
        self.assertEqual((await self.host._list_subagents(PARENT))["data"]["subagents"][0]["status"], "running")
        child_before = await child_journal.snapshot(client.target)
        instruct = self.host._instruct_child

        async def hold_ack(*args):
            result = await instruct(*args)
            accepted.set()
            await asyncio.Event().wait()
            return result

        self.host._instruct_child = hold_ack
        await self.host.accept_input(PARENT, "调整子任务方向", delivery_id="redirect", interrupt=True)
        await asyncio.wait_for(accepted.wait(), 30)
        await asyncio.wait_for(redirected.wait(), 30)
        self.assertTrue(old_cancelled.is_set())
        child_events = await child_journal.snapshot(client.target)
        self.assertEqual(child_events[:len(child_before)], child_before)
        self.assertFalse(project_returned(child_events))
        self.assertFalse(any(isinstance(e.payload, UserMessageReceived) for e in child_events))
        shown = json.dumps(client.child_messages, ensure_ascii=False)
        self.assertIn("NEW_DIRECTION", shown)
        self.assertNotIn("parent_session_id", shown)

        # The child has accepted the instruction; the parent dies before its
        # tool receipt. Recovery must resolve that receipt without interrupting again.
        self.host.workers[PARENT].process.terminate()
        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.session_id, PARENT)
        await until(lambda: PARENT not in self.host.workers)
        self.host._instruct_child = instruct
        await asyncio.wait_for(self.host.resume(PARENT), 30)
        await until(lambda: (PARENT, "指令处理完毕") in self.output)
        self.assertEqual(client.new_calls, 1)
        child_events = await child_journal.snapshot(client.target)
        self.assertEqual(sum(isinstance(e.payload, DomainFactCommitted)
                             and e.payload.fact_type == INSTRUCTION_FACT for e in child_events), 1)
        self.assertFalse(project_returned(child_events))

        release.set()
        await until(lambda: any(text == "NEW_DIRECTION_DONE" for sid, text in observed))
        await until(lambda: client.target not in self.host.workers)
        child_events = await child_journal.snapshot(client.target)
        self.assertFalse(project_returned(child_events))
        self.assertTrue((await self.host.view(PARENT)).has_open_subagents)
        status = await self.host._list_subagents(PARENT)
        self.assertEqual(status["data"]["subagents"][0]["status"], "waiting")
        client.phase = "late"
        await self.host.accept_input(PARENT, "普通回复后继续调整", delivery_id="late")
        await until(lambda: client.new_calls == 2)
        await until(lambda: client.target not in self.host.workers)
        await self.host._route("reclaim_child", client.target, {"parent_session_id": PARENT, "reason": "验收完成"})
        child_events = await child_journal.snapshot(client.target)
        self.assertTrue(project_returned(child_events))
        self.assertFalse((await self.host.view(PARENT)).has_open_subagents)
        self.assertEqual((await self.host._list_subagents(PARENT))["data"]["subagents"][0]["status"], "closed")
        late = await self.host._route("instruct_child", client.target, {
            "parent_session_id": PARENT, "command_id": "after-close", "text": "不能重开已结束协作",
        })
        self.assertEqual(late["code"], "CHILD_FINISHED")
        self.assertEqual(await child_journal.snapshot(client.target), child_events)
        self.assertTrue(self.host.failures.empty())

    async def test_parent_can_ask_twice_and_child_reply_recovery_does_not_finish_task(self):
        from konden.assistant.subagent.subagent import (
            CLOSED_FACT,
            REPLY_FACT,
            RETURN_FACT,
            project_pending,
            project_returned,
        )
        from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
        from konden.runtime import DomainFactCommitted, UserMessageReceived, replay

        started, accepted, continued_one, continued_two, finish = (asyncio.Event() for _ in range(5))

        class InteractiveLlm(ProcessLlm):
            target = None
            phase = "ONE"
            asked: ClassVar[set] = set()
            replied: ClassVar[set] = set()

            async def chat(client, messages, model, **kwargs):
                text = json.dumps(messages)
                if is_subagent_request(kwargs["tools"]):
                    if "QUESTION_ONE" not in text:
                        started.set()
                        await asyncio.Event().wait()
                    stage = "TWO" if "QUESTION_TWO" in text else "ONE"
                    if stage not in client.replied:
                        client.replied.add(stage)
                        response = LLMResponse(content=f"CHILD_PROGRESS_{stage}", calls=(ToolCall("check", "read_file", '{"path":"input.txt"}'),) if stage == "ONE" else ())
                    else:
                        (continued_two if stage == "TWO" else continued_one).set()
                        if stage == "ONE":
                            await asyncio.Event().wait()
                        await finish.wait()
                        response = LLMResponse(content="FINAL_DONE")
                elif client.target is None:
                    response = LLMResponse(calls=(ToolCall("delegate-one", "delegate", '{"task":"持续调查"}'),))
                elif client.phase not in client.asked:
                    client.asked.add(client.phase)
                    response = LLMResponse(calls=(ToolCall(f"ask-{client.phase}", "instruct_subagent", json.dumps({
                        "child_session_id": client.target, "text": f"QUESTION_{client.phase}，说明进度后继续原任务",
                    })),))
                else:
                    stage = "TWO" if "CHILD_PROGRESS_TWO" in text else "ONE"
                    response = LLMResponse(content=f"PARENT_SAW_{stage}")
                return LLMCallResult(response, LLMUsage(input_tokens=10, output_tokens=5))

        self.host.llm = client = InteractiveLlm(self.root)
        await self.host.store.create(PARENT, workspace_id=self.workspace.workspace_id)
        await self.host.select("web", PARENT)
        await self.host.accept_input(PARENT, "委派调查", delivery_id="delegate")
        await asyncio.wait_for(started.wait(), 30)
        events = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        (client.target,) = project_pending(events)
        reply = self.host._child_message

        async def hold_reply_ack(*args):
            result = await reply(*args)
            accepted.set()
            await asyncio.Event().wait()
            return result

        self.host._child_message = hold_reply_ack
        await self.host.accept_input(PARENT, "先问一次进度", delivery_id="ask-one", interrupt=True)
        await asyncio.wait_for(accepted.wait(), 30)
        await until(lambda: (PARENT, "PARENT_SAW_ONE") in self.output)
        self.assertTrue((await self.host.view(PARENT)).has_open_subagents)
        child_journal = SqliteJournal(self.store.require(client.target))
        self.assertFalse(project_returned(await child_journal.snapshot(client.target)))

        # The parent has received the reply, but its acknowledgement has not
        # reached the child. Recovery must not turn this send into task failure.
        self.host.workers[client.target].process.terminate()
        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.session_id, client.target)
        await until(lambda: client.target not in self.host.workers)
        self.host._child_message = reply
        await asyncio.wait_for(self.host.resume(client.target), 30)
        await asyncio.wait_for(continued_one.wait(), 30)
        self.assertFalse(project_returned(await child_journal.snapshot(client.target)))
        events = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        replies = [e.payload for e in events if isinstance(e.payload, DomainFactCommitted)
                   and e.payload.fact_type == REPLY_FACT]
        self.assertEqual([e.data["text"] for e in replies], ["CHILD_PROGRESS_ONE"])

        client.phase = "TWO"
        await self.host.accept_input(PARENT, "再问一次进度", delivery_id="ask-two", interrupt=True)
        await until(lambda: (PARENT, "PARENT_SAW_TWO") in self.output)
        self.assertTrue((await self.host.view(PARENT)).has_open_subagents)
        await until(lambda: client.target not in self.host.workers)
        self.assertEqual((await self.host._list_subagents(PARENT))["data"]["subagents"][0]["status"], "waiting")
        await self.host._route("reclaim_child", client.target, {"parent_session_id": PARENT, "reason": "两次问答已验收"})
        child_events = await child_journal.snapshot(client.target)
        self.assertFalse(any(isinstance(e.payload, UserMessageReceived) for e in child_events))
        self.assertEqual(sum(isinstance(e.payload, DomainFactCommitted)
                             and e.payload.fact_type == RETURN_FACT for e in child_events), 1)
        events = await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT)
        replies = [e.payload for e in events if isinstance(e.payload, DomainFactCommitted)
                   and e.payload.fact_type == REPLY_FACT]
        self.assertEqual([e.data["text"] for e in replies], ["CHILD_PROGRESS_ONE", "CHILD_PROGRESS_TWO"])
        self.assertTrue(all(e.data["child_session_id"] == client.target for e in replies))
        self.assertEqual(sum(isinstance(e.payload, DomainFactCommitted)
                             and e.payload.fact_type == CLOSED_FACT for e in events), 1)
        late = await self.host._child_message(client.target, {"command_id": "late", "text": "late"})
        self.assertEqual(late["code"], "CHILD_FINISHED")
        first_reply = next(command.command.command_id for command in replay(client.target, child_events).state.commands
                           if command.command.effect.name == "deliver" and command.command.effect.argument_dict()["text"] == "CHILD_PROGRESS_ONE")
        repeated = await self.host._child_message(client.target, {
            "command_id": first_reply, "text": "CHILD_PROGRESS_ONE",
        })
        self.assertEqual(repeated["code"], "REPLY_SENT")
        self.assertEqual(await SqliteJournal(self.store.require(PARENT)).snapshot(PARENT), events)
        self.assertTrue(self.host.failures.empty())

    async def test_unselected_busy_worker_stops_only_after_work_finishes(self):
        await self.host.store.create("one", workspace_id=self.workspace.workspace_id)
        await self.host.select("cli", "one")
        await self.host.receive_user_message(
            "one", "BLOCK_PROCESS", delivery_id="input"
        )
        await until(lambda: list(self.root.glob("blocked-*")))

        await self.host.release("cli")
        self.assertIn("one", self.host.workers)

        (self.root / "release").touch()
        await until(lambda: ("one", "done") in self.output)
        await until(lambda: "one" not in self.host.workers)

    async def test_failed_selection_keeps_previous_owner_mapping(self):
        from datetime import datetime

        from konden.assistant.host.ipc import WorkerFailed
        from konden.runtime import UserMessageReceived
        from konden.runtime.events import DeliveryIdentity, EventDraft

        await self.host.store.create("old", workspace_id=self.workspace.workspace_id)
        await self.host.select("cli", "old")
        await self.host.store.create("broken", workspace_id=self.workspace.workspace_id)
        await SqliteJournal(self.store.require("broken")).accept_delivery(
            EventDraft(
                event_id="broken-input",
                session_id="broken",
                payload=UserMessageReceived("start"),
                occurred_at=datetime.now(UTC),
                delivery=DeliveryIdentity("test", "broken-input"),
            )
        )
        self.host.config_factory = partial(
            failing_startup_config, self.root, "config"
        )

        with self.assertRaises(WorkerFailed):
            await self.host.select("cli", "broken")

        self.assertEqual(self.host.selections["cli"], "old")
        self.assertNotIn("broken", self.host.workers)

    async def test_blocking_worker_and_crash_do_not_stop_another(self):
        await self.host.store.create("blocked", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message(
            "blocked", "BLOCK_PROCESS", delivery_id="a"
        )
        await until(lambda: list(self.root.glob("blocked-*")))
        await self.host.store.create("crash", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message("crash", "CRASH_PROCESS", delivery_id="b")
        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.failure.exception_type, "builtins.RuntimeError")
        self.assertIn("intentional worker crash", failure.failure.traceback)
        await self.host.store.create("healthy", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message("healthy", "hello", delivery_id="c")
        await until(lambda: ("healthy", "done") in self.output)
        self.assertIn("blocked", self.host.workers)
        (self.root / "release").touch()
        await until(lambda: ("blocked", "done") in self.output)

    async def test_startup_recovers_idle_parents_children_without_selecting_parent(self):
        await self.host.store.create("unrelated", workspace_id=self.workspace.workspace_id)
        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.host.receive_user_message(
            "parent", "DELEGATE_CHILDREN", delivery_id="input"
        )
        await until(lambda: len(list(self.root.glob("blocked-*"))) == 2)
        await until(lambda: "parent" not in self.host.workers)
        from konden.assistant.sessions import session_view
        from konden.runtime import replay

        before = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertFalse(session_view(replay("parent", before).state).should_wake)
        unrelated_before = await SqliteJournal(self.store.require("unrelated")).snapshot("unrelated")
        await self.host.close()
        (self.root / "release").touch()
        self.host = self.new_host()
        self.assertEqual(self.host.workers, {})
        await asyncio.wait_for(self.host.resume_unfinished_sessions(), 30)
        await until(lambda: not self.host.workers and not self.host.watchers)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertEqual(len(project_reclaimed(events)), 0)
        self.assertEqual(len(project_delegations(events)), 2)
        self.assertEqual(len([e for e in events if getattr(e.payload, "fact_type", None) == "subagent.reply"]), 2)
        unrelated = await SqliteJournal(
            self.store.require("unrelated")
        ).snapshot("unrelated")
        self.assertEqual(len(project_delegations(unrelated)), 0)
        self.assertEqual(len(project_reclaimed(unrelated)), 0)
        self.assertEqual(unrelated, unrelated_before)
        self.assertTrue(self.host.failures.empty())
        # Open collaboration alone must not manufacture another model decision.
        await self.host.close()
        self.host = self.new_host()
        await asyncio.wait_for(self.host.resume_unfinished_sessions(), 30)
        await until(lambda: not self.host.workers and not self.host.watchers)
        self.assertEqual(await SqliteJournal(self.store.require("parent")).snapshot("parent"), events)
        self.assertTrue(self.host.failures.empty())

    async def test_child_recovery_preserves_unfinished_read_and_reports_once(self):
        from konden.runtime import DispatchAttemptStarted

        self.host.config_factory = partial(interrupted_read_config, self.root)
        (self.root / "release").touch()
        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.host._route(
            "create_child",
            CHILD,
            child_task("READ_THEN_REPORT"),
        )
        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertEqual(failure.failure.exception_type, "ProcessExit")
        self.assertIn("exit code 1", failure.failure.message)
        await until(lambda: not self.host.workers and not self.host.watchers)
        journal = SqliteJournal(self.store.require(CHILD))
        before = await journal.snapshot(CHILD)
        started = next(
            e.event_id for e in before if isinstance(e.payload, DispatchAttemptStarted)
        )
        await asyncio.wait_for(self.host.resume(CHILD), 30)
        self.assertFalse((self.root / "resumed-before-recovery").exists())
        await until(lambda: not self.host.workers and not self.host.watchers)
        after = await journal.snapshot(CHILD)
        self.assertEqual(after[:len(before)], before)
        self.assertIn(started, {e.event_id for e in after})
        self.assertFalse((self.root / "read-retried").exists())
        from konden.assistant.subagent.subagent import CLOSED_FACT, RETURN_FACT
        from konden.runtime import CommandPhase, DomainFactCommitted, StateProjector
        state = StateProjector().project(CHILD, after).state
        self.assertEqual(state.commands[0].phase, CommandPhase.UNKNOWN)
        self.assertEqual(sum(
            isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == RETURN_FACT
            for e in after
        ), 1)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertEqual(project_reclaimed(events), frozenset({CHILD}))
        report = next(e for e in events if isinstance(e.payload, DomainFactCommitted)
                      and e.payload.fact_type == CLOSED_FACT)
        self.assertTrue(report.payload.requests_decision)
        self.assertIn("执行中断", report.payload.data["failure"])
        await asyncio.wait_for(self.host.resume(CHILD), 30)
        await until(lambda: not self.host.workers and not self.host.watchers)
        self.assertEqual(await journal.snapshot(CHILD), after)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertEqual(sum(
            isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == CLOSED_FACT
            for e in events
        ), 1)
        self.assertTrue(self.host.failures.empty())

    async def test_child_unexpected_crash_is_reported_then_still_exposed(self):
        from konden.assistant.subagent.subagent import CLOSED_FACT
        from konden.runtime import DomainFactCommitted

        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.host._route(
            "create_child",
            CHILD,
            child_task("CRASH_PROCESS"),
        )
        failure = await asyncio.wait_for(self.host.wait_failure(), 30)
        self.assertIn("intentional worker crash", failure.failure.message)
        await until(lambda: not self.host.workers and not self.host.watchers)
        events = await SqliteJournal(self.store.require("parent")).snapshot("parent")
        self.assertEqual(project_reclaimed(events), frozenset({CHILD}))
        report = next(
            event.payload
            for event in events
            if isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type == CLOSED_FACT
        )
        self.assertIn("intentional worker crash", report.data["failure"])
        self.assertIn("Traceback", report.data["failure"])

    async def test_parent_reclaim_stops_child_and_does_not_resume_it(self):
        from konden.assistant.subagent.subagent import CLOSED_FACT, RETURN_FACT
        from konden.runtime import DomainFactCommitted

        await self.host.store.create("parent", workspace_id=self.workspace.workspace_id)
        await self.host._route(
            "create_child",
            CHILD,
            child_task("read something"),
        )
        await until(lambda: list(self.root.glob("blocked-*")))
        await self.host._route(
            "reclaim_child",
            CHILD,
            {"parent_session_id": "parent", "reason": "stop"},
        )
        await until(lambda: CHILD not in self.host.workers)
        await until(lambda: not self.host.watchers or CHILD not in self.host.workers)
        self.assertTrue(self.host.failures.empty())

        child_events = await SqliteJournal(self.store.require(CHILD)).snapshot(
            CHILD
        )
        returned = next(
            event.payload
            for event in child_events
            if isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type == RETURN_FACT
        )
        self.assertEqual(returned.data["reason"], "stop")

        parent_events = await SqliteJournal(self.store.require("parent")).snapshot(
            "parent"
        )
        report = next(
            event.payload
            for event in parent_events
            if isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type == CLOSED_FACT
        )
        self.assertIs(report.requests_decision, False)
        self.assertEqual(project_reclaimed(parent_events), frozenset({CHILD}))

        await asyncio.wait_for(self.host.resume("parent"), 30)
        await until(lambda: not self.host.workers and not self.host.watchers)
        self.assertNotIn(CHILD, self.host.workers)
        self.assertTrue(self.host.failures.empty())
