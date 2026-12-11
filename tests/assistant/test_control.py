from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from pydantic import BaseModel, ConfigDict
import pytest

from konden.assistant.context.projection import ModelContextProjector
from konden.assistant.control import (
    CONTROL_APPROVED,
    CONTROL_EXECUTION_STARTED,
    CONTROL_FAILED,
    CONTROL_PROPOSED,
    CONTROL_REJECTED,
    CONTROL_SOURCE,
    CONTROL_SUCCEEDED,
    AssistantControlPlane,
    ControlDecisionConflict,
    project_control,
    project_control_message,
    project_pending_approvals,
    recover_control_attempts,
    request_id_for,
)
from konden.assistant.decision import JournalBackedLlmDecisionMaker
from konden.assistant.delivery import PreviewEmitter
from konden.assistant.loop_guard import LoopGuard
from konden.assistant.sessions import AssistantSessions
from konden.assistant.toolsets import ToolSurface
from konden.llm.api import LLMCallResult, LLMResponse, LLMUsage, ToolCall
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    CommandPhase,
    DomainFactCommitted,
    SqliteJournal,
    StepCommitted,
    UserMessageReceived,
)
from konden.runtime.json_values import thaw_value
from konden.tools.control import (
    ControlApprovalExecution,
    ControlApprovalProposal,
    ControlOperation,
    ControlPreparationFailure,
)
from konden.tools.spec import PydanticParameters, ToolSpec
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.fixtures.bots import bot_journal
from tests.fixtures.memory_journal import MemoryJournal
from tests.fixtures.output import output_bindings
from tests.fixtures.projection import project_chat_messages
from tests.session_scheduler import SettlingScheduler, settle_session

SESSION_ID = "control-session"
PROPOSAL_NAME = "propose_test_control"


class ProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str


class ApprovalHandler:
    action = "test.install"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.payloads: list[object] = []

    async def execute(self, payload):
        self.payloads.append(payload)
        if self.fail:
            raise RuntimeError("approval execution failed")
        return ControlApprovalExecution(True, "安装完成")


class ControlLlm:
    def __init__(self, *, values=("frozen",), read=False) -> None:
        self.values = values
        self.read = read
        self.calls = 0
        self.messages = []
        self.schemas = []

    async def chat(self, _messages, _model, *, tools=None):
        self.calls += 1
        self.messages.append(_messages)
        self.schemas.append(tools)
        calls = ()
        if self.calls == 1:
            names = {tool["function"]["name"] for tool in tools}
            if PROPOSAL_NAME not in names:
                raise AssertionError("control schema missing")
            calls = tuple(ToolCall(f"control-{i}", PROPOSAL_NAME, json.dumps({"value": value}))
                          for i, value in enumerate(self.values))
            if self.read:
                calls = (*calls, ToolCall("read", "read_file", "{}"))
        return LLMCallResult(
            LLMResponse(content="done", calls=calls),
            LLMUsage(input_tokens=1, output_tokens=1),
        )


class EmptyTools:
    def schemas(self):
        return []


class OpenControlManagement:
    def schemas(self, _session_id, _state):
        return []

    def control_names(self, _session_id, _state):
        return frozenset({PROPOSAL_NAME})

    def catalog_instruction(self, _session_id, _state):
        return "test management"


class WakeRecorder:
    def __init__(self) -> None:
        self.woken: list[str] = []

    async def wake(self, session_id: str) -> None:
        self.woken.append(session_id)


class EmptyCatalog:
    def rehydrate(self, _session_id, _events):
        return None

    async def sync(self, _runtime, _session_id):
        return None


class LostControlResultJournal(SqliteJournal):
    def __init__(self, path):
        super().__init__(path)
        self.result_reached = asyncio.Event()

    async def record_attempt_fact(self, draft):
        if (isinstance(draft.payload, CommandOutcomeReceived)
                and draft.payload.outcome.value["code"] == "CONTROL_SUBMITTED"):
            self.result_reached.set()
            await asyncio.Event().wait()
        return await super().record_attempt_fact(draft)


