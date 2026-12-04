"""Protect people from duplicate or excessive proactive messages, not replies."""
import asyncio
from datetime import UTC, datetime, timedelta, timezone
import os
import unittest
from unittest.mock import AsyncMock, patch

from konden.assistant.agent_messages import SEND_MESSAGE, message_bindings
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.outbox import rejection
from konden.runtime import (
    AgentRuntime,
    DomainFactCommitted,
    InvokeTool,
    ModelDecision,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.fixtures.memory_journal import MemoryJournal


class OutboxTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, KONDEN_PROACTIVE_DAILY="2", KONDEN_QUIET_HOURS="0-0")
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.journal = MemoryJournal()
        self.sink = AsyncMock()
        self.bindings = message_bindings(None, self.journal, self.sink)

    async def run_round(self, *, human=False, count=1, preliminary=False):
        decisions = [lambda _: ModelDecision(command_requests=tuple(
            InvokeTool(SEND_MESSAGE, (("recipient", "user"), ("text", f"汇报 {index}")))
            for index in range(count)))]
        if preliminary:
            decisions.insert(0, lambda _: ModelDecision(command_requests=(InvokeTool("read", ()),)))
        runtime = AgentRuntime(self.journal, ScriptedDecisionMaker(decisions),
                               {**self.bindings, "read": ToolBinding(AsyncMock(return_value="read"))})
        await runtime.create_session("bot")
        identity = str(len(await runtime.snapshot("bot")))
        if human:
            await runtime.receive_user_message("bot", "请汇报", delivery_id=identity)
        else:
            await runtime.receive_domain_fact("bot", "event.received", {}, source="events",
                                               delivery_id=identity, requests_decision=True)
        for _ in decisions:
            step = (await runtime.advance("bot")).step
            while runtime.dispatcher.active_count:
                await asyncio.sleep(0)
        state = await runtime.state("bot")
        return [state.command(command.command_id) for command in step.commands]

    async def test_parallel_proactive_sends_share_budget_but_user_continuations_do_not(self):
        results = await self.run_round(count=4, preliminary=True)
        self.assertEqual(sorted(command.outcome.value["code"] for command in results),
                         ["PROACTIVE_LIMIT_REACHED"] * 2 + ["USER_MESSAGE_SENT"] * 2)
        # Rejected attempts do not become delivered messages; replies do not spend the budget.
        self.assertEqual(self.sink.await_count, 2)
        with patch.dict(os.environ, KONDEN_PROACTIVE_DAILY="0", KONDEN_QUIET_HOURS="0-23"):
            replies = await self.run_round(human=True, count=3, preliminary=True)
        self.assertTrue(all(command.outcome.value["ok"] for command in replies))
        self.assertEqual(self.sink.await_count, 5)

    async def test_quiet_boundaries_and_local_day_reset(self):
        commands = await self.run_round()
        command_id = commands[0].command.command_id
        events = await self.journal.snapshot("bot")
        sent = next(event for event in events if isinstance(event.payload, DomainFactCommitted)
                    and event.payload.fact_type == USER_MESSAGE_SENT)
        local = timezone(timedelta(hours=8))
        tomorrow = (sent.occurred_at.astimezone(local) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        with patch.dict(os.environ, KONDEN_QUIET_HOURS="22-8", KONDEN_PROACTIVE_DAILY="1"):
            for hour, code in ((7, "QUIET_HOURS"), (8, None), (21, None), (22, "QUIET_HOURS")):
                result = rejection(events, command_id, tomorrow.replace(hour=hour))
                self.assertEqual(None if result is None else result["code"], code)
            exhausted = rejection(events, command_id, sent.occurred_at.astimezone(local))
            self.assertEqual(exhausted["code"], "PROACTIVE_LIMIT_REACHED")
            self.assertIn(f"{tomorrow:%Y-%m-%d} 08:00", exhausted["error"])
        with patch.dict(os.environ, KONDEN_QUIET_HOURS="12-14"):
            self.assertEqual(rejection(events, command_id, tomorrow.replace(hour=12))["code"], "QUIET_HOURS")
            self.assertIsNone(rejection(events, command_id, tomorrow.replace(hour=14)))

    async def test_zero_budget_blocks_without_pretending_tomorrow_will_help(self):
        with patch.dict(os.environ, KONDEN_PROACTIVE_DAILY="0"):
            command, = await self.run_round()
        self.assertEqual(command.outcome.value["code"], "PROACTIVE_LIMIT_REACHED")
        self.sink.assert_not_awaited()
        with patch.dict(os.environ, KONDEN_QUIET_HOURS="25-8"):
            with self.assertRaises(ValueError):
                rejection(await self.journal.snapshot("bot"), command.command.command_id, datetime.now(UTC))
