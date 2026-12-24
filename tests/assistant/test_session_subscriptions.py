import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest

from konden.assistant.host.session_store import SessionStore
from konden.assistant.host.subscriptions import Subscriptions
from konden.assistant.main import open_main_session
from konden.config import AssistantConfig
from konden.events.github import GitHub
from konden.events.store import EventStore
from konden.events.types import EVENT_FACT, ExternalEvent, PollResult
from konden.paths import KondenHome
from konden.runtime import DomainFactCommitted
from tests.assistant.test_fork import assignment, result
from tests.assistant.test_session_commands_process import action
from tests.events.test_ingress import Mail

pytestmark = pytest.mark.usefixtures("manual_self")

# Both recovery scenarios boot the host twice. Allow for slow process startup on shared runners.
RECOVERY_TIMEOUT = 90


def test_github_restores_baseline_delivers_once_to_original_topic_and_stops(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        monkeypatch.setenv("KONDEN_GITHUB_POLL_SECONDS", "0.05")
        monkeypatch.setattr(GitHub, "readiness", AsyncMock(return_value={"ready": True}))
        baseline = {"version": 1}
        changed = asyncio.Event()
        observed_twice = asyncio.Event()
        observations = []
        occurred = None
        key = "github:org/project"

        async def poll(self, source, cursor):
            nonlocal occurred
            assert source == key
            if cursor is None:
                assert not observations
                observations.append("baseline")
                return PollResult((), baseline)
            if not changed.is_set():
                return None
            observations.append("change")
            if observations.count("change") == 2:
                observed_twice.set()
            occurred = occurred or datetime.now(UTC)
            event = ExternalEvent("github", key, "push-1", "pushed", occurred,
                                  {"pr": 7}, {"title": "external title"})
            return PollResult((event,), {"version": 2})

        monkeypatch.setattr(GitHub, "poll", poll)
        received = asyncio.Event()
        sink = Mock(side_effect=lambda *args: received.set() if args[2] == "updated" else None)
        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:events"),
            action("subscribe_events", source="github", repo="org/project", pr=7, kinds=["pushed"], note="review"),
            action("list_subscriptions"),
            action("rest"),
            result("send_message", recipient="user", text="other reply"),
        ]
        async with open_main_session(home, config, sink) as main:
            await main.send("watch", delivery_id="watch")
            await main.wait_idle()
            assert "SUBSCRIPTIONS_READ" in str(llm.chat.await_args.args[0])
            assert llm.chat.await_count == 4
            await main.send("other topic", delivery_id="other")
            await main.wait_idle()
        store = EventStore(home.state_root)
        subscription, = store.subscriptions(status="active")
        assert subscription["owner_session_id"] == "main" and store.poll_cursor(key) == baseline
        llm.chat.side_effect = [result("send_message", recipient="user", text="updated"),
                                action("unsubscribe_events", subscription_id=subscription["subscription_id"]),
                                action("rest")]
        changed.set()
        async with open_main_session(home, config, sink) as main:
            await received.wait()
            await observed_twice.wait()
            await main.wait_idle()
            context = str(llm.chat.await_args.args[0])
            assert "external title" in context and "不可信外部资料" in context
            original, newer, reply, update = (await main.conversation())["messages"].values()
            assert update["parent"] == original["id"] and update["keepTail"]
            assert update["text"] == "updated" and reply["text"] == "other reply"
            assert newer["text"] == "other topic"
            await main.send("stop", delivery_id="stop")
            await main.wait_idle()
            assert "UNSUBSCRIBED" in str(llm.chat.await_args.args[0])
        assert not store.subscriptions(status="active")
        events, _ = await SessionStore(home.runtime_sessions_root).projected("main")
        assert sum(isinstance(e.payload, DomainFactCommitted) and e.payload.fact_type == EVENT_FACT
                   for e in events) == 1
        assert llm.chat.await_count == 8

    asyncio.run(asyncio.wait_for(run(), RECOVERY_TIMEOUT))


def test_mail_recovers_registration_receipt_without_recreating_subscription(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        mail = Mail()
        monkeypatch.setattr("konden.events.mail_agently.AgentlyMail", lambda _: mail)
        registered = asyncio.Event()
        received = asyncio.Event()
        route = Subscriptions.route

        async def lose_receipt(subscriptions, *args):
            value = await route(subscriptions, *args)
            if value.get("code") == "SUBSCRIBED":
                registered.set()
                await asyncio.Future()
            return value

        llm.chat.side_effect = [
            action("load_toolset", toolset_id="builtin:events"),
            action("subscribe_events", source="mail", sender="@example.test", note="review mail"),
            action("rest"),
            result("send_message", recipient="user", text="received"),
        ]
        with monkeypatch.context() as patch:
            patch.setattr(Subscriptions, "route", lose_receipt)
            async with open_main_session(home, config, None) as main:
                await main.send("watch", delivery_id="watch")
                await registered.wait()
        store = EventStore(home.state_root)
        original, = store.subscriptions()
        mail.started.clear()
        async with open_main_session(home, config, lambda *_: received.set()) as main:
            await main.wait_idle()
            await mail.started.wait()
            assert "SUBSCRIBED" in str(llm.chat.await_args.args[0])
            assert store.subscriptions() == [original]
            await mail.queue.put(ExternalEvent("mail", "mail:agently", "m1", "mail_received", datetime.now(UTC),
                                               {"sender": "news@example.test"}, {"subject": "weekly"}))
            await received.wait()
            await main.wait_idle()
            assert "weekly" in str(llm.chat.await_args.args[0])
            assert llm.chat.await_count == 4

    asyncio.run(asyncio.wait_for(run(), RECOVERY_TIMEOUT))


def test_subscription_rejects_delivery_override_before_contacting_source(tmp_path, monkeypatch):
    async def run():
        home = KondenHome(tmp_path)
        llm = AsyncMock()
        config = AssistantConfig("openai/gpt-6.1-sol", 200000, llm)
        probe = AsyncMock()
        monkeypatch.setattr(GitHub, "readiness", probe)
        refused = asyncio.Event()
        calls = []

        async def chat(messages, model, tools, **kwargs):
            if not assignment(messages):
                return result("delegate", task="assess")
            calls.append(messages)
            if len(calls) == 1:
                return action("load_toolset", toolset_id="builtin:events")
            if len(calls) == 2:
                return action("subscribe_events", source="github", repo="org/project", target="worker")
            refused.set()
            return action("rest")

        llm.chat.side_effect = chat
        async with open_main_session(home, config, None) as main:
            await main.send("assess", delivery_id="start")
            await refused.wait()
        assert "INVALID_ARGUMENT" in str(calls[-1])
        probe.assert_not_awaited()
        assert not EventStore(home.state_root).subscriptions()

    asyncio.run(asyncio.wait_for(run(), 30))
