from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.automation.absence import (
    UNREAD_REPORTS,
    counts_since,
    next_absence_action,
)
from konden.automation.routines import (
    ACTIVE,
    PAUSED_BY_USER,
    PAUSED_UNWATCHED,
    ROUTINE_DUE,
    RoutineStore,
)
from konden.events.ingress import EVENT_FACT
from konden.runtime import (
    AgentRuntime,
)
from tests.fixtures.memory_journal import MemoryJournal

NOW = datetime(2026, 10, 19, tzinfo=UTC)


class AbsenceDecisionTest(unittest.TestCase):
    def test_away_counts_ask_once_then_pause_after_the_grace(self):
        away = NOW - timedelta(hours=13)
        self.assertEqual(next_absence_action(
            present=True, now=NOW, last_seen=away, watch=None, reports=UNREAD_REPORTS, triggers=UNREAD_REPORTS,
        ), None)
        self.assertEqual(next_absence_action(
            present=False, now=NOW, last_seen=NOW, watch=None, reports=UNREAD_REPORTS, triggers=UNREAD_REPORTS,
        ), None)
        self.assertEqual(next_absence_action(
            present=False, now=NOW, last_seen=away, watch=None, reports=UNREAD_REPORTS - 1, triggers=UNREAD_REPORTS,
        ), None)
        self.assertEqual(next_absence_action(
            present=False, now=NOW, last_seen=away, watch=None, reports=UNREAD_REPORTS, triggers=UNREAD_REPORTS,
        ), "ask")

    def test_pause_and_resume_touch_only_routines_that_were_still_running(self):
        with TemporaryDirectory() as directory:
            store = RoutineStore(Path(directory) / "routines.sqlite")
            running = store.save("run", "ada", routine_id=None, name="检查", intent="看", schedule="@every 10m")
            own = store.save("own", "ada", routine_id=None, name="自停", intent="看", schedule="@every 10m")
            human = store.save("human", "ada", routine_id=None, name="人停", intent="看", schedule="@every 10m")
            store.set_state("own-pause", "ada", own["data"]["routine_id"], "paused")
            store.set_state_by_user(human["data"]["routine_id"], PAUSED_BY_USER)
            asked = store.ask_absence("ada", NOW)
            again = store.ask_absence("ada", NOW + timedelta(hours=1))
            self.assertEqual(again.asked_at, asked.asked_at)
            paused = store.pause_for_absence("ada")
            running_id = running["data"]["routine_id"]
            self.assertEqual(paused.paused_ids, (running_id,))
            self.assertEqual(store.pause_for_absence("ada").paused_ids, paused.paused_ids)
            by_id = {item.routine_id: item.state for item in store.list("ada")}
            self.assertEqual(by_id[running_id], PAUSED_UNWATCHED)
            self.assertEqual(store.set_state("resume", "ada", running_id, ACTIVE)["code"], "PAUSED_UNWATCHED")
            restored = store.resume_absence("ada", NOW)
            self.assertEqual(restored, (running_id,))
            self.assertIsNone(store.watch("ada"))
            by_id = {item.routine_id: item.state for item in store.list("ada")}
            self.assertEqual(by_id[running_id], ACTIVE)
            self.assertEqual(by_id[human["data"]["routine_id"]], PAUSED_BY_USER)

    def test_restart_drops_live_connections_and_keeps_last_seen(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "routines.sqlite"
            store = RoutineStore(path)
            store.note_connected(NOW)
            self.assertEqual(store.presence(), (NOW, 1))
            restarted = RoutineStore(path)
            seen, connections = restarted.presence()
            self.assertEqual(seen, NOW)
            self.assertEqual(connections, 0)


class AbsenceReviewTest(unittest.IsolatedAsyncioTestCase):
    async def test_counts_successful_replies_and_triggers_after_last_view(self):
        journal = MemoryJournal()
        runtime = AgentRuntime(journal, None, {})
        for index in range(3):
            await runtime.receive_domain_fact(
                "ada", fact_type=ROUTINE_DUE, data={}, source="routine", requests_decision=True,
                delivery_id=f"routine-{index}")
            if index < 2:
                await runtime.receive_domain_fact("ada", USER_MESSAGE_SENT, {"text": "已交付"},
                                                  source="send_message", delivery_id=f"reply-{index}")
            if index == 0:
                first_delivery = (await journal.snapshot("ada"))[-1].occurred_at
        events = await journal.snapshot("ada")
        self.assertEqual(counts_since(events, None), (2, 3))
        self.assertEqual(counts_since(events, first_delivery), (1, 2))
        await runtime.receive_domain_fact("ada", EVENT_FACT, {}, source="events", delivery_id="mail")
        self.assertEqual(counts_since(await journal.snapshot("ada"), first_delivery), (1, 3))
