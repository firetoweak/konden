"""Protect routing, human control and recovery against lost or duplicated wakes."""
import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from konden.events.ingress import EventIngress, SessionInfo, event_delivery_id
from konden.events.types import (
    DeliveryUnavailable,
    ExternalEvent,
    PollResult,
    SourceUnavailable,
    TargetDeleted,
)


class Mail:
    def __init__(self):
        self.started = asyncio.Event()
        self.closed = asyncio.Event()
        self.starts = []
        self.queue = asyncio.Queue()

    async def readiness(self, *, refresh=False):
        return {"source": "mail", "label": "邮箱 · Agently", "ready": True, "address": "bot@example.test",
                "status": "ready", "message": None}

    async def events(self, cursor, *, catch_up=True):
        self.starts.append((cursor, catch_up))
        self.started.set()
        try:
            while True:
                yield await self.queue.get()
        finally:
            self.closed.set()


class GitHub:
    def __init__(self):
        self.poll = AsyncMock(return_value=PollResult((), {"observations": 1}))

    async def readiness(self, source_key=None, *, refresh=False):
        return {"source": "github", "label": "GitHub", "ready": True, "address": None,
                "message": None, "status": "ready", "source_key": source_key}


class RoutingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.delivered = []
        self.sessions = {"a": SessionInfo("a", False), "child": SessionInfo("a", False),
                         "b": SessionInfo("b", False), "other": SessionInfo("a", False)}

        async def deliver(session_id, fact):
            self.delivered.append((session_id, fact))

        async def describe(session_id):
            return self.sessions.get(session_id)

        self.mail = Mail()
        self.github = GitHub()
        self.ingress = EventIngress(self.root, deliver, describe, adapter=self.mail, github=self.github)

    async def subscribe(self, session="a", command="c", **kwargs):
        result = await self.ingress.subscribe(command, session, {"source": "mail", **kwargs})
        self.assertTrue(result["ok"], result)
        return result["data"]["subscription_id"]

    def event(self, identity="1", *, at=None, sender="sender@example.test"):
        return ExternalEvent("mail", "mail:agently", f"mail:agently:{identity}", "mail_received",
                             at or datetime.now(UTC) + timedelta(seconds=1),
                             {"sender": sender, "subject": "test", "message_id": identity}, {"body": "body"})

    async def test_reasons_merge_only_within_receiving_session(self):
        await self.subscribe(note="概览")
        await self.subscribe("child", "c2", note="修复", sender="@example.test")
        await self.subscribe("b", "c3", sender="SENDER@EXAMPLE.TEST")
        event = self.event()
        await self.ingress.accept(event)
        await self.ingress.accept(event)
        await self.ingress.deliver_pending()
        self.assertCountEqual([sid for sid, _ in self.delivered], ["a", "child", "b"])
        reasons = dict(self.delivered)["a"]["data"]["subscriptions"]
        self.assertEqual([(r["owner"], r["note"]) for r in reasons], [("main", "概览")])
        child = dict(self.delivered)["child"]["data"]["subscriptions"]
        self.assertEqual([(r["owner"], r["note"]) for r in child], [("child", "修复")])
        await self.ingress.accept(event)
        await self.ingress.deliver_pending()
        self.assertEqual(len(self.delivered), 3)
        self.assertEqual(len(self.ingress.store.recent("a")), 1)

    async def test_main_manages_child_human_pause_is_protected_and_commands_idempotent(self):
        self.sessions["child"] = SessionInfo("a", False, role="mail-watcher")
        created = await self.ingress.subscribe("c1", "child", {"source": "mail"})
        self.assertTrue(created["ok"])
        self.assertEqual(created["data"]["owner"], "child")
        self.assertEqual(created["data"]["owner_role"], "mail-watcher")
        self.assertNotIn("bot_session_id", created["data"])
        self.assertNotIn("owner_session_id", created["data"])
        identity = created["data"]["subscription_id"]
        self.assertEqual(await self.subscribe("child", "c1"), identity)
        main_list = (await self.ingress.list("a"))["data"]["subscriptions"]
        self.assertEqual(len(main_list), 1)
        self.assertEqual(main_list[0]["owner_role"], "mail-watcher")
        self.assertNotIn("bot_session_id", main_list[0])
        # Sibling delegates have read-only visibility into global subscriptions, but cannot mutate them.
        peer_list = (await self.ingress.list("other"))["data"]["subscriptions"]
        self.assertEqual([s["subscription_id"] for s in peer_list], [identity])
        self.assertEqual((await self.ingress.list("b"))["data"]["subscriptions"], [])
        self.assertFalse((await self.ingress.unsubscribe("other", identity))["ok"])
        self.assertFalse((await self.ingress.unsubscribe("b", identity))["ok"])
        await self.ingress.set_state_by_user("a", identity, "pause")
        denied = await self.ingress.unsubscribe("a", identity)
        self.assertEqual(denied["code"], "PAUSED_BY_USER")
        await self.ingress.set_state_by_user("a", identity, "resume")
        cancelled = await self.ingress.unsubscribe("a", identity, command_id="cancel")
        self.assertTrue(cancelled["ok"])
        self.assertEqual(await self.ingress.unsubscribe("a", identity, command_id="cancel"), cancelled)

    async def test_resume_ignores_paused_mail_even_when_other_bot_keeps_watching(self):
        identity = await self.subscribe()
        await self.subscribe("b", "other")
        await self.ingress.set_state_by_user("a", identity, "pause")
        paused_mail = self.event(at=datetime.now(UTC))
        resumed = await self.ingress.set_state_by_user("a", identity, "resume")
        self.assertGreater(datetime.fromisoformat(resumed["data"]["effective_after"]), paused_mail.occurred_at)
        await self.ingress.accept(paused_mail)
        await self.ingress.deliver_pending()
        self.assertEqual([sid for sid, _ in self.delivered], ["b"])
        await self.ingress.accept(self.event("2"))
        await self.ingress.deliver_pending()
        self.assertCountEqual([sid for sid, _ in self.delivered], ["b", "a", "b"])

    async def test_absence_restores_only_its_pause_and_skips_old_events(self):
        active = await self.subscribe()
        manual = await self.subscribe("a", "manual")
        await self.ingress.set_state_by_user("a", manual, "pause")
        self.assertEqual(await self.ingress.pause_for_absence("a"), [active])
        old = self.event(at=datetime.now(UTC))
        self.assertEqual(await self.ingress.resume_absence("a", datetime.now(UTC)), [active])
        self.assertEqual(self.ingress.store.get(manual)["status"], "paused_by_user")
        await self.ingress.accept(old)
        await self.ingress.deliver_pending()
        self.assertEqual(self.delivered, [])

    async def test_worker_failure_does_not_block_others_or_advance_over_unconfirmed_batch(self):
        await self.subscribe()
        await self.subscribe("b", "c2")
        deliver = self.ingress.deliver

        async def failed(sid, fact):
            if sid == "a":
                raise DeliveryUnavailable()
            await deliver(sid, fact)

        self.ingress.deliver = failed
        baseline = self.ingress.store.cursor("mail:agently")
        for identity in ("1", "2"):
            await self.ingress.accept(self.event(identity))
            await self.ingress.deliver_pending()
        self.assertEqual([sid for sid, _ in self.delivered], ["b", "b"])
        self.assertEqual(self.ingress.store.cursor("mail:agently"), baseline)
        pending = self.ingress.store.pending()
        self.assertEqual([r["attempts"] for r in pending], [1, 1])
        restarted = EventIngress(self.root, deliver, self.ingress.describe, adapter=Mail())
        await restarted.deliver_pending()
        self.assertEqual([fact["delivery_id"] for sid, fact in self.delivered if sid == "a"],
                         [r["delivery_id"] for r in pending])
        self.assertEqual(restarted.store.pending(), [])
        self.assertGreater(restarted.store.cursor("mail:agently")["last_created_at"], baseline["last_created_at"])

    async def test_prepared_batch_retains_identity_and_reasons_after_child_finishes(self):
        await self.subscribe("child")
        await self.ingress.accept(self.event())
        row, = self.ingress.store.pending()
        self.sessions["child"] = SessionInfo("a", True)
        restarted = EventIngress(self.root, self.ingress.deliver, self.ingress.describe, adapter=Mail())
        await restarted.recover()
        self.assertEqual(restarted.store.subscriptions()[0]["status"], "expired")
        await restarted.deliver_pending()
        self.assertEqual(self.delivered, [("child", json.loads(row["fact_json"]))])

    async def test_pause_resume_and_new_subscription_never_advance_unconfirmed_progress(self):
        identity = await self.subscribe()
        event = self.event(at=datetime.now(UTC))
        await self.ingress.accept(event)
        baseline = self.ingress.store.cursor("mail:agently")
        await self.ingress.set_state_by_user("a", identity, "pause")
        await self.ingress.set_state_by_user("a", identity, "resume")
        self.assertEqual(self.ingress.store.cursor("mail:agently"), baseline)
        await self.ingress.pause_for_absence("a")
        await self.ingress.resume_absence("a", datetime.now(UTC))
        self.assertEqual(self.ingress.store.cursor("mail:agently"), baseline)
        await self.ingress.set_state_by_user("a", identity, "pause")
        await self.subscribe("b", "new")
        self.assertEqual(self.ingress.store.cursor("mail:agently"), baseline)
        self.assertEqual(len(self.ingress.store.pending()), 1)
        await self.ingress.deliver_pending()
        self.assertEqual(
            self.delivered[0][1]["delivery_id"],
            event_delivery_id(event.source_key, event.event_id, "main:a"),
        )

    async def test_deleted_target_expires_subscriptions_and_other_errors_remain_errors(self):
        await self.subscribe()
        await self.ingress.accept(self.event())

        async def deleted(sid, fact):
            raise TargetDeleted()

        self.ingress.deliver = deleted
        await self.ingress.deliver_pending()
        self.assertEqual(self.ingress.store.pending(), [])
        self.assertEqual(self.ingress.store.subscriptions()[0]["status"], "expired")
        await self.subscribe(command="again")
        await self.ingress.accept(self.event("2"))

        async def broken(sid, fact):
            raise RuntimeError("invariant broken")

        self.ingress.deliver = broken
        with self.assertRaisesRegex(RuntimeError, "invariant broken"):
            await self.ingress.deliver_pending()
        self.assertEqual(len(self.ingress.store.pending()), 1)

    async def test_last_active_subscription_stops_watcher_before_pause_returns(self):
        identity = await self.subscribe("child")
        task = asyncio.create_task(self.ingress.run())
        try:
            await asyncio.wait_for(self.mail.started.wait(), 2)
            self.assertFalse(self.mail.starts[0][1])
            await self.ingress.expire_session("child")
            self.assertTrue(self.mail.closed.is_set())
            self.assertEqual(self.ingress.store.get(identity)["status"], "expired")
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def test_invalid_filters_rejected_and_cross_bot_user_control_denied(self):
        for arguments in ({"source": "mail", "sender": ["bad"]}, {"source": "mail", "filters": {}},
                          {"source": "github"}, {"source": "mail", "sender": "example.test"}):
            self.assertFalse((await self.ingress.create_by_user("a", arguments))["ok"])
        identity = await self.subscribe()
        self.assertFalse((await self.ingress.set_state_by_user("b", identity, "cancel"))["ok"])

    async def test_transient_listener_failures_back_off_but_auth_failure_stops_retries(self):
        await self.subscribe()
        attempts = []
        async def failing(cursor, *, catch_up):
            attempts.append(catch_up)
            if len(attempts) < 4:
                raise SourceUnavailable("connection", "连接暂时中断", retry=True)
            raise SourceUnavailable("unauthorized", "请运行 agently-cli auth login", retry=False)
            yield
        self.mail.events = failing
        sleep = AsyncMock()
        with patch("konden.events.ingress.asyncio.sleep", sleep):
            await self.ingress._watch("mail:agently")
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [5, 15, 30])
        self.assertEqual(attempts, [False, True, True, True])
        self.assertIn("mail:agently", self.ingress._blocked)
        shown = await self.ingress.list("a")
        self.assertIn("auth login", shown["data"]["subscriptions"][0]["last_error"])

    async def test_absence_resume_receipt_preserves_original_time_and_later_human_pause(self):
        identity = await self.subscribe()
        await self.ingress.pause_for_absence("a")
        original = datetime.now(UTC)
        self.assertEqual(await self.ingress.resume_absence("a", original, operation_id="human-choice", subscription_ids=[identity]), [identity])
        await self.ingress.set_state_by_user("a", identity, "pause")
        restarted = EventIngress(self.root, self.ingress.deliver, self.ingress.describe, adapter=Mail())
        self.assertEqual(await restarted.resume_absence("a", original + timedelta(seconds=10), operation_id="human-choice", subscription_ids=[identity]), [identity])
        item = restarted.store.get(identity)
        self.assertEqual(item["status"], "paused_by_user")
        self.assertEqual(item["effective_after"], original.isoformat())

    async def test_recheck_restarts_mail_without_recreating_its_subscription(self):
        fail = True
        watch = self.mail.events

        async def mailbox(cursor, *, catch_up):
            if fail:
                raise SourceUnavailable("unauthorized", "请重新登录邮箱", retry=False)
            async for event in watch(cursor, catch_up=catch_up):
                yield event

        self.mail.events = mailbox
        identity = await self.subscribe()
        task = asyncio.create_task(self.ingress.run())
        try:
            async with asyncio.timeout(2):
                while not self.ingress.store.source_state("mail:agently").get("error_kind"):
                    await asyncio.sleep(.01)
            prior = self.ingress.store.get(identity)
            git = await self.ingress.create_by_user("a", {"source": "github", "repo": "Owner/Repo"})
            self.assertTrue(git["ok"], git)
            self.assertFalse((await self.ingress.web_state("a"))["sources"][0]["ready"])
            self.assertFalse(self.mail.started.is_set())
            fail = False
            state = await self.ingress.web_state("a", refresh=True)
            await asyncio.wait_for(self.mail.started.wait(), 2)
            self.assertTrue(state["sources"][0]["ready"])
            self.assertEqual(self.ingress.store.get(identity), prior)
            self.assertIsNone(self.ingress.store.source_state("mail:agently")["last_error"])
            self.assertEqual({item["source"] for item in state["subscriptions"]}, {"mail", "github"})
            await self.ingress.set_state_by_user("a", git["data"]["subscription_id"], "pause")
            self.assertFalse(self.mail.closed.is_set())
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def test_poll_batch_confirmation_is_per_source_and_retries_keep_original_facts(self):
        key = "github:owner/repo"
        created = await self.ingress.create_by_user("a", {
            "source": "github", "repo": "Owner/Repo", "author": "Dev", "kinds": ["opened", "main_ci_failed"],
        })
        self.assertTrue(created["ok"], created)
        await self.ingress.create_by_user("b", {"source": "github", "repo": "owner/repo", "pr": 1, "kinds": ["opened"]})
        await self.subscribe("b", "mail")
        at = datetime.now(UTC) + timedelta(seconds=1)
        events = (
            ExternalEvent("github", key, f"{key}:open:1", "opened", at, {"pr": 1, "author": "DEV"}, {}),
            ExternalEvent("github", key, f"{key}:open:2", "opened", at, {"pr": 2, "author": "someone-else"}, {}),
            ExternalEvent("github", key, f"{key}:red", "main_ci_failed", at, {"commit": "abc"}, {}),
        )
        self.github.poll.side_effect = [PollResult(events, {"observations": 2}), asyncio.CancelledError]
        with patch("konden.events.ingress.asyncio.sleep", AsyncMock()), self.assertRaises(asyncio.CancelledError):
            await self.ingress._poll(key)
        await self.ingress.accept(self.event())
        self.assertEqual(self.ingress.store.cursor(key), {"observations": 1})
        self.assertEqual(self.ingress.store.poll_cursor(key), {"observations": 2})
        deliver = self.ingress.deliver

        async def offline(bot, fact):
            if bot == "a":
                raise DeliveryUnavailable()
            await deliver(bot, fact)

        self.ingress.deliver = offline
        await self.ingress.deliver_pending()
        self.assertCountEqual([(bot, fact["data"]["kind"]) for bot, fact in self.delivered],
                              [("b", "opened"), ("b", "mail_received")])
        self.assertEqual(self.ingress.store.cursor(key), {"observations": 1})
        newer = ExternalEvent("github", key, f"{key}:red:2", "main_ci_failed", at, {"commit": "def"}, {})
        self.github.poll.side_effect = [PollResult((events[2], newer), {"observations": 3}), asyncio.CancelledError]
        with patch("konden.events.ingress.asyncio.sleep", AsyncMock()), self.assertRaises(asyncio.CancelledError):
            await self.ingress._poll(key)
        self.assertEqual(self.ingress.store.cursor(key), {"observations": 1})
        self.assertEqual(self.ingress.store.poll_cursor(key), {"observations": 3})
        restarted = EventIngress(self.root, deliver, self.ingress.describe, adapter=Mail(), github=self.github)
        await restarted.deliver_pending()
        self.assertEqual(restarted.store.cursor(key), {"observations": 3})
        self.assertEqual([fact["delivery_id"] for bot, fact in self.delivered if bot == "a"],
                         [event_delivery_id(key, f"{key}:open:1", "main:a"),
                          event_delivery_id(key, f"{key}:red", "main:a"),
                          event_delivery_id(key, f"{key}:red:2", "main:a")])

    async def test_poll_respects_remote_backoff_and_keeps_errors_with_their_source(self):
        key = "github:owner/repo"
        await self.ingress.create_by_user("a", {"source": "github", "repo": "owner/repo"})
        self.github.poll.side_effect = [
            SourceUnavailable("not_found", "仓库不可见", retry=True),
            SourceUnavailable("rate_limited", "请求受限", retry=True, retry_after=240),
            asyncio.CancelledError,
        ]
        sleep = AsyncMock()
        with patch("konden.events.ingress.asyncio.sleep", sleep), self.assertRaises(asyncio.CancelledError):
            await self.ingress._poll(key)
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [90, 240])
        self.assertEqual(self.ingress.store.source_state(key)["error_kind"], "rate_limited")
        self.assertEqual(self.ingress.store.source_state("mail:agently"), {})

    async def test_legacy_data_archived_and_corruption_not_silently_discarded(self):
        legacy = self.root / "legacy"
        legacy.mkdir()
        old = legacy / "event_ingress.json"
        old.write_text(json.dumps({"branches": {"topic": "child"}, "subscriptions": {
            "old": {"session_id": "a", "key": ["git", "/repo", "main"]},
            "gh": {"session_id": "a", "key": ["github", "owner/repo"], "pr": None, "kinds": [], "note": "old"},
        }, "pending": {"key": json.dumps(["github", "owner/repo"]), "snapshot": {}, "deliveries": [["a", {
            "fact_type": "event.received", "delivery_id": "legacy-event:a", "source": "events",
            "requests_decision": True, "data": {"kind": "opened", "title": "old", "subscriptions": []},
        }]]}}), encoding="utf-8")
        restored = EventIngress(legacy, self.ingress.deliver, self.ingress.describe, adapter=Mail())
        self.assertFalse(old.exists())
        self.assertTrue(old.with_suffix(".json.migrated").exists())
        item, = restored.store.subscriptions()
        self.assertEqual((item["source"], item["status"]), ("github", "expired"))
        pending, = restored.store.pending()
        self.assertEqual(pending["delivery_id"], "legacy-event:a")
        await restored.deliver_pending()
        self.assertEqual(self.delivered[0][1]["data"]["title"], "old")
        self.assertEqual(restored.store.pending(), [])
        EventIngress(legacy, self.ingress.deliver, self.ingress.describe, adapter=Mail())
        self.assertFalse(old.exists())
        corrupt = self.root / "corrupt"
        corrupt.mkdir()
        (corrupt / "event_ingress.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            EventIngress(corrupt, self.ingress.deliver, self.ingress.describe, adapter=Mail())

    async def test_legacy_urgent_subscription_normalizes_to_normal_on_open(self):
        """保护旧库升级：历史上存为 delivery='urgent' 的订阅打开时归并为 normal，命中事件不抛 ValueError。"""
        from contextlib import closing
        import sqlite3

        saved = await self.ingress.subscribe("s1", "a", {"source": "mail"})
        sub_id = saved["data"]["subscription_id"]
        with closing(sqlite3.connect(self.ingress.store.path)) as db, db:
            db.execute("UPDATE subscriptions SET delivery='urgent' WHERE subscription_id=?", (sub_id,))

        reopened = EventIngress(self.root, self.ingress.deliver, self.ingress.describe, adapter=Mail())
        self.assertEqual(reopened.store.get(sub_id)["delivery"], "normal")
        event = ExternalEvent(
            source="mail", source_key="mail:agently", event_id="m-legacy",
            kind="mail.received", occurred_at=datetime(2099, 1, 1, tzinfo=UTC),
            fields={"sender": "alice@example.test"}, payload={"subject": "hi"},
        )
        accepted = await reopened.accept(event)
        self.assertTrue(accepted)
        await reopened.deliver_pending()
        self.assertEqual(self.delivered[-1][1]["data"]["delivery"], "normal")
