from __future__ import annotations

import asyncio
import unittest

from konden.runtime import (
    AgentRuntime,
    CommandOutcome,
    CommandOutcomeReceived,
    CommandPhase,
    InvokeTool,
    ModelDecision,
    OutcomeStatus,
    RuntimeStatus,
    StateProjector,
    ToolBinding,
    ToolTerminal,
    UserMessageReceived,
)
from konden.runtime.model import rejected_tool_arguments
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.fixtures.memory_journal import MemoryJournal
from tests.runtime.test_boundary_slice import RecordingTool, runtime_for
from tests.session_scheduler import SettlingScheduler


def _work_then(*contents: str) -> ScriptedDecisionMaker:
    """先发一条 work 命令，之后每帧按顺序回复 contents。"""

    return ScriptedDecisionMaker(
        (
            lambda _frame: ModelDecision(command_requests=(InvokeTool("work"),)),
            *(lambda _frame, text=text: ModelDecision(content=text) for text in contents),
        )
    )


async def _drain(runtime: AgentRuntime) -> None:
    while runtime.dispatcher.active_count:
        await asyncio.sleep(0)


def _outcome_ids(events, command_id: str) -> set[str]:
    return {
        event.event_id
        for event in events
        if isinstance(event.payload, CommandOutcomeReceived)
        and event.payload.command_id == command_id
    }


