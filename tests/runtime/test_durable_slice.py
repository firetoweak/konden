from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from konden.assistant.context.projection import ModelContextSettings
from konden.assistant.control import AssistantControlPlane
from konden.assistant.management import ManagementSurface
from konden.assistant.sessions import AssistantSessions
from konden.assistant.toolsets import ToolSurface
from konden.runtime import (
    AgentRuntime,
    CommandPhase,
    DispatchAttemptStarted,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.fixtures.artifacts import MemoryArtifactGateway
from tests.session_scheduler import RecordingScheduler, SettlingScheduler


class EmptyCatalog:
    def rehydrate(self, _session_id, _events):
        return None

    async def sync(self, _runtime, _session_id):
        return None


class DurableRuntimeSliceTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_session_identity_is_idempotent_and_durable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            journal = SqliteJournal(path)
            reader = SqliteJournal(path)
            with self.assertRaisesRegex(ValueError, "must contain one identity"):
                await reader.session_identity()
            self.assertTrue(await journal.create_session("session"))
            self.assertEqual(await reader.session_identity(), "session")
            self.assertFalse(await journal.create_session("session"))
            self.assertTrue(await SqliteJournal(path).session_exists("session"))

    async def test_delivery_deduplicates_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            first = SqliteJournal(path)
            await first.create_session("session")
            runtime = AgentRuntime(
                first,
                ScriptedDecisionMaker((lambda _frame: ModelDecision(content="one"),)),
                {},
                SequentialIds(),
            )
            event = await runtime.receive_user_message(
                "session",
                "hello",
                delivery_id="delivery-1",
            )

            restarted = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(()),
                {},
                SequentialIds(),
            )
            duplicate = await restarted.receive_user_message(
                "session",
                "hello",
                delivery_id="delivery-1",
            )

            self.assertEqual(duplicate.event_id, event.event_id)
            self.assertEqual(len(await restarted.snapshot("session")), 1)

    async def test_domain_fact_delivery_deduplicates_across_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            first = SqliteJournal(path)
            await first.create_session("session")
            runtime = AgentRuntime(
                first,
                ScriptedDecisionMaker(()),
                {},
                SequentialIds(),
            )
            event = await runtime.receive_domain_fact(
                "session",
                "automation.fired",
                {"scheduled_for": "2026-09-02T09:00:00Z"},
                delivery_id="policy-1:2026-09-02T09:00:00Z",
                source="automation",
                requests_decision=True,
            )

            restarted = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(()),
                {},
                SequentialIds(),
            )
            duplicate = await restarted.receive_domain_fact(
                "session",
                "automation.fired",
                {"scheduled_for": "2026-09-02T09:00:00Z"},
                delivery_id="policy-1:2026-09-02T09:00:00Z",
                source="automation",
                requests_decision=True,
            )

            self.assertEqual(duplicate.event_id, event.event_id)
            self.assertEqual(len(await restarted.snapshot("session")), 1)

    async def test_large_input_parallel_arguments_and_outcomes_survive_restart(self):
        # A large user message, single argument or aggregate step used to abort the session.
        text = "消息" * 50000
        values = ("a" * 150_000, "b" * 70_000, "c" * 70_000)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            model = ScriptedDecisionMaker(
                (
                    lambda _frame: ModelDecision(
                        command_requests=tuple(
                            InvokeTool("echo", (("value", value),)) for value in values
                        ),
                    ),
                    lambda _frame: ModelDecision(content="done"),
                )
            )
            runtime = AgentRuntime(
                SqliteJournal(path),
                model,
                {"echo": ToolBinding(_echo)},
                SequentialIds(),
            )
            scheduler = SettlingScheduler(runtime, "session")
            await runtime.create_session("session")
            try:
                await runtime.receive_user_message(
                    "session",
                    text,
                    delivery_id="delivery-1",
                )
                await scheduler.wake("session")
                await scheduler.join()
            finally:
                await scheduler.close()

            restarted = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(()),
                {"echo": ToolBinding(_echo)},
                SequentialIds(),
            )
            state = await restarted.state("session")
            self.assertEqual((await restarted.snapshot("session"))[0].payload.content, text)
            self.assertEqual(len(state.steps), 2)
            self.assertEqual(tuple(command.outcome.value for command in state.commands), values)
            self.assertTrue(
                all(
                    command.phase is CommandPhase.TERMINAL for command in state.commands
                )
            )

    async def test_failed_unrecorded_attempt_stays_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            runtime = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(
                    (
                        lambda _frame: ModelDecision(
                            command_requests=(InvokeTool("explode"),),
                        ),
                    )
                ),
                {"explode": ToolBinding(_explode)},
                SequentialIds(),
            )
            scheduler = SettlingScheduler(runtime, "session")
            await runtime.create_session("session")
            await runtime.receive_user_message(
                "session",
                "go",
                delivery_id="delivery-1",
            )
            await scheduler.wake("session")
            with self.assertRaisesRegex(RuntimeError, "boom"):
                await scheduler.join()
            await scheduler.close()

            state = await AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(()),
                {"explode": ToolBinding(_explode)},
                SequentialIds(),
            ).state("session")
            self.assertEqual(
                state.commands[0].phase,
                CommandPhase.UNKNOWN,
            )

    async def test_resume_and_wake_do_not_retry_unknown_attempt(self):
        explode_calls: list[int] = []

        async def explode(_context, _arguments):
            explode_calls.append(1)
            raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "journal.sqlite"
            runtime = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(
                    (
                        lambda _frame: ModelDecision(
                            command_requests=(InvokeTool("explode"),),
                        ),
                    )
                ),
                {"explode": ToolBinding(explode)},
                SequentialIds(),
            )
            scheduler = SettlingScheduler(runtime, "session")
            await runtime.create_session("session")
            await runtime.receive_user_message(
                "session",
                "go",
                delivery_id="delivery-1",
            )
            await scheduler.wake("session")
            with self.assertRaisesRegex(RuntimeError, "boom"):
                await scheduler.join()
            await scheduler.close()
            self.assertEqual(explode_calls, [1])

            restored = AgentRuntime(
                SqliteJournal(path),
                ScriptedDecisionMaker(()),
                {"explode": ToolBinding(explode)},
                SequentialIds(),
            )
            restored_scheduler = RecordingScheduler(restored, "session")
            surface = ToolSurface()
            surface.attach(restored)
            sessions = AssistantSessions(
                restored,
                surface,
                restored_scheduler,
                control=AssistantControlPlane(()),
                management=ManagementSurface(
                    (),
                    MemoryArtifactGateway(),
                    ModelContextSettings(),
                ),
                catalog=EmptyCatalog(),
            )
            try:
                view = await sessions.resume("session")
                state = await restored.state("session")
                self.assertEqual(state.commands[0].phase, CommandPhase.UNKNOWN)
                self.assertEqual(len(state.commands[0].attempts), 1)
                self.assertEqual(state.commands[0].attempts[0].attempt_number, 1)
                self.assertFalse(view.should_wake)
                self.assertEqual(restored_scheduler.woken, [])

                await restored_scheduler.wake("session")
                await restored_scheduler.join()
                after_wake = await restored.state("session")
                started = [
                    event.payload
                    for event in await restored.snapshot("session")
                    if isinstance(event.payload, DispatchAttemptStarted)
                ]
                self.assertEqual(len(started), 1)
                self.assertEqual(started[0].attempt_number, 1)
                self.assertEqual(after_wake.commands[0].phase, CommandPhase.UNKNOWN)
                self.assertEqual(len(after_wake.commands[0].attempts), 1)
                self.assertEqual(explode_calls, [1])
            finally:
                await restored_scheduler.close()


async def _echo(_context, arguments):
    return arguments["value"]


async def _explode(_context, _arguments):
    raise RuntimeError("boom")