def _operation(propose, handler: ApprovalHandler | None = None) -> ControlOperation:
    return ControlOperation(
        "test",
        ToolSpec(
            PROPOSAL_NAME,
            "提交测试控制方案。",
            PydanticParameters(ProposalInput),
            propose,
            control_boundary=True,
        ),
        ApprovalHandler() if handler is None else handler,
    )


def _decision_maker(journal, llm, control, *, projector=None):
    return JournalBackedLlmDecisionMaker(
        journal,
        llm,
        "test-model",
        compact_threshold_tokens=200000,
        environment="<environment />",
        surface=ToolSurface(base_schemas=[{"type": "function", "function": {
            "name": "read_file", "description": "读取文件", "parameters": {"type": "object"},
        }}]),
        skill_tools=EmptyTools(),
        cli_tools=EmptyTools(),
        control=control,
        management=OpenControlManagement(),
        projector=(
            ModelContextProjector(gateway=MemoryArtifactGateway())
            if projector is None
            else projector
        ),
        loop_guard=LoopGuard(),
        preview=PreviewEmitter(),
    )


def _runtime(journal, control, *, llm=None, projector=None, extra_bindings=None):
    return AgentRuntime(
        journal,
        _decision_maker(
            journal,
            ControlLlm() if llm is None else llm,
            control,
            projector=projector,
        ),
        {**control.bindings(journal), **output_bindings(lambda _session_id, _output_id, _text: None),
         **(extra_bindings or {})},
    )


def _facts(events, fact_type: str) -> list[DomainFactCommitted]:
    return [
        event.payload
        for event in events
        if isinstance(event.payload, DomainFactCommitted)
        and event.payload.fact_type == fact_type
    ]


async def _proposal(_input: ProposalInput):
    return ControlApprovalProposal(
        "test.install",
        {"value": _input.value},
        f"安装 {_input.value}",
        "测试风险",
    )


async def _build_pending(*, handler=None):
    journal = MemoryJournal()
    control = AssistantControlPlane((_operation(_proposal, handler),))
    runtime = _runtime(journal, control)
    await runtime.receive_user_message(SESSION_ID, "安装它", delivery_id="user-1")
    await settle_session(runtime, SESSION_ID)
    request = project_pending_approvals(await journal.snapshot(SESSION_ID))[0]
    assert request is not None
    return journal, runtime, control, request


def _sessions(runtime, control, scheduler=None) -> AssistantSessions:
    return AssistantSessions(
        runtime,
        ToolSurface(),
        WakeRecorder() if scheduler is None else scheduler,
        control=control,
        management=SimpleNamespace(),
        catalog=EmptyCatalog(),
    )


def _recovery_config(workspace):
    from konden.assistant.host import worker
    from tests.fixtures.session_worker import config_for

    class Handler(ApprovalHandler):
        async def execute(self, payload):
            with (workspace / "control-executions.txt").open("a", encoding="utf-8") as target:
                target.write(payload["value"] + "\n")
            return await super().execute(payload)

    build = worker.build_assistant_assembly

    async def assembly(*args, **kwargs):
        result = await build(*args, **kwargs)
        result.sessions._control = AssistantControlPlane((_operation(_proposal, Handler()),))
        return result

    worker.build_assistant_assembly = assembly
    return config_for(workspace)


