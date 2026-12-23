from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

from konden.automation.once import OneShotClock, OneShotSchedules
from konden.automation.recovery import recover_schedule_attempts
from konden.automation.tool import CANCEL_SCHEDULE, cancel_schedule_binding
from konden.runtime import (
    AgentRuntime,
    CommandOutcomeReceived,
    CommandPhase,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
)
from konden.runtime.dispatcher import AttemptContext
from tests.assistant.test_runner import ScriptedDecisionMaker, SequentialIds
from tests.session_scheduler import SettlingScheduler


class CancellationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = OneShotSchedules(self.root / "automation.sqlite")

    def test_cancel_survives_restart_and_registration_recovery(self):
        self.store.register("check", "session", 30, "observe")
        self.assertEqual(self.store.cancel("cancel", "session", "check"), "CANCELLED")

        restored = OneShotSchedules(self.store.path)
        restored.register("check", "session", 30, "observe")
        self.assertIsNone(restored.next_pending())
        self.assertIsNone(restored.firing_time("check"))
        self.assertEqual(restored.cancel("cancel", "session", "check"), "CANCELLED")
        self.assertEqual(restored.cancel("cancel-again", "session", "check"), "CANCELLED")

    def test_cancel_during_empty_check_leaves_no_phantom_postponement(self):
        check = self.store.register("check", "self", 30, "review")
        self.store.cancel("cancel", "self", "check")
        self.store.postpone(check)
        self.assertEqual(self.store.postponements("self"), [])
        self.assertIsNone(self.store.next_pending())

    def test_trigger_wins_even_before_delivery_finishes(self):
        self.store.register("check", "session", 30, "observe")
        fired = self.store.firing_time("check")
        self.assertEqual(self.store.cancel("cancel", "session", "check"), "ALREADY_FIRED")
        self.assertEqual(self.store.next_pending().schedule_id, "check")
        self.assertEqual(self.store.firing_time("check"), fired)
        self.store.delivered("check")
        self.assertEqual(self.store.cancel("cancel-again", "session", "check"), "ALREADY_FIRED")

    async def test_restart_cannot_postpone_an_already_firing_reminder(self):
        self.store.register("check", "self", 30, "review", started_at=datetime.now(UTC) - timedelta(minutes=1))
        fired = self.store.firing_time("check")
        clock = OneShotClock(OneShotSchedules(self.store.path))
        received = asyncio.Event()

        async def deliver(schedule, fired_at):
            self.assertEqual((schedule.schedule_id, fired_at), ("check", fired))
            received.set()

        task = asyncio.create_task(clock.run(deliver, postpone_if=AsyncMock(return_value=True)))
        try:
            await asyncio.wait_for(received.wait(), 2)
            self.assertIsNone(self.store.next_pending())
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

    def test_cancel_cannot_affect_another_session(self):
        self.store.register("check", "owner", 30, "observe")
        self.assertEqual(self.store.cancel("cancel", "other", "check"), "NOT_FOUND")
        self.assertEqual(self.store.next_pending("owner").schedule_id, "check")
        self.assertIsNotNone(self.store.firing_time("check"))

    def test_recovered_cancel_keeps_original_result(self):
        self.assertEqual(self.store.cancel("cancel", "session", "check"), "NOT_FOUND")
        self.store.register("check", "session", 30, "observe")
        self.assertEqual(self.store.cancel("cancel", "session", "check"), "NOT_FOUND")
        self.assertIsNotNone(self.store.next_pending())
        with self.assertRaisesRegex(ValueError, "another request"):
            self.store.cancel("cancel", "session", "different")

    async def test_invalid_model_input_does_not_reach_host(self):
        transport = AsyncMock()
        binding = cancel_schedule_binding(transport)
        for arguments in ({}, {"schedule_id": 1}, {"schedule_id": " "}, {"schedule_id": "x", "extra": True}):
            with self.subTest(arguments=arguments):
                result = await binding.handler(
                    AttemptContext("session", "cancel", "attempt", 1), arguments,
                )
                self.assertEqual(result["code"], "INVALID_ARGUMENT")
        transport.assert_not_awaited()

    async def test_cancel_outcome_recovers_after_worker_failure(self):
        self.store.register("check", "session", 30, "observe")

        async def transport(_operation, session_id, arguments):
            return self.store.cancel(arguments["command_id"], session_id, arguments["schedule_id"])

        async def interrupted(*args):
            await transport(*args)
            raise RuntimeError("worker died after cancellation")

        journal = SqliteJournal(self.root / "journal.sqlite")
        runtime = AgentRuntime(
            journal,
            ScriptedDecisionMaker((lambda _frame: ModelDecision(command_requests=(
                InvokeTool(CANCEL_SCHEDULE, (("schedule_id", "check"),)),
            )),)),
            {CANCEL_SCHEDULE: cancel_schedule_binding(interrupted)},
            SequentialIds(),
        )
        scheduler = SettlingScheduler(runtime, "session")
        await runtime.create_session("session")
        await runtime.receive_user_message("session", "cancel", delivery_id="input")
        try:
            await scheduler.wake("session")
            with self.assertRaisesRegex(RuntimeError, "worker died"):
                await scheduler.join()
        finally:
            await scheduler.close()
        self.assertEqual((await runtime.state("session")).commands[0].phase, CommandPhase.UNKNOWN)
        self.store = OneShotSchedules(self.store.path)
        await recover_schedule_attempts(journal, "session", transport)
        await recover_schedule_attempts(journal, "session", transport)
        outcomes = [e.payload for e in await journal.snapshot("session") if isinstance(e.payload, CommandOutcomeReceived)]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0].outcome.value["code"], "CANCELLED")
        self.assertIsNone(self.store.next_pending())