class RuntimeSemanticSliceTest(unittest.IsolatedAsyncioTestCase):
    async def test_stopped_work_cannot_wake_when_its_only_tool_returns(self):
        ready = asyncio.Event()

        async def work(context, arguments):
            await ready.wait()
            return "late"

        runtime = AgentRuntime(MemoryJournal(), _work_then(), {"work": ToolBinding(work)}, SequentialIds())
        await runtime.create_session("child")
        await runtime.receive_user_message("child", "begin", delivery_id="first")
        await runtime.advance("child")
        await runtime.stop_turn("child", {}, source="parent", delivery_id="stop")
        ready.set()
        await _drain(runtime)
        state = await runtime.state("child")
        self.assertEqual(state.commands[0].outcome.value, "late")
        self.assertEqual(state.status, RuntimeStatus.WAITING)

    async def test_stopped_work_records_late_outcome_without_reviving_or_blocking_new_input(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def work(context, arguments):
            entered.set()
            await release.wait()
            return "late"

        model = _work_then("status")
        runtime = AgentRuntime(MemoryJournal(), model, {"work": ToolBinding(work)}, SequentialIds())
        await runtime.create_session("child")
        await runtime.receive_user_message("child", "begin", delivery_id="first")
        await runtime.advance("child")
        await entered.wait()
        await runtime.receive_domain_fact("child", "queued", {}, source="old", delivery_id="q",
                                          requests_decision=True)
        await runtime.stop_turn("child", {"reason": "stop"}, source="parent", delivery_id="s")
        self.assertEqual((await runtime.state("child")).status, RuntimeStatus.WAITING)
        message = await runtime.receive_domain_fact("child", "message", {}, source="parent",
                                                    delivery_id="new", requests_decision=True)
        await runtime.advance("child")
        self.assertEqual(model.frames[-1].trigger_event_ids, (message.event_id,))
        release.set()
        await _drain(runtime)
        state = await runtime.state("child")
        self.assertEqual(state.commands[0].outcome.value, "late")
        self.assertEqual(state.status, RuntimeStatus.WAITING)

    async def test_parallel_command_group_waits_for_all_outcomes(self):
        left = asyncio.Event()
        right = asyncio.Event()

        async def wait_left(_context, _arguments):
            await left.wait()
            return "left"

        async def wait_right(_context, _arguments):
            await right.wait()
            return "right"

        model = ScriptedDecisionMaker(
            (
                lambda _frame: ModelDecision(
                    command_requests=(InvokeTool("left"), InvokeTool("right"))
                ),
                lambda _frame: ModelDecision(content="both done"),
            )
        )
        runtime = AgentRuntime(
            MemoryJournal(),
            model,
            {"left": ToolBinding(wait_left), "right": ToolBinding(wait_right)},
            SequentialIds(),
        )
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await scheduler.wake("session")
        await asyncio.sleep(0)

        left.set()
        await asyncio.sleep(0)
        self.assertEqual(len(model.frames), 1)
        right.set()
        await scheduler.join()

        # Partial groups cannot wake twice. Rebuilding at any boundary, even after
        # rewinding a previously projected history, must select the same next input.
        events = await runtime.snapshot("session")
        incremental = StateProjector()
        for end in (*range(len(events) + 1), 2, len(events)):
            prefix = events[:end]
            self.assertEqual(incremental.project("session", prefix), StateProjector().project("session", prefix))
        self.assertEqual(len(model.frames), 2)
        self.assertEqual((await runtime.state("session")).status, RuntimeStatus.WAITING)
        await scheduler.close()

    async def test_ends_step_tool_closes_continuation_for_its_whole_batch(self):
        async def work(_context, _arguments):
            return "sent"

        async def rest(_context, _arguments):
            return "resting"

        model = ScriptedDecisionMaker((
            lambda _frame: ModelDecision(command_requests=(InvokeTool("work"), InvokeTool("rest"))),
            lambda _frame: ModelDecision(command_requests=(InvokeTool("rest"),)),
        ))
        runtime = AgentRuntime(
            MemoryJournal(), model,
            {"work": ToolBinding(work), "rest": ToolBinding(rest, decision_on_outcome=False, ends_step=True)},
            SequentialIds(),
        )
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await scheduler.wake("session")
        await scheduler.join()

        self.assertEqual(len(model.frames), 1)
        state = await runtime.state("session")
        self.assertEqual(state.status, RuntimeStatus.WAITING)
        self.assertTrue(all(c.phase is CommandPhase.TERMINAL for c in state.commands))

        await runtime.receive_user_message("session", "again", delivery_id="user-2")
        await scheduler.wake("session")
        await scheduler.join()
        self.assertEqual(len(model.frames), 2)
        await scheduler.close()

    async def test_rejection_beside_rest_waits_for_the_last_result_before_one_correction(self):
        for last in (OutcomeStatus.REJECTED, OutcomeStatus.SUCCEEDED):
            with self.subTest(last=last):
                await self._check_rejection_group(last)

    async def _check_rejection_group(self, last):
        release = asyncio.Event()

        async def reject(_context, arguments):
            if arguments["wait"]:
                await release.wait()
                return ToolTerminal(CommandOutcome(last, value="last"))
            return ToolTerminal(CommandOutcome(OutcomeStatus.REJECTED, value="not delivered"))

        async def rest(_context, _arguments):
            return "resting"

        model = ScriptedDecisionMaker((
            lambda _frame: ModelDecision(command_requests=(
                InvokeTool("deliver", (("wait", False),)), InvokeTool("deliver", (("wait", True),)), InvokeTool("rest"),
            )),
            lambda _frame: ModelDecision(content="correct"),
        ))
        runtime = AgentRuntime(MemoryJournal(), model, {
            "deliver": ToolBinding(reject), "rest": ToolBinding(rest, decision_on_outcome=False, ends_step=True),
        }, SequentialIds())
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="u")
        await runtime.advance("session")
        async with asyncio.timeout(2):
            while sum(c.phase is CommandPhase.TERMINAL for c in (await runtime.state("session")).commands) < 2:
                await asyncio.sleep(0)
        self.assertEqual((await runtime.state("session")).status, RuntimeStatus.WAITING)
        release.set()
        await _drain(runtime)
        await runtime.advance("session")
        self.assertEqual(len(model.frames), 2)
        events = await runtime.snapshot("session")
        self.assertIsNone(StateProjector().project("session", events).next_decision)

    async def test_rejected_arguments_still_reach_the_model_beside_an_ends_step_tool(self):
        async def rest(_context, _arguments):
            return "resting"

        model = ScriptedDecisionMaker((
            lambda _frame: ModelDecision(command_requests=(
                InvokeTool("work", rejected_tool_arguments("{", code="INVALID_JSON", error="bad", hint="fix")),
                InvokeTool("rest"),
            )),
            lambda _frame: ModelDecision(command_requests=(InvokeTool("rest"),)),
        ))
        runtime = AgentRuntime(
            MemoryJournal(), model,
            {"work": ToolBinding(rest), "rest": ToolBinding(rest, decision_on_outcome=False, ends_step=True)},
            SequentialIds(),
        )
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await scheduler.wake("session")
        await scheduler.join()

        self.assertEqual(len(model.frames), 2)
        await scheduler.close()

    async def test_domain_fact_requesting_decision_becomes_next_trigger(self):
        model = ScriptedDecisionMaker((lambda _frame: ModelDecision(content="noted"),))
        runtime = AgentRuntime(MemoryJournal(), model, {}, SequentialIds())
        await runtime.create_session("session")
        await runtime.receive_domain_fact(
            "session",
            "subtask.closed",
            {"child_session_id": "child-1"},
            delivery_id="report-1",
            source="subtask",
            requests_decision=True,
        )

        self.assertEqual((await runtime.state("session")).status, RuntimeStatus.RUNNABLE)
        await runtime.advance("session")

        self.assertEqual(len(model.frames), 1)
        self.assertEqual(model.frames[0].trigger_event.payload.fact_type, "subtask.closed")

    async def test_domain_fact_without_decision_request_stays_quiet(self):
        runtime = AgentRuntime(
            MemoryJournal(), ScriptedDecisionMaker(()), {}, SequentialIds()
        )
        await runtime.create_session("session")
        await runtime.receive_domain_fact(
            "session",
            "subtask.progress",
            {"note": "still running"},
            delivery_id="progress-1",
            source="subtask",
        )

        state = await runtime.state("session")
        self.assertEqual(state.status, RuntimeStatus.WAITING)
        self.assertIsNone(state.next_trigger_event_id)

    async def test_later_user_message_is_handled_before_running_tool_finishes_and_result_follows_once(self):
        tool = RecordingTool("work")
        model = _work_then("ack", "finished")
        runtime = runtime_for(tool, model)
        self.addAsyncCleanup(runtime.dispatcher.close)
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        first = await runtime.advance("session")
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        message = await runtime.receive_user_message("session", "keep working; answer this first", delivery_id="user-2")

        response = await runtime.advance("session")
        self.assertIsNotNone(response.step)
        self.assertEqual(response.step.trigger_event_ids, (message.event_id,))
        self.assertEqual(response.step.decision.content, "ack")
        self.assertFalse(tool.release.is_set())
        command_id = first.step.commands[0].command_id
        self.assertIsNone(model.frames[1].state.command(command_id).outcome)
        self.assertEqual(runtime.dispatcher.active_count, 1)

        tool.release.set()
        await _drain(runtime)
        completed = await runtime.advance("session")
        self.assertIsNotNone(completed.step)
        self.assertEqual(completed.step.decision.content, "finished")
        self.assertIsNotNone(model.frames[2].state.command(command_id).outcome)
        self.assertIsNone((await runtime.advance("session")).step)
        kinds = [type(event.payload).__name__ for event in await runtime.snapshot("session")]
        self.assertEqual(kinds.count("StepCommitted"), 3)
        self.assertEqual(kinds.count("CommandOutcomeReceived"), 1)
        self.assertEqual(kinds.count("DecisionCancelled"), 0)

    async def test_two_later_user_messages_are_consumed_with_waited_outcomes(self):
        tool = RecordingTool("work")
        model = _work_then("first later", "second later")
        runtime = runtime_for(tool, model)
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        first = await runtime.advance("session")
        command_id = first.step.commands[0].command_id
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        await runtime.receive_user_message("session", "stop", delivery_id="user-2")
        later = await runtime.receive_user_message(
            "session", "do this instead", delivery_id="user-3"
        )
        tool.release.set()
        await _drain(runtime)
        await runtime.advance("session")

        self.assertEqual(model.frames[1].trigger_event.payload.content, "stop")
        visible = set(model.frames[1].state.visible_event_ids)
        outcome_ids = _outcome_ids(await runtime.snapshot("session"), command_id)
        self.assertEqual(len(outcome_ids), 1)
        self.assertTrue(outcome_ids <= visible)
        self.assertIn(later.event_id, visible)
        self.assertIsNotNone(model.frames[1].state.command(command_id).outcome)

        self.assertEqual(model.frames[1].state.user_messages, ("go", "stop", "do this instead"))
        self.assertEqual((await runtime.state("session")).decision_cursor, 2)
        self.assertIsNone((await runtime.advance("session")).step)
        self.assertEqual(len(model.frames), 2)

    async def test_second_burst_fact_sees_first_fact_step_outcomes(self):
        """一批外部事实里，为前一条提交的 Step 也要带着自己的命令终局出现。

        该 Step 因果上早于后一条事实，却是在它到达之后才提交的，
        观测位置因此越过了它。两者必须一起可见，否则冻结出的这一帧
        会带着一个没有结果的工具调用。
        """

        tool = RecordingTool("work")
        model = ScriptedDecisionMaker(
            (
                lambda _frame: ModelDecision(command_requests=(InvokeTool("work"),)),
                lambda _frame: ModelDecision(command_requests=(InvokeTool("work"),)),
                lambda _frame: ModelDecision(content="done"),
            )
        )
        runtime = runtime_for(tool, model)
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await runtime.advance("session")
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        for index in (1, 2):
            await runtime.receive_domain_fact(
                "session",
                "subtask.closed",
                {"child_session_id": f"child-{index}"},
                delivery_id=f"report-{index}",
                source="subtask",
                requests_decision=True,
            )
        tool.release.set()
        await _drain(runtime)

        second = await runtime.advance("session")
        self.assertEqual(
            model.frames[1].trigger_event.payload.data["child_session_id"], "child-1"
        )
        command_id = second.step.commands[0].command_id
        await _drain(runtime)

        await runtime.advance("session")

        frame = model.frames[2]
        self.assertEqual(frame.trigger_event.payload.data["child_session_id"], "child-2")
        outcome_ids = _outcome_ids(await runtime.snapshot("session"), command_id)
        self.assertEqual(len(outcome_ids), 1)
        self.assertTrue(outcome_ids <= set(frame.state.visible_event_ids))
        self.assertIsNotNone(frame.state.command(command_id).outcome)

    async def test_later_user_message_after_group_closes_still_owns_next_step(self):
        tool = RecordingTool("work")
        model = _work_then("after close")
        runtime = runtime_for(tool, model)
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await runtime.advance("session")
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        tool.release.set()
        await _drain(runtime)
        later = await runtime.receive_user_message("session", "wait", delivery_id="user-2")

        state = await runtime.state("session")
        self.assertEqual(state.status, RuntimeStatus.RUNNABLE)
        self.assertEqual(state.next_trigger_event_id, later.event_id)
        await runtime.advance("session")
        self.assertEqual(model.frames[1].trigger_event.payload.content, "wait")
        self.assertEqual(len(model.frames), 2)

    async def test_queued_user_batch_keeps_order_and_has_one_outcome_continuation(
        self,
    ):
        tool = RecordingTool("work")
        model = _work_then("second", "after tools")
        runtime = runtime_for(tool, model)
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "one", delivery_id="user-1")
        await runtime.receive_user_message("session", "two", delivery_id="user-2")
        await scheduler.wake("session")
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        tool.release.set()
        await scheduler.join()

        messages = [
            frame.trigger_event.payload.content
            for frame in model.frames
            if isinstance(frame.trigger_event.payload, UserMessageReceived)
        ]
        self.assertEqual(messages, ["one"])
        self.assertEqual(model.frames[0].state.user_messages, ("one", "two"))
        self.assertEqual(len(model.frames), 2)
        await scheduler.close()

    async def test_user_message_during_thinking_preserves_frozen_commands_and_then_runs_before_their_result(self):
        tool = RecordingTool("work")
        thinking = asyncio.Event()
        release_think = asyncio.Event()

        async def continue_old(_frame):
            thinking.set()
            await release_think.wait()
            return ModelDecision(command_requests=(InvokeTool("work"),))

        model = ScriptedDecisionMaker(
            (
                lambda _frame: ModelDecision(command_requests=(InvokeTool("work"),)),
                continue_old,
                lambda _frame: ModelDecision(content="ack"),
                lambda _frame: ModelDecision(content="finished"),
            )
        )
        runtime = runtime_for(tool, model)
        self.addAsyncCleanup(runtime.dispatcher.close)
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await runtime.advance("session")
        await asyncio.wait_for(tool.started.wait(), timeout=1)
        tool.release.set()
        await _drain(runtime)
        advancing = asyncio.create_task(runtime.advance("session"))
        await asyncio.wait_for(thinking.wait(), timeout=1)

        await runtime.receive_user_message("session", "stop", delivery_id="user-2")
        tool.started = asyncio.Event()
        tool.release = asyncio.Event()
        release_think.set()
        await advancing
        await asyncio.wait_for(tool.started.wait(), timeout=1)

        state = await runtime.state("session")
        self.assertEqual(len(model.frames), 2)
        self.assertNotIsInstance(model.frames[1].trigger_event.payload, UserMessageReceived)
        self.assertIsNotNone(state.next_trigger_event_id)
        await runtime.advance("session")
        self.assertIsNone(model.frames[2].state.commands[-1].outcome)
        self.assertFalse(tool.release.is_set())

        tool.release.set()
        await _drain(runtime)
        await runtime.advance("session")

        self.assertEqual(len(model.frames), 4)
        self.assertEqual(model.frames[2].trigger_event.payload.content, "stop")
        outcomes = [
            event
            for event in await runtime.snapshot("session")
            if isinstance(event.payload, CommandOutcomeReceived)
        ]
        self.assertEqual(len(outcomes), 2)
        self.assertIn(outcomes[1].event_id, model.frames[3].state.visible_event_ids)
        self.assertIsNotNone(
            model.frames[3].state.command(outcomes[1].payload.command_id).outcome
        )

    async def test_tool_error_is_not_wrapped_and_attempt_stays_unknown(self):
        async def explode(_context, _arguments):
            raise LookupError("raw failure")

        runtime = AgentRuntime(
            MemoryJournal(),
            ScriptedDecisionMaker(
                (lambda _frame: ModelDecision(command_requests=(InvokeTool("explode"),)),)
            ),
            {"explode": ToolBinding(explode)},
            SequentialIds(),
        )
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "go", delivery_id="user-1")
        await scheduler.wake("session")

        with self.assertRaisesRegex(LookupError, "raw failure"):
            await scheduler.join()
        state = await runtime.state("session")
        self.assertEqual(state.commands[0].phase, CommandPhase.UNKNOWN)
        await scheduler.close()