@pytest.mark.process
class StartupControlRecoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_startup_resumes_committed_control_work_with_no_automatic_retry(self):
        from konden.assistant.host.session_store import SessionStore
        from konden.assistant.host.supervisor import HostSupervisor
        from konden.assistant.sessions import session_view
        from konden.paths import KondenHome
        from konden.runtime import SqliteJournal, replay
        from tests.assistant.test_supervisor import until
        from tests.fixtures.session_worker import ProcessLlm

        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            home = KondenHome(root / "home")
            store = SessionStore(home.runtime_sessions_root)

            def host():
                return HostSupervisor(
                    store, partial(_recovery_config, root), home, lambda *_: None, llm=ProcessLlm(root),
                )

            owner = host()
            before = {}
            try:
                for phase in ("proposed", "approved", "execution_started", "submission"):
                    await store.create(phase, directory=root)
                    await bot_journal(store.journal(phase), phase, root)
                    journal = (LostControlResultJournal(store.require(phase)) if phase == "submission"
                               else SqliteJournal(store.require(phase)))
                    control = AssistantControlPlane((_operation(_proposal),))
                    runtime = _runtime(journal, control)
                    await runtime.receive_user_message(phase, "安装它", delivery_id="input")
                    if phase == "submission":
                        await runtime.advance(phase)
                        await asyncio.wait_for(journal.result_reached.wait(), 2)
                        await runtime.dispatcher.close()
                    else:
                        await settle_session(runtime, phase)

                    async def commit(outcome):
                        await runtime.receive_domain_fact(
                            phase, outcome.fact_type, dict(outcome.data), source=CONTROL_SOURCE,
                            delivery_id=outcome.delivery_id, requests_decision=outcome.requests_decision,
                        )

                    if phase in {"approved", "execution_started"}:
                        request = project_pending_approvals(await journal.snapshot(phase))[0]
                        await commit(control.decision_outcome(request, approved=True))
                        if phase == "execution_started":
                            await commit(control.execution_started_outcome(request))
                    before[phase] = await journal.snapshot(phase)
                    if phase != "submission":
                        self.assertFalse(session_view(replay(phase, before[phase]).state).should_wake)
                    await runtime.dispatcher.close()
            finally:
                await owner.close()

            for _restart in range(2):
                owner = host()
                try:
                    await asyncio.wait_for(owner.resume_unfinished_sessions(), 30)
                    await until(lambda: not owner.workers and not owner.watchers)
                    self.assertTrue(owner.failures.empty())
                    self.assertEqual((root / "control-executions.txt").read_text(encoding="utf-8"), "frozen\n")
                    for phase in before:
                        events = await SqliteJournal(store.require(phase)).snapshot(phase)
                        state = project_control(events)
                        if phase == "approved":
                            self.assertEqual(state.states[-1].phase, "succeeded")
                            self.assertEqual(len(_facts(events, CONTROL_EXECUTION_STARTED)), 1)
                            self.assertEqual(len(_facts(events, CONTROL_SUCCEEDED)), 1)
                        elif phase == "submission":
                            self.assertEqual(len(_facts(events, CONTROL_PROPOSED)), 1)
                            command = next(c for c in replay(phase, events).state.commands
                                           if c.command.effect.name == PROPOSAL_NAME)
                            self.assertIs(command.phase, CommandPhase.TERMINAL)
                            self.assertEqual(command.outcome.value["code"], "CONTROL_SUBMITTED")
                        else:
                            self.assertEqual(events, before[phase])
                finally:
                    await owner.close()


