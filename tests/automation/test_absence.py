from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from konden.assistant.agent_messages import SEND_FILE
from konden.assistant.agents import ROUTINES_UNWATCHED
from konden.assistant.delivery import USER_MESSAGE_SENT
from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.supervisor import HostSupervisor
from konden.assistant.subtasks import DelegateIntent, task_fact_arguments
from konden.automation.absence import (
    ASK_GRACE,
    RESUME_REQUESTED,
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
from konden.paths import KondenHome
from konden.runtime import (
    AgentRuntime,
    DomainFactCommitted,
    InvokeTool,
    ModelDecision,
    SqliteJournal,
    ToolBinding,
)
from tests.assistant.test_runner import ScriptedDecisionMaker
from tests.fixtures.memory_journal import MemoryJournal
from tests.session_scheduler import settle_session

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
    async def test_counts_successful_replies_and_files_after_last_view(self):
        journal = MemoryJournal()
        results = ["已交付", {"ok": True, "code": "FILE_SENT"}, {"ok": False, "code": "FILE_UNREADABLE"}]
        async def report(context, _arguments):
            await runtime.receive_domain_fact(context.session_id, USER_MESSAGE_SENT, {"text": "已交付"},
                                              source="send_message", delivery_id=context.command_id)
            return results[0]

        handler = AsyncMock(side_effect=results[1:])
        names = ("report", SEND_FILE, SEND_FILE)
        runtime = AgentRuntime(journal, ScriptedDecisionMaker(tuple(
            lambda _, name=name: ModelDecision(command_requests=(InvokeTool(name, ()),))
            for name in names
        )), {"report": ToolBinding(report, decision_on_outcome=False), SEND_FILE: ToolBinding(handler, decision_on_outcome=False)})
        for index in range(3):
            await runtime.receive_domain_fact(
                "ada", fact_type=ROUTINE_DUE, data={}, source="routine", requests_decision=True,
                delivery_id=f"routine-{index}")
            await settle_session(runtime, "ada")
            if index == 0:
                first_delivery = (await journal.snapshot("ada"))[-1].occurred_at
        events = await journal.snapshot("ada")
        self.assertEqual(counts_since("ada", events, None), (2, 3))
        self.assertEqual(counts_since("ada", events, first_delivery), (1, 2))
        await runtime.receive_domain_fact("ada", EVENT_FACT, {}, source="events", delivery_id="mail")
        self.assertEqual(counts_since("ada", await journal.snapshot("ada"), first_delivery), (1, 3))

    async def asyncSetUp(self):
        self.directory = TemporaryDirectory()
        root = Path(self.directory.name).resolve()
        self.home = KondenHome(root / "home")
        self.store = SessionStore(self.home.runtime_sessions_root)
        self.host = HostSupervisor(self.store, None, self.home, None, llm=None)
        self.requests = patch.object(self.host, "request", AsyncMock())
        self.requests.start()

    async def asyncTearDown(self):
        self.requests.stop()
        await self.host.close()
        self.directory.cleanup()

    async def test_review_asks_then_pauses_and_tells_the_agent_once(self):
        agent = await self.host.create_agent(name="Ada")
        saved = self.host.routines.store.save(
            "routine", agent.session_id, routine_id=None, name="检查", intent="看", schedule="@every 10m",
        )
        routine_id = saved["data"]["routine_id"]
        away = NOW - timedelta(hours=13)
        self.host.routines.store.note_disconnected(away)
        with patch("konden.assistant.host.supervisor.counts_since", return_value=(UNREAD_REPORTS, UNREAD_REPORTS)):
            await self.host.review_absence(NOW)
            self.assertEqual(self.host.routines.store.watch(agent.session_id).phase, "asked")
            await self.host.review_absence(NOW + ASK_GRACE)
        watch = self.host.routines.store.watch(agent.session_id)
        self.assertEqual(watch.phase, "paused")
        self.assertTrue(watch.fact_recorded)
        self.assertEqual(self.host.routines.store.list(agent.session_id)[0].routine_id, routine_id)
        self.assertEqual(self.host.routines.store.list(agent.session_id)[0].state, PAUSED_UNWATCHED)
        events = await SqliteJournal(self.store.require(agent.session_id)).snapshot(agent.session_id)
        notices = [event for event in events if isinstance(event.payload, DomainFactCommitted)
                   and event.payload.fact_type == ROUTINES_UNWATCHED]
        self.assertEqual(len(notices), 1)
        self.assertFalse(notices[0].payload.requests_decision)
        await self.host.answer_absence(agent.session_id, "continue")
        self.assertEqual(self.host.routines.store.list(agent.session_id)[0].state, ACTIVE)
        self.assertIsNone(self.host.routines.store.watch(agent.session_id))

    async def test_event_only_absence_recovers_partial_pause_and_preserves_user_pause(self):
        agent = await self.host.create_agent(name="Mail")
        session = agent.session_id
        self.host.routines.store.delete_session(session)
        self.host.events.adapter.readiness = AsyncMock(return_value={"ready": True})
        running = (await self.host.events.subscribe("running", session, {"source": "mail"}))["data"]
        held = (await self.host.events.subscribe("held", session, {"source": "mail"}))["data"]
        await self.host.events.set_state_by_user(session, held["subscription_id"], "pause")
        self.host.routines.store.note_disconnected(NOW - timedelta(hours=13))
        with patch("konden.assistant.host.supervisor.counts_since", return_value=(UNREAD_REPORTS, UNREAD_REPORTS)):
            await self.host.review_absence(NOW)
        self.assertEqual(self.host.routines.store.watch(session).phase, "asked")
        # Stop after the first domain committed its pause, before the event domain did.
        self.host.routines.store.pause_for_absence(session)
        await self.host.review_absence(NOW + ASK_GRACE)
        await self.host.review_absence(NOW + ASK_GRACE)
        by_id = {item["subscription_id"]: item for item in (await self.host.events.list(session))["data"]["subscriptions"]}
        self.assertEqual(by_id[running["subscription_id"]]["status"], "paused_for_absence")
        self.assertEqual(by_id[held["subscription_id"]]["status"], "paused_by_user")
        events = await self.store.journal(session).snapshot(session)
        notices = [event.payload.data for event in events if isinstance(event.payload, DomainFactCommitted)
                   and event.payload.fact_type == ROUTINES_UNWATCHED]
        self.assertEqual(len(notices), 1)
        self.assertEqual(list(notices[0]["subscription_ids"]), [running["subscription_id"]])
        await self.host.answer_absence(session, "continue")
        by_id = {item["subscription_id"]: item for item in (await self.host.events.list(session))["data"]["subscriptions"]}
        self.assertEqual(by_id[running["subscription_id"]]["status"], "active")
        self.assertGreater(by_id[running["subscription_id"]]["effective_after"], running["effective_after"])
        self.assertEqual(by_id[held["subscription_id"]]["status"], "paused_by_user")

    async def test_child_return_and_bot_deletion_expire_their_subscriptions(self):
        agent = await self.host.create_agent(name="Mail")
        session = agent.session_id
        child = session + "/sub-mail"
        await self.store.create(child, directory=Path(agent.directory), initial_fact=task_fact_arguments(
            DelegateIntent("mail", session, child, "跟进邮件")))
        self.host.events.adapter.readiness = AsyncMock(return_value={"ready": True})
        mine = (await self.host.events.subscribe("mine", session, {"source": "mail"}))["data"]
        theirs = (await self.host.events.subscribe("theirs", child, {"source": "mail"}))["data"]
        await self.host._reclaim_child(child, {"parent_session_id": session})
        self.assertEqual(self.host.events.store.get(theirs["subscription_id"])["status"], "expired")
        self.assertEqual(self.host.events.store.get(mine["subscription_id"])["status"], "active")
        await self.host.delete_agent(session)
        self.assertEqual(self.host.events.store.get(mine["subscription_id"])["status"], "expired")

    async def test_pause_ack_loss_keeps_the_original_fact_and_new_subscriptions(self):
        agent = await self.host.create_agent(name="Mail")
        session = agent.session_id
        self.host.events.adapter.readiness = AsyncMock(return_value={"ready": True})
        old = (await self.host.events.subscribe("old", session, {"source": "mail"}))["data"]
        self.host.routines.store.ask_absence(session, NOW)
        with patch.object(self.host.routines.store, "mark_absence_told", side_effect=RuntimeError("lost acknowledgment")):
            with self.assertRaisesRegex(RuntimeError, "lost acknowledgment"):
                await self.host.answer_absence(session, "stop")
        fresh = (await self.host.events.subscribe("fresh", session, {"source": "mail"}))["data"]
        await self.host.review_absence(NOW)
        self.assertEqual(self.host.events.store.get(old["subscription_id"])["status"], "paused_for_absence")
        self.assertEqual(self.host.events.store.get(fresh["subscription_id"])["status"], "active")
        notices = [event for event in await self.store.journal(session).snapshot(session)
                   if isinstance(event.payload, DomainFactCommitted) and event.payload.fact_type == ROUTINES_UNWATCHED]
        self.assertEqual(len(notices), 1)
        self.assertTrue(self.host.routines.store.watch(session).fact_recorded)

    async def test_resume_recovery_keeps_original_receipts_time_and_later_user_pauses(self):
        for point in ("before_events", "after_events", "before_notice", "after_notice"):
            with self.subTest(point=point):
                session = (await self.host.create_agent(name=point)).session_id
                routine = self.host.routines.store.list(session)[0]
                self.host.events.adapter.readiness = AsyncMock(return_value={"ready": True})
                subscription = (await self.host.events.subscribe("mail", session, {"source": "mail"}))["data"]
                subscription_id = subscription["subscription_id"]
                await self.host.answer_absence(session, "stop")
                if point == "before_events":
                    failure = patch.object(self.host.events, "resume_absence", side_effect=RuntimeError("interrupted"))
                elif point == "after_events":
                    failure = patch.object(self.host.routines.store, "resume_absence", side_effect=RuntimeError("interrupted"))
                else:
                    tell = self.host._tell_absence

                    async def interrupt(*args, **kwargs):
                        if point == "after_notice":
                            await tell(*args, **kwargs)
                        raise RuntimeError("interrupted")

                    failure = patch.object(self.host, "_tell_absence", side_effect=interrupt)
                with failure:
                    with self.assertRaisesRegex(RuntimeError, "interrupted"):
                        await self.host.answer_absence(session, "continue")
                events = await self.store.journal(session).snapshot(session)
                request, = [event for event in events if isinstance(event.payload, DomainFactCommitted)
                            and event.payload.fact_type == RESUME_REQUESTED]
                self.assertFalse(request.payload.requests_decision)
                at = request.payload.data["resume_at"]
                effective = self.host.events.store.get(subscription_id)["effective_after"]
                if point != "before_events":
                    self.assertEqual(effective, at)
                await self.host.events.set_state_by_user(session, subscription_id, "pause")
                self.host.routines.store.set_state_by_user(routine.routine_id, PAUSED_BY_USER)
                await self.host.close()
                self.requests.stop()
                self.host = HostSupervisor(self.store, None, self.home, None, llm=None)
                self.requests = patch.object(self.host, "request", AsyncMock())
                self.requests.start()
                await self.host.resume_unfinished_sessions()
                await self.host.review_absence(NOW + timedelta(days=900))
                self.assertEqual(self.host.events.store.get(subscription_id)["status"], "paused_by_user")
                self.assertEqual(self.host.events.store.get(subscription_id)["effective_after"], effective)
                current = next(item for item in self.host.routines.store.list(session)
                               if item.routine_id == routine.routine_id)
                self.assertEqual(current.state, PAUSED_BY_USER)
                self.assertIsNone(self.host.routines.store.watch(session))
                notices = [event for event in await self.store.journal(session).snapshot(session)
                           if isinstance(event.payload, DomainFactCommitted)
                           and event.payload.fact_type == ROUTINES_UNWATCHED and event.payload.data["action"] == "resumed"]
                self.assertEqual(len(notices), 1)
                notice = notices[0]
                self.assertEqual(notice.delivery.delivery_id, request.delivery.delivery_id + ":resumed")
                self.assertEqual(notice.payload.data["resumed_at"], at)
                self.assertEqual(list(notice.payload.data.get("subscription_ids", ())),
                                 [] if point == "before_events" else [subscription_id])
                self.assertEqual(list(notice.payload.data["routine_ids"]),
                                 [] if point in {"before_events", "after_events"} else [routine.routine_id])
