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
from konden.events.supervisor import AdapterSpec
from konden.events.types import (
    DeliveryUnavailable,
    ExternalEvent,
    SourceUnavailable,
    TargetDeleted,
)


class FakeCliAdapter:
    def __init__(self, source="mail", label="邮箱适配器"):
        self.spec = AdapterSpec(source, ("fake",), label)
        self.started = asyncio.Event()
        self.closed = asyncio.Event()
        self.starts = 0
        self.queue = asyncio.Queue()

    async def readiness(self, *, refresh=False):
        return {"source": self.spec.source, "label": self.spec.label, "ready": True,
                "status": "ready", "message": None}

    async def stream(self, on_event, on_status=None):
        self.starts += 1
        self.started.set()
        if on_status is not None:
            on_status("ok", None)
        try:
            while True:
                event = await self.queue.get()
                await on_event(event)
        finally:
            self.closed.set()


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

        self.mail = FakeCliAdapter("mail", "邮箱适配器")
        self.github = FakeCliAdapter("github", "GitHub 适配器")
        self.ingress = EventIngress(
            self.root, deliver, describe,
            cli_adapters={"mail": self.mail, "github": self.github},
        )

    async def subscribe(self, session="a", command="c", **kwargs):
        result = await self.ingress.subscribe(command, session, {"source": "mail", **kwargs})
        self.assertTrue(result["ok"], result)
        return result["data"]["subscription_id"]

    def event(self, identity="1", *, at=None, sender="sender@example.test"):
        return ExternalEvent("mail", "mail:personal", f"mail:personal:{identity}", "mail.received",
                             at or datetime.now(UTC) + timedelta(seconds=1),
                             {"sender": sender, "subject": "test", "message_id": identity}, {"body": "body"})

    async def test_reasons_merge_only_within_receiving_session(self):
        await self.subscribe(note="概览")
        await self.subscribe("child", "c2", note="修复", filters={"sender": "@example.test"})
        await self.subscribe("b", "c3", filters={"sender": "SENDER@EXAMPLE.TEST"})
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

    async def test_resume_ignores_paused_events_even_when_other_bot_keeps_watching(self):
        identity = await self.subscribe()
        await self.subscribe("b", "other")
        await self.ingress.set_state_by_user("a", identity, "pause")
        paused_event = self.event(at=datetime.now(UTC))
        resumed = await self.ingress.set_state_by_user("a", identity, "resume")
        self.assertGreater(datetime.fromisoformat(resumed["data"]["effective_after"]), paused_event.occurred_at)
        await self.ingress.accept(paused_event)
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

    async def test_worker_failure_does_not_block_others_and_retries_pending_on_restart(self):
        await self.subscribe()
        await self.subscribe("b", "c2")
        deliver = self.ingress.deliver

        async def failed(sid, fact):
            if sid == "a":
                raise DeliveryUnavailable()
            await deliver(sid, fact)

        self.ingress.deliver = failed
        for identity in ("1", "2"):
            await self.ingress.accept(self.event(identity))
            await self.ingress.deliver_pending()
        self.assertEqual([sid for sid, _ in self.delivered], ["b", "b"])
        pending = self.ingress.store.pending()
        self.assertEqual([r["attempts"] for r in pending], [1, 1])
        restarted = EventIngress(self.root, deliver, self.ingress.describe, cli_adapters={"mail": FakeCliAdapter()})
        await restarted.deliver_pending()
        self.assertEqual([fact["delivery_id"] for sid, fact in self.delivered if sid == "a"],
                         [r["delivery_id"] for r in pending])
        self.assertEqual(restarted.store.pending(), [])

    async def test_prepared_batch_retains_identity_and_reasons_after_child_finishes(self):
        await self.subscribe("child")
        await self.ingress.accept(self.event())
        row, = self.ingress.store.pending()
        self.sessions["child"] = SessionInfo("a", True)
        restarted = EventIngress(self.root, self.ingress.deliver, self.ingress.describe,
                                 cli_adapters={"mail": FakeCliAdapter()})
        await restarted.recover()
        self.assertEqual(restarted.store.subscriptions()[0]["status"], "expired")
        await restarted.deliver_pending()
        self.assertEqual(self.delivered, [("child", json.loads(row["fact_json"]))])

    async def test_pause_resume_and_new_subscription_preserve_unconfirmed_pending_delivery(self):
        identity = await self.subscribe()
        event = self.event(at=datetime.now(UTC) + timedelta(seconds=1))
        await self.ingress.accept(event)
        await self.ingress.set_state_by_user("a", identity, "pause")
        await self.ingress.set_state_by_user("a", identity, "resume")
        await self.ingress.pause_for_absence("a")
        await self.ingress.resume_absence("a", datetime.now(UTC))
        await self.ingress.set_state_by_user("a", identity, "pause")
        await self.subscribe("b", "new")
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
            self.assertEqual(self.mail.starts, 1)
            await self.ingress.expire_session("child")
            self.assertTrue(self.mail.closed.is_set())
            self.assertEqual(self.ingress.store.get(identity)["status"], "expired")
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def test_invalid_filters_rejected_and_cross_bot_user_control_denied(self):
        for arguments in (
            {"source": "mail", "sender": "a@example.test"},
            {"source": "github", "repo": "owner/repo"},
            {"source": "mail", "source_key": "other:1"},
            {"source": "mail", "filters": {"sender": {"nested": True}}},
            {"source": "Bad Source"},
        ):
            self.assertFalse((await self.ingress.create_by_user("a", arguments))["ok"])
        identity = await self.subscribe()
        self.assertFalse((await self.ingress.set_state_by_user("b", identity, "cancel"))["ok"])

    async def test_transient_listener_failures_back_off_but_auth_failure_stops_retries(self):
        await self.subscribe()
        attempts = 0

        async def failing(on_event, on_status=None):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise SourceUnavailable("connection", "连接暂时中断", retry=True)
            if attempts == 2:
                raise SourceUnavailable("rate_limited", "请求受限", retry=True, retry_after=90)
            if attempts == 3:
                raise SourceUnavailable("connection", "再次中断", retry=True)
            raise SourceUnavailable("unauthorized", "授权已失效，请重新登录", retry=False)

        self.mail.stream = failing
        sleep = AsyncMock()
        with patch("konden.events.ingress.asyncio.sleep", sleep):
            await self.ingress._watch_cli("mail")
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [5, 90, 30])
        self.assertIn("cli:mail", self.ingress._blocked)
        self.assertEqual(self.ingress.store.source_state("github:*"), {})
        shown = await self.ingress.list("a")
        self.assertIn("重新登录", shown["data"]["subscriptions"][0]["last_error"])

    async def test_absence_resume_receipt_preserves_original_time_and_later_human_pause(self):
        identity = await self.subscribe()
        await self.ingress.pause_for_absence("a")
        original = datetime.now(UTC)
        self.assertEqual(
            await self.ingress.resume_absence("a", original, operation_id="human-choice", subscription_ids=[identity]),
            [identity],
        )
        await self.ingress.set_state_by_user("a", identity, "pause")
        restarted = EventIngress(self.root, self.ingress.deliver, self.ingress.describe,
                                 cli_adapters={"mail": FakeCliAdapter()})
        self.assertEqual(
            await restarted.resume_absence("a", original + timedelta(seconds=10),
                                           operation_id="human-choice", subscription_ids=[identity]),
            [identity],
        )
        item = restarted.store.get(identity)
        self.assertEqual(item["status"], "paused_by_user")
        self.assertEqual(item["effective_after"], original.isoformat())

    async def test_recheck_restarts_blocked_adapter_without_recreating_its_subscription(self):
        fail = True
        watch = self.mail.stream

        async def mailbox(on_event, on_status=None):
            if fail:
                raise SourceUnavailable("unauthorized", "请重新登录邮箱", retry=False)
            await watch(on_event, on_status)

        self.mail.stream = mailbox
        identity = await self.subscribe()
        task = asyncio.create_task(self.ingress.run())
        try:
            async with asyncio.timeout(2):
                while not self.ingress.store.source_state("mail:*").get("error_kind"):
                    await asyncio.sleep(.01)
            prior = self.ingress.store.get(identity)
            git = await self.ingress.create_by_user("a", {"source": "github", "source_key": "github:owner/repo"})
            self.assertTrue(git["ok"], git)
            sources_before = {s["source"]: s for s in (await self.ingress.web_state("a"))["sources"]}
            self.assertFalse(sources_before["mail"]["ready"])
            self.assertFalse(self.mail.started.is_set())
            fail = False
            state = await self.ingress.web_state("a", refresh=True)
            await asyncio.wait_for(self.mail.started.wait(), 2)
            sources_after = {s["source"]: s for s in state["sources"]}
            self.assertTrue(sources_after["mail"]["ready"])
            self.assertEqual(self.ingress.store.get(identity), prior)
            self.assertIsNone(self.ingress.store.source_state("mail:*")["last_error"])
            self.assertEqual({item["source"] for item in state["subscriptions"]}, {"mail", "github"})
            await self.ingress.set_state_by_user("a", git["data"]["subscription_id"], "pause")
            self.assertFalse(self.mail.closed.is_set())
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def test_web_state_has_no_builtin_sources_when_unconfigured(self):
        fresh = self.root / "empty"
        fresh.mkdir()
        plain = EventIngress(fresh, self.ingress.deliver, self.ingress.describe)
        state = await plain.web_state("a")
        self.assertEqual(state["sources"], [])
        self.assertEqual(state["subscriptions"], [])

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
        restored = EventIngress(legacy, self.ingress.deliver, self.ingress.describe)
        self.assertFalse(old.exists())
        self.assertTrue(old.with_suffix(".json.migrated").exists())
        item, = restored.store.subscriptions()
        self.assertEqual((item["source"], item["status"]), ("github", "expired"))
        pending, = restored.store.pending()
        self.assertEqual(pending["delivery_id"], "legacy-event:a")
        await restored.deliver_pending()
        self.assertEqual(self.delivered[0][1]["data"]["title"], "old")
        self.assertEqual(restored.store.pending(), [])
        EventIngress(legacy, self.ingress.deliver, self.ingress.describe)
        self.assertFalse(old.exists())
        corrupt = self.root / "corrupt"
        corrupt.mkdir()
        (corrupt / "event_ingress.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError):
            EventIngress(corrupt, self.ingress.deliver, self.ingress.describe)

    async def test_legacy_urgent_subscription_normalizes_to_normal_on_open(self):
        """保护旧库升级：历史上存为 delivery='urgent' 的订阅打开时归并为 normal，命中事件不抛 ValueError。"""
        from contextlib import closing
        import sqlite3

        saved = await self.ingress.subscribe("s1", "a", {"source": "mail"})
        sub_id = saved["data"]["subscription_id"]
        with closing(sqlite3.connect(self.ingress.store.path)) as db, db:
            db.execute("UPDATE subscriptions SET delivery='urgent' WHERE subscription_id=?", (sub_id,))

        reopened = EventIngress(self.root, self.ingress.deliver, self.ingress.describe,
                                cli_adapters={"mail": FakeCliAdapter()})
        self.assertEqual(reopened.store.get(sub_id)["delivery"], "normal")
        event = ExternalEvent(
            source="mail", source_key="mail:personal", event_id="m-legacy",
            kind="mail.received", occurred_at=datetime(2099, 1, 1, tzinfo=UTC),
            fields={"sender": "alice@example.test"}, payload={"subject": "hi"},
        )
        accepted = await reopened.accept(event)
        self.assertTrue(accepted)
        await reopened.deliver_pending()
        self.assertEqual(self.delivered[-1][1]["data"]["delivery"], "normal")