class ConversationalControlTest(unittest.IsolatedAsyncioTestCase):
    async def test_old_step_metadata_is_rejected_without_migration(self):
        journal, _runtime, _control, _request = await _build_pending()
        events = tuple(
            replace(event, payload=replace(event.payload, decision_metadata={"control_request": {}}))
            if isinstance(event.payload, StepCommitted) else event
            for event in await journal.snapshot(SESSION_ID)
        )
        with self.assertRaisesRegex(ValueError, "旧格式控制请求"):
            project_control(events)

    async def test_control_and_file_read_share_one_followup_after_both_results(self):
        from konden.runtime import ToolBinding

        journal = MemoryJournal()
        control = AssistantControlPlane((_operation(_proposal),))
        read_started, release_read = asyncio.Event(), asyncio.Event()

        async def read(_context, _arguments):
            read_started.set()
            await release_read.wait()
            return {"ok": True, "code": "FILE_READ", "data": {"content": "文件正文"}}

        llm = ControlLlm(read=True)
        runtime = _runtime(journal, control, llm=llm, extra_bindings={"read_file": ToolBinding(read)})
        scheduler = SettlingScheduler(runtime, SESSION_ID)
        try:
            await runtime.receive_user_message(SESSION_ID, "提案并读文件", delivery_id="input")
            await scheduler.wake(SESSION_ID)
            await asyncio.wait_for(read_started.wait(), 2)
            while not project_pending_approvals(await journal.snapshot(SESSION_ID)):
                await asyncio.sleep(0)
            self.assertEqual(llm.calls, 1)
            release_read.set()
            await scheduler.join()
            self.assertEqual(llm.calls, 2)
            results = [json.loads(m["content"]) for m in llm.messages[-1] if m["role"] == "tool"]
            self.assertEqual({r["code"] for r in results}, {"CONTROL_SUBMITTED", "FILE_READ"})
            self.assertIn("已提交给用户决定", json.dumps(results, ensure_ascii=False))
            self.assertIn("文件正文", json.dumps(results, ensure_ascii=False))
            request = project_pending_approvals(await journal.snapshot(SESSION_ID))[0]
            self.assertEqual(request.id, request_id_for(request.command_id))
        finally:
            await scheduler.close()

    async def test_two_pending_requests_resolve_in_reverse_order_and_each_continue_once(self):
        journal = MemoryJournal()
        handler = ApprovalHandler()
        control = AssistantControlPlane((_operation(_proposal, handler),))
        llm = ControlLlm(values=("first", "second"))
        runtime = _runtime(journal, control, llm=llm)
        scheduler = SettlingScheduler(runtime, SESSION_ID)
        sessions = _sessions(runtime, control, scheduler)
        try:
            await runtime.receive_user_message(SESSION_ID, "提交两个", delivery_id="input")
            await scheduler.wake(SESSION_ID)
            await scheduler.join()
            first, second = project_pending_approvals(await journal.snapshot(SESSION_ID))
            self.assertEqual(llm.calls, 2)
            self.assertIn(PROPOSAL_NAME, {t["function"]["name"] for t in llm.schemas[-1]})
            await sessions.resolve_control(SESSION_ID, second.id, approved=True)
            await scheduler.join()
            self.assertEqual(llm.calls, 3)
            self.assertEqual(handler.payloads, [{"value": "second"}])
            self.assertEqual(project_pending_approvals(await journal.snapshot(SESSION_ID)), (first,))
            await sessions.resolve_control(SESSION_ID, first.id, approved=False)
            await scheduler.join()
            self.assertEqual(llm.calls, 4)
            self.assertEqual(project_pending_approvals(await journal.snapshot(SESSION_ID)), ())
            shown = json.dumps(llm.messages[-1], ensure_ascii=False)
            self.assertIn("安装 first", shown)
            self.assertIn("用户已拒绝", shown)
            self.assertNotIn("request_id", shown)
            self.assertNotIn('"action"', shown)
        finally:
            await scheduler.close()

    async def test_slow_execution_does_not_block_another_request(self):
        started, release = asyncio.Event(), asyncio.Event()

        class SlowHandler(ApprovalHandler):
            async def execute(self, payload):
                if payload["value"] == "first":
                    started.set()
                    await release.wait()
                return await super().execute(payload)

        journal = MemoryJournal()
        handler = SlowHandler()
        control = AssistantControlPlane((_operation(_proposal, handler),))
        runtime = _runtime(journal, control, llm=ControlLlm(values=("first", "second")))
        await runtime.receive_user_message(SESSION_ID, "提交两个", delivery_id="input")
        await settle_session(runtime, SESSION_ID)
        first, second = project_pending_approvals(await journal.snapshot(SESSION_ID))
        sessions = _sessions(runtime, control)
        running = asyncio.create_task(sessions.resolve_control(SESSION_ID, first.id, approved=True))
        try:
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.wait_for(sessions.resolve_control(SESSION_ID, second.id, approved=True), 2)
            self.assertEqual(handler.payloads, [{"value": "second"}])
            self.assertFalse(running.done())
        finally:
            release.set()
            await running

    async def test_committed_proposal_recovers_missing_command_result_without_preparing_again(self):
        # Kill at the reachable gap between proposal commit and command result commit.
        prepared = []

        async def propose(input_data):
            prepared.append(input_data.value)
            return await _proposal(input_data)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            journal = LostControlResultJournal(path)
            control = AssistantControlPlane((_operation(propose),))
            runtime = _runtime(journal, control)
            await runtime.receive_user_message(SESSION_ID, "安装它", delivery_id="input")
            await runtime.advance(SESSION_ID)
            await asyncio.wait_for(journal.result_reached.wait(), 2)
            await runtime.dispatcher.close()
            restarted = SqliteJournal(path)
            await restarted.prepare_recovery(SESSION_ID)
            await recover_control_attempts(restarted, SESSION_ID)
            await recover_control_attempts(restarted, SESSION_ID)
            events = await restarted.snapshot(SESSION_ID)
            self.assertEqual(prepared, ["frozen"])
            self.assertEqual(len(_facts(events, CONTROL_PROPOSED)), 1)
            state = runtime.projector.project(SESSION_ID, events).state
            command = next(c for c in state.commands if c.command.effect.name == PROPOSAL_NAME)
            self.assertIs(command.phase, CommandPhase.TERMINAL)
            self.assertTrue(command.outcome.value["ok"])
            self.assertEqual(command.outcome.value["code"], "CONTROL_SUBMITTED")

    async def test_pending_proposals_survive_compaction_and_do_not_defer_it(self):
        from konden.assistant.artifacts import FileArtifactGateway
        from konden.assistant.compact.core import CompactBoundary, CompactContext
        from konden.assistant.compact.host import CompactHost

        journal = MemoryJournal()
        control = AssistantControlPlane((_operation(_proposal),))
        llm = ControlLlm(values=("first", "second"))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            projector = ModelContextProjector(gateway=FileArtifactGateway(root))
            decision = _decision_maker(journal, llm, control, projector=projector)
            runtime = AgentRuntime(journal, decision, {
                **control.bindings(journal), **output_bindings(lambda *_: None),
            })
            await runtime.receive_user_message(SESSION_ID, "提交两个", delivery_id="input")
            await settle_session(runtime, SESSION_ID)
            context = CompactContext(SESSION_ID, await journal.snapshot(SESSION_ID), projector, None)
            decision._compact = context
            config = SimpleNamespace(model_name="test-model", reasoning_effort=None, compact_threshold_tokens=1)
            boundary_calls = []

            async def transport(operation, _sid, arguments):
                boundary_calls.append((operation, arguments))
                return "continue"

            boundary = CompactBoundary(runtime, decision, context, config, transport)
            self.assertTrue(await boundary.before_advance())
            self.assertEqual(boundary_calls, [("compact_boundary", {"pressure": True})])
            snapshot = await boundary.snapshot()
            self.assertTrue(snapshot["safe"])
            host = CompactHost(SimpleNamespace(store=SimpleNamespace(root=root)))
            job = host.store.start(SESSION_ID, snapshot)
            host.store.finish(job["reader"], "较早对话的摘要。")
            job = host.store.job(SESSION_ID)
            host.prepare_window(job, snapshot)
            publication = json.loads(host.store.job(SESSION_ID)["prepared"])
            self.assertTrue(await boundary.publish(publication))
            await runtime.receive_user_message(SESSION_ID, "压缩后继续", delivery_id="after")
            await settle_session(runtime, SESSION_ID)
            shown = json.dumps(llm.messages[-1], ensure_ascii=False)
            self.assertIn("assistant.control.outstanding", shown)
            self.assertIn("安装 first", shown)
            self.assertIn("安装 second", shown)
            self.assertIn("不用重复提交", shown)
            self.assertNotIn("request_id", shown)
            self.assertEqual(len(project_pending_approvals(await journal.snapshot(SESSION_ID))), 2)

    async def test_model_sees_proposal_status_without_internal_payload(self):
        journal, runtime, _control, request = await _build_pending()
        events = await journal.snapshot(SESSION_ID)
        proposal = _facts(events, CONTROL_PROPOSED)[0]
        self.assertEqual(thaw_value(proposal.data["payload"]), {"value": "frozen"})
        self.assertEqual(dict(request.payload), {"value": "frozen"})
        messages = project_chat_messages(
            events, runtime.projector.project_visible(SESSION_ID, events), "sys",
        )
        fact = next(
            json.loads(message["content"])["data"]
            for message in messages
            if message["role"] == "user" and CONTROL_PROPOSED in message["content"]
        )
        self.assertNotIn("payload", fact)
        self.assertEqual(fact["summary"], request.summary)
        self.assertIn("尚未执行", fact["status"])

    async def test_preparation_runs_after_command_commit_and_known_results_need_no_proposal(self):
        # A rejected preparation must still close its own tool call and continue the batch.
        for result in (ControlPreparationFailure({"ok": False, "code": "SOURCE_UNAVAILABLE"}),
                       {"ok": False, "code": "ALREADY_INSTALLED"}):
            journal = MemoryJournal()
            observed_commands = []

            async def propose(_input):
                events = await journal.snapshot(SESSION_ID)
                observed_commands.extend(c for e in events if isinstance(e.payload, StepCommitted)
                                         for c in e.payload.step.commands if c.effect.name == PROPOSAL_NAME)
                return result

            control = AssistantControlPlane((_operation(propose),))
            llm = ControlLlm()
            runtime = _runtime(journal, control, llm=llm)
            await runtime.receive_user_message(SESSION_ID, "安装它", delivery_id="input")
            await settle_session(runtime, SESSION_ID)
            self.assertEqual(len(observed_commands), 1)
            self.assertEqual(project_control(await journal.snapshot(SESSION_ID)).states, ())
            self.assertEqual(llm.calls, 2)

    async def test_unknown_preparation_error_bubbles_without_proposal(self):
        async def broken(_input):
            raise RuntimeError("probe bug")

        journal = MemoryJournal()
        control = AssistantControlPlane((_operation(broken),))
        runtime = _runtime(journal, control)
        await runtime.receive_user_message(SESSION_ID, "安装它", delivery_id="input")
        with self.assertRaisesRegex(RuntimeError, "probe bug"):
            await settle_session(runtime, SESSION_ID)
        self.assertEqual(project_control(await journal.snapshot(SESSION_ID)).states, ())

    async def test_chat_text_leaves_a_pending_proposal_for_explicit_resolution(self):
        handler = ApprovalHandler()
        journal, runtime, control, request = await _build_pending(handler=handler)
        sessions = _sessions(runtime, control)

        for answer in ("yes", "no"):
            with self.subTest(answer=answer):
                view = await sessions.accept_input(
                    SESSION_ID, answer, delivery_id=f"chat-{answer}", source="web",
                )
                self.assertEqual(view.control_approvals[0].request_id, request.id)
        events = await journal.snapshot(SESSION_ID)
        self.assertEqual(
            [event.payload.content for event in events
             if isinstance(event.payload, UserMessageReceived)
             and event.delivery is not None and event.delivery.source == "web"],
            ["yes", "no"],
        )
        self.assertEqual(handler.payloads, [])

    async def test_approval_records_decision_start_and_terminal_before_wake(self):
        handler = ApprovalHandler()
        journal, runtime, control, request = await _build_pending(handler=handler)
        scheduler = WakeRecorder()
        sessions = _sessions(runtime, control, scheduler)

        message = await sessions.resolve_control(
            SESSION_ID,
            request.id,
            approved=True,
        )

        self.assertEqual(message, "安装完成")
        self.assertEqual(await sessions.resolve_control(SESSION_ID, request.id, approved=True), message)
        self.assertEqual(len(handler.payloads), 1)
        events = await journal.snapshot(SESSION_ID)
        phases = [
            event.payload.fact_type
            for event in events
            if isinstance(event.payload, DomainFactCommitted)
            and event.payload.fact_type.startswith(f"{CONTROL_SOURCE}.")
        ]
        self.assertEqual(
            phases,
            [CONTROL_PROPOSED, CONTROL_APPROVED, CONTROL_EXECUTION_STARTED, CONTROL_SUCCEEDED],
        )
        self.assertEqual(scheduler.woken, [SESSION_ID])
        self.assertEqual(project_control(events).states[-1].phase, "succeeded")
        messages = project_chat_messages(
            events, runtime.projector.project_visible(SESSION_ID, events), "sys",
        )
        model_facts = [
            json.loads(message["content"])["data"]
            for message in messages
            if message["role"] == "user"
            and any(kind in message["content"] for kind in (CONTROL_EXECUTION_STARTED, CONTROL_SUCCEEDED))
        ]
        self.assertEqual(len(model_facts), 2)
        self.assertTrue(all("execution_id" not in fact for fact in model_facts))
        self.assertEqual(model_facts[-1]["message"], "安装完成")

    async def test_rejection_is_terminal_and_idempotent(self):
        journal, runtime, control, request = await _build_pending()
        scheduler = WakeRecorder()
        sessions = _sessions(runtime, control, scheduler)

        first = await sessions.resolve_control(SESSION_ID, request.id, approved=False)
        second = await sessions.resolve_control(SESSION_ID, request.id, approved=False)

        self.assertEqual(first, second)
        self.assertEqual(len(_facts(await journal.snapshot(SESSION_ID), CONTROL_REJECTED)), 1)
        self.assertEqual(project_pending_approvals(await journal.snapshot(SESSION_ID)), ())
        self.assertEqual(scheduler.woken, [SESSION_ID])

    async def test_unknown_execution_error_leaves_started_and_never_retries(self):
        handler = ApprovalHandler(fail=True)
        journal, runtime, control, request = await _build_pending(handler=handler)
        sessions = _sessions(runtime, control)

        with self.assertRaisesRegex(RuntimeError, "approval execution failed"):
            await sessions.resolve_control(SESSION_ID, request.id, approved=True)

        events = await journal.snapshot(SESSION_ID)
        self.assertEqual(project_control(events).states[0].phase, "execution_started")
        self.assertEqual(_facts(events, CONTROL_FAILED), [])
        self.assertIn("执行结果未知", project_control_message(events))

        duplicate = await sessions.resolve_control(SESSION_ID, request.id, approved=True)
        self.assertIn("执行结果未知", duplicate)
        self.assertEqual(len(handler.payloads), 1)

    async def test_approved_without_started_is_recovered_once(self):
        handler = ApprovalHandler()
        journal, runtime, _control, request = await _build_pending(handler=handler)
        await runtime.receive_domain_fact(
            SESSION_ID,
            CONTROL_APPROVED,
            {"request_id": request.id, "action": request.action},
            delivery_id=f"{request.id}:approved",
            source=CONTROL_SOURCE,
            requests_decision=False,
        )
        restarted = AssistantControlPlane((_operation(_proposal, handler),))
        sessions = _sessions(runtime, restarted)

        await sessions.recover_control(SESSION_ID)
        await sessions.recover_control(SESSION_ID)

        self.assertEqual(len(handler.payloads), 1)
        self.assertEqual(
            project_control(await journal.snapshot(SESSION_ID)).states[-1].phase,
            "succeeded",
        )

    async def test_conflicting_decision_is_rejected(self):
        _journal, runtime, control, request = await _build_pending()
        sessions = _sessions(runtime, control)
        await sessions.resolve_control(SESSION_ID, request.id, approved=False)

        with self.assertRaises(ControlDecisionConflict):
            await sessions.resolve_control(SESSION_ID, request.id, approved=True)

    async def test_control_message_rebuilds_from_journal_until_next_user_message(self):
        journal, runtime, control, request = await _build_pending()
        await _sessions(runtime, control).resolve_control(
            SESSION_ID, request.id, approved=True,
        )
        restarted = _sessions(runtime, AssistantControlPlane((_operation(_proposal),)))
        self.assertEqual((await restarted.view(SESSION_ID)).control_message, "安装完成")

        await runtime.receive_user_message(SESSION_ID, "继续", delivery_id="next")

        self.assertIsNone((await restarted.view(SESSION_ID)).control_message)
        self.assertEqual(
            project_control(await journal.snapshot(SESSION_ID)).states[-1].phase,
            "succeeded",
        )
